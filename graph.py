"""사용자 질문을 분류하고 정책 근거를 확인해 BotResponse를 만든다."""

import logging
import os
from functools import lru_cache
from typing import Any, Literal, TypedDict

from langchain_upstage import ChatUpstage
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, Field

from db import fetch_notices
from prompts import load_prompt
from rag import search_paragraphs
from schema import BotRequest, BotResponse, Policy
from tools import check_deadline, match_notices

LOGGER = logging.getLogger(__name__)


class IntentResult(BaseModel):
    """질문 유형 분류 결과다."""

    intent: Literal["recommend", "eligibility", "application", "deadline", "out_of_scope"]
    reason: str = Field(default="")


class GraphState(TypedDict, total=False):
    """LangGraph 노드 사이에서 전달하는 요청, 검색 근거와 응답 상태다."""

    request: dict[str, Any]
    intent: str
    records: list[dict[str, Any]]
    candidates: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    policies: list[dict[str, Any]]
    status: str
    answer: str
    visited_nodes: list[str]
    used_tools: list[str]


@lru_cache(maxsize=1)
def _chat_model() -> ChatUpstage:
    """Upstage 채팅 모델을 처음 호출할 때 생성한다."""
    return ChatUpstage(model=os.getenv("UPSTAGE_CHAT_MODEL") or "solar-mini-4-5")


INTENT_LABELS = {
    "recommend": "맞춤 추천",
    "eligibility": "자격 확인",
    "application": "신청 안내",
    "deadline": "기한 확인",
    "out_of_scope": "문서 밖 질문",
}


def _mark(state: GraphState, name: str, tool: str | list[str] | None = None) -> dict[str, Any]:
    """실행된 그래프 노드와 팀 도구를 결과에 기록한다."""
    return {
        "visited_nodes": [*state.get("visited_nodes", []), name],
        "used_tools": [*state.get("used_tools", []), *(
            tool if isinstance(tool, list) else ([tool] if tool else [])
        )],
    }


def _record_id(request: BotRequest) -> str | None:
    """화면에서 받은 출처와 원본 ID를 공통 내부 ID로 조합한다."""
    if not request.policy_id:
        return None
    if ":" in request.policy_id:
        return request.policy_id
    if request.source:
        aliases = {
            "youth": "youth_policy",
            "youth_policy": "youth_policy",
            "gov24": "gov24_benefit",
            "gov24_benefit": "gov24_benefit",
            "local": "bokji_local",
            "bokji_local": "bokji_local",
            "central": "bokji_central",
            "bokji_central": "bokji_central",
        }
        source = aliases.get(request.source, request.source)
        return f"{source}:{request.policy_id}"
    return None


def _policy_from_record(record: dict[str, Any], candidate: dict[str, Any] | None = None,
                        deadline: dict[str, Any] | None = None) -> dict[str, Any]:
    """공통 레코드와 도구 결과를 화면 응답 정책 형식으로 바꾼다."""
    candidate = candidate or {}
    deadline = deadline or {}
    return Policy(
        policy_id=record["id"],
        title=record["title"],
        source=record.get("provider_name") or record["source_api"],
        collected_at=record.get("collected_at") or "",
        reason="; ".join(candidate.get("reasons", [])),
        additional_check="; ".join(candidate.get("needs_check", [])),
        benefit=record.get("support_content") or "",
        eligibility="; ".join(filter(None, [record.get("target_condition"),
                                              record.get("selection_criteria")])),
        documents=record.get("required_documents") or "",
        application=record.get("application_method") or "",
        deadline=(" · ".join(filter(None, [
            deadline.get("status") or candidate.get("status"),
            deadline.get("application_period_raw") or record.get("application_period_raw"),
            ("마감 " + deadline["deadline_at"]) if deadline.get("deadline_at") else "",
        ])) or "일정 확인 필요"),
        source_url=record.get("source_url") or None,
    ).model_dump(mode="json")


