"""사용자 질문을 분류하고 정책 근거를 확인해 BotResponse를 만든다."""

import logging
import os
import re
from functools import lru_cache
from typing import Any, Literal, TypedDict

from langchain_upstage import ChatUpstage
from langgraph.graph import END, StateGraph
from pydantic import BaseModel, Field

from db import fetch_notices
from prompts import load_prompt
from rag import search_paragraphs
from schema import OUT_OF_SCOPE, BotRequest, BotResponse, Policy, UserProfile
from tools import (
    ALIASES, PROVINCES, check_deadline, interest_matches, match_notices,
    policy_key, profile_matches, province,
)

LOGGER = logging.getLogger(__name__)


class IntentResult(BaseModel):
    """질문 유형 분류 결과다."""

    intent: Literal["recommend", "eligibility", "application", "deadline", "out_of_scope"]
    reason: str = Field(default="")
    subject: str = Field(default="")


class GraphState(TypedDict, total=False):
    """LangGraph 노드 사이에서 전달하는 요청, 검색 근거와 응답 상태다."""

    request: dict[str, Any]
    intent: str
    subject: str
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
    return ChatUpstage(model="solar-mini-4-5")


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


def _compact(text: str) -> str:
    """정책명 사이의 공백과 문장 부호 차이를 무시한다."""
    return re.sub(r"[\W_]", "", text.casefold())


def _conflicts(question: str, profile: UserProfile | None) -> bool:
    """질문에 새로 명시한 조건이 저장한 조건과 충돌하는지 확인한다."""
    if not profile:
        return False
    home, *districts = profile.region.split()
    words = re.findall(r"[가-힣]+", question)
    for word in words:
        place = re.sub(r"(에서|에는|에|의|도요|지역|거주자|사는)$", "", word)
        if place in ALIASES or province(place) in PROVINCES.values():
            if province(place) != province(home):
                return True
        if (place.endswith(("구", "군")) and len(place) >= 2 and place not in districts
                and not place.endswith(("가구", "누구", "친구", "요구", "창구", "인구", "문구"))):
            if re.search(rf"{place}\s*(?:거주|지역|청년|지원|정책|에서|사는|에\s*살)", question):
                return True
    if any(int(age) != profile.age for age in re.findall(r"(?<!\d)(\d{1,3})\s*(?:세|살)(?!\s*(?:이하|이상|미만|초과))", question)):
        return True
    work = {"미취업": r"재직자|직장인|자영업", "재직": r"미취업|무직|실업자|자영업",
            "자영업": r"미취업|무직|실업자|직장인"}
    if profile.employment in work and re.search(work[profile.employment], question):
        return True
    topic = {"주거": r"취업\s*지원|구직|자격시험|인턴|창업", "취업": r"월세|주거|임차|전세|주택|청약|창업",
             "복지": r"구직|인턴|취업\s*지원|창업|청약"}
    return profile.interest in topic and bool(re.search(topic[profile.interest], question))


def _refuse(state: GraphState, node: str) -> dict[str, Any]:
    """범위 밖 질문에는 카드나 근거가 섞이지 않게 한다."""
    return {"status": "out_of_scope", "answer": OUT_OF_SCOPE, "policies": [], "evidence": [],
            **_mark(state, node)}


def _matches_profile(row: dict, profile: UserProfile | None) -> bool:
    """선택이나 직접 검색으로 추천 필터를 우회하지 않도록 한다."""
    if not profile:
        return True
    interest = "지원" if profile.interest == "지원금" else profile.interest
    return (profile_matches(row, profile.age, profile.region, profile.employment)
            and bool(interest_matches(row, interest)))


def _profile_text(profile: UserProfile | None) -> str:
    """사용자가 입력한 조건만 표시한다."""
    if profile is None:
        return "미입력"
    return f"만 {profile.age}세 · {profile.region} · {profile.employment} · {profile.interest}"


def _application_sections(question: str) -> set[str]:
    """질문에서 명시한 신청 항목의 원문 문단 이름을 고른다."""
    sections = set()
    if re.search("서류|준비물|증빙|통장사본", question):
        sections.add("제출 서류")
    if re.search(r"신청\s*방법|어디|어떻게|절차", question):
        sections.add("신청 방법")
    return sections


