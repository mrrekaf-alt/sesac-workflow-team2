"""외부 API를 호출하지 않고 정책 그래프의 근거 연결과 분기를 검증한다."""

import unittest
from datetime import datetime
from unittest.mock import AsyncMock, Mock, patch

from langchain_core.messages import AIMessage

import graph
import tools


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
        self.model.ainvoke = AsyncMock(return_value=AIMessage(content="1"))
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

    def prepare_document_record(self, documents: str | None) -> None:
        """실제 장애처럼 서류 문단만 벡터 검색의 상위 여섯 개에서 누락시킨다."""
        record = self.records[1]
        record["required_documents"] = documents
        record["paragraphs"] = [
            {"section": "신청 방법", "text": "큐넷 홈페이지에서 접수 시 신청", "url": record["source_url"]},
            *[{"section": "지원 내용", "text": "국가기술자격시험 응시료 지원", "url": record["source_url"]}
              for _ in range(5)],
            {"section": "제출 서류", "text": documents, "url": record["source_url"]},
        ]
        self.records[0]["paragraphs"] = [
            {"section": "제출 서류", "text": "다른 정책의 주민등록등본", "url": self.records[0]["source_url"]},
        ]
        self.search.side_effect = None
        self.search.return_value = [
            {**paragraph, "record_id": record["id"], "title": record["title"],
             "paragraph_number": number}
            for number, paragraph in enumerate(record["paragraphs"][:6], 1)
        ]

    async def test_explicit_no_documents_outside_top_six(self) -> None:
        """검색에서 빠진 해당없음 문단도 같은 정책의 정상 근거로 답한다."""
        self.prepare_document_record("해당없음")
        result = await graph.graph.ainvoke(dict(
            action="question", question="이 정책 신청에 필요한 구비서류는 무엇인가요?",
            policy_id="gov24_benefit:2"))
        self.assertEqual(result["status"], "success")
        self.assertIn("제출 서류 [문단 7]  해당없음", result["answer"])
        self.assertEqual([p["policy_id"] for p in result["policies"]], ["gov24_benefit:2"])
        prompt = self.model.ainvoke.await_args.args[0]
        self.assertIn("제출 서류 [문단 7]\n해당없음", prompt)
        self.assertNotIn("다른 정책의 주민등록등본", prompt)

    async def test_application_and_documents_together(self) -> None:
        """신청 절차와 서류를 함께 물어도 두 항목의 원문 근거를 유지한다."""
        self.prepare_document_record("해당없음")
        result = await graph.graph.ainvoke(dict(
            action="detail", question="구비서류와 신청 절차를 알려 주세요.", policy_id="gov24_benefit:2"))
        self.assertEqual(result["status"], "success")
        self.assertIn("제출 서류 [문단 7]  해당없음", result["answer"])
        self.assertIn("신청 방법 [문단 1]  큐넷 홈페이지에서 접수 시 신청", result["answer"])

    async def test_missing_documents_are_not_declared_none(self) -> None:
        """서류 문단이 비어 있으면 해당없음이라는 근거를 새로 만들지 않는다."""
        self.model.ainvoke.return_value = AIMessage(content="0")
        for documents in (None, "", "   "):
            with self.subTest(documents=documents):
                self.prepare_document_record(documents)
                result = await graph.graph.ainvoke(dict(
                    action="question", question="구비서류는 무엇인가요?", policy_id="gov24_benefit:2"))
                self.assertEqual(result["status"], "out_of_scope")
                self.assertEqual(result["policies"], [])
                self.assertNotIn("제출 서류 [문단 7]", self.model.ainvoke.await_args.args[0])

    async def test_documents_do_not_bypass_profile(self) -> None:
        """서류 근거가 있어도 입력 조건과 충돌하는 지역 질문은 차단한다."""
        self.prepare_document_record("해당없음")
        result = await graph.graph.ainvoke(dict(
            action="question", question="경기도 청년 지원금의 구비서류는 무엇인가요?",
            policy_id="gov24_benefit:2", user_profile=dict(
                age=26, region="서울 마포구", employment="미취업", interest="전체")))
        self.assertEqual((result["status"], result["answer"], result["policies"]),
                         ("out_of_scope", "해당없음", []))
        self.fetch.assert_not_called()
        self.search.assert_not_called()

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

    async def test_block_incompatible_request(self) -> None:
        """유효한 이전 선택이 있어도 새 질문의 연령·지역·취업·분야 불일치를 차단한다."""
        profile = dict(age=23, region="서울 노원구", employment="재직", interest="취업")
        for text in ("부산에서 취업 정책 추천", "만 42세 취업 정책", "미취업 지원금 추천",
                     "청년주택드림 청약통장 신청 방법", "강남구 거주자만 받는 지원"):
            result = await graph.graph.ainvoke(dict(
                action="question", question=text, user_profile=profile, policy_id="gov24_benefit:1"))
            self.assertEqual((result["status"], result["answer"], result["policies"]),
                             ("out_of_scope", "해당없음", []), text)
        self.fetch.assert_not_called()
        self.model.ainvoke.assert_not_awaited()

    async def test_direct_title_guard(self) -> None:
        """제목을 직접 입력해도 지역 제한을 건너뛸 수 없다."""
        self.records[0].update(region_code="12330")
        profile = dict(age=23, region="서울 노원구", employment="재직", interest="전체")
        result = await graph.graph.ainvoke(dict(action="question", question="첫 정책 자세히", user_profile=profile))
        self.assertEqual(result["answer"], "해당없음")
        self.search.assert_not_called()

    async def test_verified_extract(self) -> None:
        """대답에는 모델이 선택한 근거 원문만 쓴다."""
        result = await graph.graph.ainvoke(dict(action="question", question="신청 방법", policy_id="gov24_benefit:2"))
        self.assertIn("둘째 정책의 신청 안내", result["answer"])
        self.assertIn("[문단 1]", result["answer"])
        self.model.ainvoke.return_value = AIMessage(content="근거와 다른 100만원 지원")
        result = await graph.graph.ainvoke(dict(action="question", question="신청 방법", policy_id="gov24_benefit:2"))
        self.assertEqual(result["answer"], "해당없음")
        self.assertFalse(result["policies"])

    async def test_profile_in_recommendation(self) -> None:
        """생성 문구가 입력 조건을 덮어쓰지 않는다."""
        self.model.ainvoke.return_value = AIMessage(content="입력 조건이 없습니다.")
        result = await graph.graph.ainvoke(dict(
            action="recommend", question="추천",
            user_profile=dict(age=23, region="서울 노원구", employment="재직", interest="전체")))
        self.assertIn("만 23세 · 서울 노원구 · 재직 · 전체", result["answer"])
        self.assertNotIn("조건이 없습니다", result["answer"])

    async def test_unrelated_recommendation(self) -> None:
        """추천이라는 단어만으로 일반 질문을 정책 추천으로 처리하지 않는다."""
        self.classifier.ainvoke.return_value = graph.IntentResult(intent="out_of_scope")
        result = await graph.graph.ainvoke(dict(action="question", question="저녁 메뉴 추천해줘"))
        self.assertEqual(result["answer"], "해당없음")
        self.fetch.assert_not_called()