def build_graph() -> Any:
    """설계 문서의 분류·보완·조건·검색·검증·답변 흐름을 컴파일한다."""
    async def classify(state: GraphState) -> dict[str, Any]:
        """질문을 다섯 가지 정책 안내 유형으로 분류한다."""
        request = BotRequest.model_validate(state["request"])
        if request.action == "recommend":
            intent = "recommend"
        elif request.action == "detail":
            intent = "application"
        else:
            result = await _chat_model().with_structured_output(IntentResult).ainvoke(
                load_prompt("intent", question=request.question)
            )
            intent = result.intent
        return {"intent": intent, **_mark(state, "질문 분류")}

    async def complete_input(state: GraphState) -> dict[str, Any]:
        """추천에 필요한 사용자 조건이 없으면 필요한 값만 요청한다."""
        request = BotRequest.model_validate(state["request"])
        if state["intent"] == "recommend" and request.user_profile is None:
            return {
                "status": "need_input",
                "answer": "맞춤 추천을 위해 만 나이, 시·도와 시·군·구, 취업 상태, 관심 분야를 알려 주세요.",
                **_mark(state, "입력 보완"),
            }
        return {"status": "continue", **_mark(state, "입력 보완")}

    # LangGraph가 동기 노드를 별도 스레드에서 실행하게 해 Discord의 이벤트 루프를 비워 둔다.
    def compare_conditions(state: GraphState) -> dict[str, Any]:
        """추천 요청의 사용자 조건을 팀 필터 도구로 비교한다."""
        request = BotRequest.model_validate(state["request"])
        if state["intent"] != "recommend" or request.user_profile is None:
            return {"candidates": [], **_mark(state, "조건 비교")}
        profile = request.user_profile
        interest = {
            "지원금": "지원", "복지": "복지", "전체": "청년",
        }.get(profile.interest, profile.interest)
        candidates = match_notices(
            age=profile.age,
            region=profile.region,
            interest=interest,
            employment=profile.employment if profile.employment != "미입력" else "",
        )
        return {"candidates": candidates, **_mark(state, "조건 비교", "match_notices")}

    def retrieve_evidence(state: GraphState) -> dict[str, Any]:
        """후보 정책이나 질문과 가까운 정책 문단 및 마감 근거를 찾는다."""
        request = BotRequest.model_validate(state["request"])
        if state["intent"] == "out_of_scope":
            return {"records": [], "evidence": [], "policies": [], **_mark(state, "근거 검색")}
        candidates = {item["id"]: item for item in state.get("candidates", [])}
        ids = list(candidates)
        if state["intent"] == "recommend" and not ids:
            return {
                "records": [], "evidence": [], "policies": [], "status": "empty",
                "answer": "입력한 조건과 일치하는 공개 정책을 찾지 못했어요. 관심 분야를 바꾸거나 공식 출처에서 확인해 주세요.",
                **_mark(state, "근거 검색", "match_notices"),
            }
        records = {row["id"]: row for row in fetch_notices()}
        if state["intent"] != "recommend":
            requested_id = _record_id(request)
            ids = [row["id"] for row in records.values()
                   if row["title"].casefold() in request.question.casefold()][:3]
            if requested_id and (not ids or request.action == "detail"):
                # 이전 선택이 사라졌더라도 다른 정책의 서류나 기한을 대신 안내하지 않는다.
                ids = [requested_id] if requested_id in records else []
            elif not ids:
                matches = search_paragraphs(request.question, limit=6)
                ids = list(dict.fromkeys(item["record_id"] for item in matches if item["record_id"] in records))[:3]
        evidence: list[dict[str, Any]] = []
        policy_rows = [records[record_id] for record_id in ids if record_id in records]
        policies = []
        for record in policy_rows:
            record_id = record["id"]
            deadline = check_deadline(record_id)
            paragraphs = search_paragraphs(request.question, record_id=record_id, limit=6)
            evidence.extend(item for item in paragraphs if item["record_id"] == record_id)
            policies.append(_policy_from_record(record, candidates.get(record_id), deadline))
            if deadline.get("id") == record_id and deadline.get("status") != "공고 없음":
                evidence.append({
                    "text": f"신청 기간 상태: {deadline.get('status', '일정 확인 필요')}; "
                            f"원문 기간: {deadline.get('application_period_raw') or '미확인'}; "
                            f"마감 시각: {deadline.get('deadline_at') or '미확인'}",
                    "record_id": record_id,
                    "title": record["title"],
                    "source_id": record["source_id"],
                    "source_api": record["source_api"],
                    "section": "신청 기간 도구 결과",
                    "paragraph_number": None,
                    "url": deadline.get("source_url") or record["source_url"],
                    "status": deadline.get("status", "일정 확인 필요"),
                    "application_period_raw": deadline.get("application_period_raw"),
                    "deadline_at": deadline.get("deadline_at"),
                    "tool": "check_deadline",
                })
        if not policy_rows:
            return {"records": [], "evidence": [], "policies": [], "status": "empty",
                    "answer": "공개된 정책 자료에서 관련 사업을 찾지 못했어요. 정책명이나 관심 분야를 바꿔 다시 찾아 주세요.",
                    **_mark(state, "근거 검색", "PGVectorStore")}
        if not evidence:
            return {"records": policy_rows, "evidence": [], "policies": [], "status": "empty",
                    "answer": "정책 자료는 찾았지만 질문에 답할 근거 문단을 찾지 못했어요. 공식 출처에서 내용을 확인해 주세요.",
                    **_mark(state, "근거 검색", "PGVectorStore")}
        return {"records": policy_rows, "evidence": evidence, "policies": policies,
                **_mark(state, "근거 검색", ["PGVectorStore", "check_deadline"])}

    async def verify_evidence(state: GraphState) -> dict[str, Any]:
        """질문과 같은 정책 ID의 원문 근거가 있는지 확인한다."""
        good_evidence = [item for item in state.get("evidence", []) if item.get("text") and item.get("url")]
        if state["intent"] == "out_of_scope":
            return {"status": "out_of_scope", "answer": "공개된 정책 안내에서는 개인별 선정 결과를 확인할 수 없어요. 지원금 선정 여부는 신청한 기관에서, 청약 당첨 여부는 청약홈에서 확인해 주세요.",
                    "evidence": [], **_mark(state, "근거 검증")}
        candidate_ids = {row["id"] for row in state.get("records", [])}
        valid = [item for item in good_evidence if item.get("record_id") in candidate_ids]
        backed_ids = {item["record_id"] for item in valid
                      if not item.get("tool") or state["intent"] == "deadline"}
        if not backed_ids:
            return {"status": "empty", "answer": "요청하신 내용은 공개된 정책 문서에서 찾지 못했어요. 해당 사업의 공식 출처에서 확인해 주세요.",
                    "evidence": [], "policies": [], **_mark(state, "근거 검증")}
        return {"status": "continue", "evidence": [item for item in valid if item["record_id"] in backed_ids],
                "policies": [p for p in state["policies"] if p["policy_id"] in backed_ids],
                **_mark(state, "근거 검증")}

    async def answer(state: GraphState) -> dict[str, Any]:
        """검증된 문단만 모델에 전달해 출처가 있는 답변을 만든다."""
        request = BotRequest.model_validate(state["request"])
        evidence_lines = []
        for item in state["evidence"]:
            citation = "[도구]" if item.get("tool") else f"[문단 {item.get('paragraph_number')}]"
            evidence_lines.append(
                f"정책: {item.get('title')} / 출처 ID: {item.get('source_api')}:{item.get('source_id')} "
                f"/ 구분: {item.get('section')} {citation}\n내용: {item.get('text')}\n공식 링크: {item.get('url')}"
            )
        response = await _chat_model().ainvoke(load_prompt(
            "answer", intent=INTENT_LABELS[state["intent"]], question=request.question,
            evidence="\n\n".join(evidence_lines),
        ))
        text = response.text.strip()
        if not text:
            raise ValueError("정책 답변 본문이 비어 있습니다.")
        return {"status": "success", "answer": text, **_mark(state, "답변·안내")}

    def after_input(state: GraphState) -> str:
        """입력 보완 결과에 따라 그래프를 끝내거나 조건 비교로 보낸다."""
        return "stop" if state.get("status") == "need_input" else "continue"

    def after_retrieval(state: GraphState) -> str:
        """검색 결과가 있으면 검증하고 없으면 안내로 종료한다."""
        return "stop" if state.get("status") == "empty" else "continue"

    def after_verification(state: GraphState) -> str:
        """문서 밖 또는 근거 부족 상태는 모델 호출 없이 응답한다."""
        return "stop" if state.get("status") in {"empty", "out_of_scope"} else "continue"

    workflow = StateGraph(GraphState)
    workflow.add_node("질문 분류", classify)
    workflow.add_node("입력 보완", complete_input)
    workflow.add_node("조건 비교", compare_conditions)
    workflow.add_node("근거 검색", retrieve_evidence)
    workflow.add_node("근거 검증", verify_evidence)
    workflow.add_node("답변·안내", answer)
    workflow.set_entry_point("질문 분류")
    workflow.add_edge("질문 분류", "입력 보완")
    workflow.add_conditional_edges("입력 보완", after_input, {"stop": END, "continue": "조건 비교"})
    workflow.add_edge("조건 비교", "근거 검색")
    workflow.add_conditional_edges("근거 검색", after_retrieval, {"stop": END, "continue": "근거 검증"})
    workflow.add_conditional_edges("근거 검증", after_verification, {"stop": END, "continue": "답변·안내"})
    workflow.add_edge("답변·안내", END)
    return workflow.compile()