def build_graph() -> Any:
    """설계 문서의 분류·보완·조건·검색·검증·답변 흐름을 컴파일한다."""
    async def classify(state: GraphState) -> dict[str, Any]:
        """질문을 다섯 가지 정책 안내 유형으로 분류한다."""
        request = BotRequest.model_validate(state["request"])
        subject = ""
        text = _compact(request.question)
        if _conflicts(request.question, request.user_profile) or re.search(
            r"당첨결과|당첨됐|선정됐|선정결과|선정여부|합격여부|날씨|맛집|로또|주식추천|영화추천", text
        ):
            intent = "out_of_scope"
        elif request.action == "detail":
            intent = "application"
        elif request.action == "recommend" and text in {
            "내조건에맞는정책을추천해주세요", "지원정책추천", "추천", "맞춤추천", "정책추천",
        }:
            intent = "recommend"
        else:
            result = await _chat_model().with_structured_output(IntentResult).ainvoke(
                load_prompt("intent", question=request.question,
                            selected="있음" if request.policy_id else "없음")
            )
            intent = result.intent
            subject = _compact(result.subject) if result.subject else ""
            if subject not in text:
                subject = ""
        return {"intent": intent, "subject": subject, **_mark(state, "질문 분류")}

    async def complete_input(state: GraphState) -> dict[str, Any]:
        """추천에 필요한 사용자 조건이 없으면 필요한 값만 요청한다."""
        request = BotRequest.model_validate(state["request"])
        if state["intent"] == "out_of_scope":
            return _refuse(state, "입력 보완")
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
            "지원금": "지원",
        }.get(profile.interest, profile.interest)
        candidates = match_notices(
            age=profile.age,
            region=profile.region,
            interest=interest,
            employment=profile.employment if profile.employment != "미입력" else "",
            strict_region=True,
        )
        return {"candidates": candidates, **_mark(state, "조건 비교", "match_notices")}

    def retrieve_evidence(state: GraphState) -> dict[str, Any]:
        """후보 정책이나 질문과 가까운 정책 문단 및 마감 근거를 찾는다."""
        request = BotRequest.model_validate(state["request"])
        candidates = {item["id"]: item for item in state.get("candidates", [])}
        ids = list(candidates)
        if state["intent"] == "recommend" and not ids:
            return _refuse(state, "근거 검색")
        records = {row["id"]: row for row in fetch_notices()}
        subject = state.get("subject", "")
        if state["intent"] != "recommend":
            requested_id = _record_id(request)
            text = _compact(request.question)
            ids = [key for key, row in records.items() if _compact(row["title"]) in text]
            if request.action == "detail" or (requested_id and not ids and not subject):
                ids = [requested_id] if requested_id in records else []
            elif not ids and subject:
                ids = [key for key, row in records.items() if subject in _compact(row["title"])]
            elif not ids:
                matches = search_paragraphs(request.question, limit=6)
                ids = list(dict.fromkeys(item["record_id"] for item in matches if item["record_id"] in records))
                # 벡터 검색은 무관한 질문에도 가까운 문단을 돌려주므로 제목 단서가 필요하다.
                ids = [key for key in ids if any(
                    word in text for word in re.findall(r"[가-힣A-Za-z]{2,}", records[key]["title"])
                    if word not in {"지원", "지급", "사업", "안내", "청년", "지원사업"}
                )]
        unique = {}
        for key in ids:
            row = records.get(key)
            if not row or not _matches_profile(row, request.user_profile):
                continue
            if subject and subject not in _compact(row["title"]):
                continue
            unique.setdefault(policy_key(row), key)
        if not unique and (ids or subject or state["intent"] == "recommend" or not _record_id(request)):
            return _refuse(state, "근거 검색")
        ids = list(unique.values())[:3]
        evidence: list[dict[str, Any]] = []
        policy_rows = [records[record_id] for record_id in ids if record_id in records]
        policies = []
        for record in policy_rows:
            record_id = record["id"]
            deadline = check_deadline(record_id)
            matches = search_paragraphs(request.question, record_id=record_id, limit=6)
            required = _application_sections(request.question) if state["intent"] == "application" else set()
            # '해당없음'처럼 짧은 원문도 요청한 항목이면 검색 순위와 무관하게 근거에 포함한다.
            direct = [
                {"record_id": record_id, "title": record["title"],
                 "source_id": record["source_id"], "source_api": record["source_api"],
                 "section": paragraph["section"], "paragraph_number": number,
                 "text": paragraph["text"], "url": paragraph.get("url") or record["source_url"]}
                for number, paragraph in enumerate(record.get("paragraphs") or [], 1)
                if paragraph.get("section") in required
                and isinstance(paragraph.get("text"), str) and paragraph["text"].strip()
            ]
            direct_keys = {(item["record_id"], item["paragraph_number"], item["section"]) for item in direct}
            evidence.extend(direct)
            evidence.extend(item for item in matches if (
                item.get("record_id"), item.get("paragraph_number"), item.get("section")) not in direct_keys)
            policy_rows_for_id = [row for row in policy_rows if row["id"] == record_id]
            if policy_rows_for_id:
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
            policies.append(_policy_from_record(record, candidates.get(record_id), deadline))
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
        evidence = state["evidence"]
        lines = []
        for index, item in enumerate(evidence, 1):
            citation = "[도구]" if item.get("tool") else f"[문단 {item['paragraph_number']}]"
            lines.append(f"{index}. {item['title']} / {item['section']} {citation}\n{item['text']}")
        response = await _chat_model().ainvoke(load_prompt(
            "answer", intent=INTENT_LABELS[state["intent"]], profile=_profile_text(request.user_profile),
            evidence="\n\n".join(lines), question=request.question,
        ))
        # 모델은 근거를 고르기만 한다. 출력할 문장은 검증된 공고에서 직접 꺼낸다.
        selection = response.text.strip()
        if request.action == "question" and state["intent"] != "recommend" and (
            selection == "0" or not re.fullmatch(r"\d+(?:\s*,\s*\d+)*", selection)
        ):
            return _refuse(state, "답변·안내")
        chosen = []
        if re.fullmatch(r"\d+(?:\s*,\s*\d+)*", selection):
            for number in dict.fromkeys(int(x) for x in selection.split(",") if len(x.strip()) <= 5):
                if 1 <= number <= len(evidence):
                    chosen.append(evidence[number - 1])
        result = []
        if state["intent"] == "recommend":
            result.append(f"**{_profile_text(request.user_profile)}** 조건으로 찾은 후보입니다. "
                          "소득 등 추가 요건은 아래 카드에서 확인해 주세요. [도구]")
        for policy in state["policies"]:
            key = policy["policy_id"]
            available = [e for e in evidence if e["record_id"] == key]
            picked = [e for e in chosen if e["record_id"] == key]
            if state["intent"] == "recommend":
                picked = [e for e in picked + available if e["section"] in {"지원 내용", "사업 설명"}][:1]
            elif state["intent"] == "deadline":
                picked = [e for e in available if e.get("tool")] + [e for e in picked if not e.get("tool")]
            elif state["intent"] == "application":
                required = _application_sections(request.question)
                front = [e for e in available if e["section"] in required]
                picked = front + [e for e in picked if e not in front]
            if not picked:
                picked = [e for e in available if not e.get("tool")][:1]
            snippets = []
            for item in picked[:4]:
                if item.get("tool"):
                    snippets.append(f"신청 기간 [도구]  {policy['deadline']}")
                else:
                    body = item["text"].strip()
                    limit = 155 if len(state["policies"]) > 1 else 245
                    if len(body) > limit:
                        body = body[:limit].rstrip() + "…"
                    snippets.append(f"{item['section']} [문단 {item['paragraph_number']}]  {body}")
            if snippets:
                result.append(f"**{policy['title']}**\n" + "\n".join(snippets))
        return {"status": "success", "answer": "\n\n".join(result), **_mark(state, "답변·안내")}

    def after_input(state: GraphState) -> str:
        """입력 보완 결과에 따라 그래프를 끝내거나 조건 비교로 보낸다."""
        return "stop" if state.get("status") in {"need_input", "out_of_scope"} else "continue"

    def after_retrieval(state: GraphState) -> str:
        """검색 결과가 있으면 검증하고 없으면 안내로 종료한다."""
        return "stop" if state.get("status") in {"empty", "out_of_scope"} else "continue"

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
