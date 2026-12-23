"""외부 API를 호출하지 않고 정책 그래프의 근거 연결과 분기를 검증한다."""

import unittest
from unittest.mock import AsyncMock, Mock, patch

from langchain_core.messages import AIMessage

import graph


class PolicyGraphTests(unittest.IsolatedAsyncioTestCase):
    """DB와 모델만 대체하고 실제 LangGraph 노드를 거친 응답을 검사한다."""

    def setUp(self) -> None:
        """서로 다른 공고와 각 공고의 근거를 준비한다."""
        self.records = [
            {"id": f"gov24_benefit:{number}", "source_api": "gov24_benefit",
             "source_id": str(number), "title": title, "source_url": f"https://example.org/{number}"}
            for number, title in enumerate(["첫 정책", "둘째 정책"], start=1)
        ]
        self.model = Mock()
        self.model.ainvoke = AsyncMock(return_value=AIMessage(content="근거가 있는 답변 [문단 1]"))
        self.classifier = self.model.with_structured_output.return_value
        self.classifier.ainvoke = AsyncMock(return_value=graph.IntentResult(intent="application"))
        self.enterContext(patch.object(graph, "_chat_model", return_value=self.model))
        self.fetch = self.enterContext(patch.object(graph, "fetch_notices", return_value=self.records))
        self.search = self.enterContext(patch.object(graph, "search_paragraphs", side_effect=self.paragraphs))
        self.enterContext(patch.object(graph, "check_deadline", side_effect=self.deadline))
        self.enterContext(patch.object(graph, "match_notices", return_value=[
            {"id": row["id"], "reasons": ["관심 분야 일치"]} for row in reversed(self.records)
        ]))

    def paragraphs(self, query: str, record_id: str, limit: int) -> list[dict]:
        """조회한 공고 한 건에 해당하는 문단을 만든다."""
        row = next(r for r in self.records if r["id"] == record_id)
        return [{**row, "record_id": record_id, "paragraph_number": 1, "section": "신청 방법",
                 "url": row["source_url"], "text": f"{row['title']}의 신청 안내"}]

    def deadline(self, record_id: str) -> dict:
        """기한 도구가 반환하는 딕셔너리를 재현한다."""
        return {"id": record_id, "status": "접수 중", "application_period_raw": "상시"}

    async def test_recommend_with_deadline(self) -> None:
        """마감 근거가 문자열로 분해되지 않고 추천 순서가 유지된다."""
        answer = await graph.graph.ainvoke({
            "action": "recommend", "question": "지원 정책 추천",
            "user_profile": {"age": 26, "region": "서울 마포구", "employment": "미취업", "interest": "전체"},
        })
        self.assertEqual(answer["status"], "success")
        self.assertEqual([p["title"] for p in answer["policies"]], ["둘째 정책", "첫 정책"])
        self.assertEqual(answer["policies"][0]["deadline"], "접수 중 · 상시")
        self.assertEqual(self.model.ainvoke.await_args.args[0].count("신청 기간 도구 결과 [도구]"), 2)
        self.classifier.ainvoke.assert_not_awaited()

    async def test_selected_record_only(self) -> None:
        """후속 질문의 근거가 선택한 정책에 한정된다."""
        answer = await graph.graph.ainvoke({
            "action": "question", "question": "어디에서 신청해?", "policy_id": "gov24_benefit:2",
        })
        self.assertEqual(answer["status"], "success")
        self.assertEqual([p["title"] for p in answer["policies"]], ["둘째 정책"])
        self.search.assert_called_once_with("어디에서 신청해?", record_id="gov24_benefit:2", limit=6)
        self.assertNotIn("첫 정책", self.model.ainvoke.await_args.args[0])

    async def test_missing_selection(self) -> None:
        """사라진 정책을 조회하면 다른 정책으로 자동 전환하지 않는다."""
        answer = await graph.graph.ainvoke({
            "action": "detail", "question": "신청 방법", "policy_id": "gov24_benefit:3",
        })
        self.assertEqual(answer["status"], "empty")
        self.search.assert_not_called()
        self.model.ainvoke.assert_not_awaited()

    async def test_no_document_evidence(self) -> None:
        """다른 정책의 문단과 마감 도구만으로 신청 방법을 생성하지 않는다."""
        self.search.side_effect = None
        self.search.return_value = self.paragraphs("신청", "gov24_benefit:1", 1)
        answer = await graph.graph.ainvoke({
            "action": "detail", "question": "신청 방법", "policy_id": "gov24_benefit:2",
        })
        self.assertEqual((answer["status"], answer["policies"]), ("empty", []))
        self.model.ainvoke.assert_not_awaited()

    async def test_out_of_scope(self) -> None:
        """개인 선정 결과는 DB 검색이나 답변 생성을 거치지 않는다."""
        self.classifier.ainvoke.return_value = graph.IntentResult(intent="out_of_scope")
        answer = await graph.graph.ainvoke({"action": "question", "question": "제가 당첨됐나요?"})
        self.assertEqual(answer["status"], "out_of_scope")
        self.fetch.assert_not_called()
        self.model.ainvoke.assert_not_awaited()