class PolicyGraph:
    """Discord가 사용할 비동기 입출력과 BotResponse 직렬화를 제공한다."""

    def __init__(self) -> None:
        """LangGraph를 한 번 컴파일해 보관한다."""
        self._graph = build_graph()

    async def ainvoke(self, request: dict[str, Any]) -> dict[str, Any]:
        """봇 요청을 실행하고 공통 응답 JSON을 반환한다."""
        try:
            parsed = BotRequest.model_validate(request)
            state = await self._graph.ainvoke({
                "request": parsed.model_dump(mode="json"),
                "visited_nodes": [],
                "used_tools": [],
            })
            response = BotResponse(
                status=state.get("status", "success"),
                answer=state.get("answer") or "정책 근거를 확인하지 못했어요. 공식 출처를 확인해 주세요.",
                policies=state.get("policies", [])[:3],
                visited_nodes=state.get("visited_nodes", []),
                used_tools=state.get("used_tools", []),
            )
            return response.model_dump(mode="json")
        except Exception as error:
            LOGGER.error("정책 그래프 실행 실패 (%s)", type(error).__name__)
            return BotResponse(
                status="error",
                answer="정책 자료를 조회하는 중 문제가 생겼어요. 잠시 후 다시 시도해 주세요.",
                visited_nodes=[],
                used_tools=[],
            ).model_dump(mode="json")


_graph: PolicyGraph | None = None


def get_graph() -> PolicyGraph:
    """앱에서 공유할 정책 질의 그래프 인스턴스를 반환한다."""
    global _graph
    if _graph is None:
        _graph = PolicyGraph()
    return _graph


graph = get_graph()