class MatchingTests(unittest.TestCase):
    """수집한 공고의 표기 차이와 불완전한 필드를 재현한다."""

    def test_same_policy_different_agency_labels(self) -> None:
        """중복 식별자가 없어도 자립수당은 한 번만 추천하고 정착금은 남긴다."""
        base = dict(source_url="https://example.org", region=None, district=None, source_id="1",
                    target_condition=None, selection_criteria=None, employment_condition=None,
                    income_condition=None, housing_condition=None, application_start=None,
                    application_end=None, deadline_at=None, application_period_raw="상시")
        rows = [
            dict(base, id="a", source_api="gov24_benefit", title="자립준비청년(보호종료아동) 자립수당 지급",
                 provider_name="보건복지부"),
            dict(base, id="b", source_api="bokji_central", title="자립준비청년 자립수당 지급",
                 provider_name="보건복지부 청년정책팀"),
            dict(base, id="c", source_api="bokji_central", title="자립준비청년 자립정착금 지원",
                 provider_name="보건복지부 청년정책팀"),
        ]
        with patch.object(tools, "fetch_notices", return_value=rows):
            matches = tools.match_notices(23, "서울 노원구", "복지", "재직")
        self.assertEqual(len(matches), 2)
        self.assertEqual(sum("자립수당" in r["title"] for r in matches), 1)
        self.assertTrue(any("자립정착금" in r["title"] for r in matches))

    def test_location_and_employment(self) -> None:
        """지역 미기재 공고, 동명 자치구와 설명에만 있는 취업 조건을 분리한다."""
        row = dict(region_code="12330", description="미취업청년 등에게 상담을 지원합니다.")
        self.assertFalse(tools.profile_matches(row, 23, "서울 노원구", "미취업"))
        self.assertFalse(tools.profile_matches(row, 23, "광주 광산구", "재직"))
        self.assertTrue(tools.profile_matches(row, 23, "광주광역시 광산구", "미취업"))
        self.assertFalse(tools.region_matches(dict(region="서울특별시", district="중구"), "부산 중구"))
        self.assertFalse(tools.region_matches(dict(provider_name="부산광역시 중구"), "서울 중구"))
        self.assertFalse(tools.profile_matches(dict(target_condition="구직단념청년"), 23, "서울 노원구", "재직"))

    def test_discord_region_filter(self) -> None:
        """공용 도구의 추가 확인 대상 중 다른 지역 사업은 Discord 추천에서 제외한다."""
        from db import read_notices

        rows = {row["id"]: row for row in read_notices()}
        local = rows["youth_policy:20261126005400214897"]
        national = rows["gov24_benefit:149200005023"]
        with patch.object(tools, "fetch_notices", return_value=[local, national]), patch.object(
            tools, "deadline_status", return_value="접수 중"
        ):
            for region in ("서울 영등포구", "경기도 수원시"):
                result = tools.match_notices(27, region, "취업", "미취업", strict_region=True)
                self.assertEqual([item["id"] for item in result], [national["id"]])

    def test_different_interest(self) -> None:
        """아동양육비 부가 내용의 취업 단어는 취업 지원으로 간주하지 않는다."""
        row = dict(title="한부모가족 아동양육비 지원", support_content="추가 지원 대상은 취업 준비 청년")
        self.assertFalse(tools.interest_matches(row, "취업"))
        self.assertTrue(tools.interest_matches(row, "복지"))

    def test_deadline_in_description(self) -> None:
        """대상 설명의 명시적인 신청 마감일이 지나면 추천에서 제외한다."""
        row = dict(target_condition="※ '26년 신규수혜자 신청접수 기간: 3.30(월) 09:00 ~ 5.29(금) 16:00까지",
                   application_start=None, application_end=None, deadline_at=None, application_period_raw=None)
        self.assertEqual(tools.deadline_status(row, datetime(2026, 6, 1, tzinfo=tools.KST)), "마감")
