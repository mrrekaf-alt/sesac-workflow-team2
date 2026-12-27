"""외부 호출 없이 갱신 실패의 보존 조건과 색인 재사용을 검증한다."""

import copy
import json
import os
import unittest
from datetime import datetime
from unittest.mock import MagicMock, Mock, patch

from db import read_notices
import rag
import refresh


class RefreshCollectionTests(unittest.TestCase):
    """다른 정책 응답과 불완전한 상세가 갱신에 섞이지 않는지 확인한다."""

    def setUp(self) -> None:
        """등록된 실제 문서 형식을 가진 로컬 자료를 준비한다."""
        self.notices = read_notices()

    def test_empty_and_duplicate_records_are_rejected(self) -> None:
        """빈 수집 결과나 중복 정책은 정상 자료를 대체하지 못한다."""
        for notices in ([], [self.notices[0], self.notices[0]]):
            with self.assertRaises(ValueError):
                refresh.validate_notices(notices)

    def test_missing_evidence_is_rejected(self) -> None:
        """API가 빈 문단을 반환한 경우 기존 근거를 덮어쓰지 않는다."""
        notice = copy.deepcopy(self.notices[0])
        notice["paragraphs"] = [{"text": "  "}]
        with self.assertRaises(ValueError):
            refresh.validate_notices([notice])

    def test_api_keys_support_individual_and_shared_settings(self) -> None:
        """별도 서비스 키가 우선하고 기존 공용 키도 유지된다."""
        with patch.dict(os.environ, {"DATA_GO_KR_API_KEY": "shared", "GOV24_API_KEY": "individual"}, clear=True):
            self.assertEqual(refresh.api_key("gov24"), "individual")
            self.assertEqual(refresh.api_key("local"), "shared")
            with self.assertRaises(ValueError):
                refresh.api_key("youth")

    def test_unchanged_youth_preserves_verified_deadline(self) -> None:
        """동일 API 원문이면 확인한 마감 근거를 보존하고 수집 시각만 갱신한다."""
        previous = next(notice for notice in self.notices if notice["source_api"] == "youth_policy")
        payload = {"resultCode": 200, "result": {"youthPolicyList": [json.loads(previous["raw_payload"])]}}
        with patch("refresh.api_key", return_value="test"), patch("ingest.read_url", return_value=(
            json.dumps(payload).encode(), "utf-8"
        )), patch("ingest.collect") as collect:
            current = refresh.collect_notice(previous)
        self.assertNotEqual(current["collected_at"], previous["collected_at"])
        self.assertEqual(current["evidence"], previous["evidence"])
        self.assertEqual(current["deadline_at"], previous["deadline_at"])
        collect.assert_not_called()

    def test_wrong_policy_id_is_rejected(self) -> None:
        """정상 응답 코드여도 다른 정책 ID의 내용이면 거절한다."""
        previous = next(notice for notice in self.notices if notice["source_api"] == "youth_policy")
        payload = {"resultCode": 200, "result": {"youthPolicyList": [{"plcyNo": "wrong"}]}}
        with patch("refresh.api_key", return_value="test"), patch("ingest.read_url", return_value=(
            json.dumps(payload).encode(), "utf-8"
        )), self.assertRaises(ValueError):
            refresh.collect_notice(previous)

    def test_welfare_detail_preserves_region_from_list(self) -> None:
        """상세에 지역이 없어도 서울 한정 사업이 전국 사업으로 변하지 않는다."""
        previous = next(notice for notice in self.notices if notice["source_api"] == "bokji_local")
        previous = {**previous, "region": "서울특별시", "district": "동작구"}
        detail = {"servId": previous["source_id"], "servNm": previous["title"],
                  "sprtTrgtCn": "청년", "alwServCn": "지원 안내"}
        with patch("refresh.api_key", return_value="test"), patch("ingest.welfare_rows", return_value=[
            ({"servId": previous["source_id"]}, detail)
        ]):
            current = refresh.collect_notice(previous)
        self.assertEqual((current["region"], current["district"]), ("서울특별시", "동작구"))

    def test_retry_does_not_expose_secret_error_message(self) -> None:
        """네트워크 예외의 인증 URL을 재시도 로그나 상위 예외에 남기지 않는다."""
        with patch("refresh.collect_notice", side_effect=OSError("https://example.org/?key=SECRET")) as collect, patch(
            "refresh.time.sleep"
        ), self.assertLogs("policy_refresh", level="WARNING") as logs:
            with self.assertRaises(RuntimeError) as caught:
                refresh.collect_with_retry(self.notices[0])
        self.assertEqual(collect.call_count, 3)
        self.assertNotIn("SECRET", str(caught.exception) + " ".join(logs.output))


class IncrementalIndexTests(unittest.TestCase):
    """내용 변경과 문단 삭제가 색인에 정확하게 반영되는지 확인한다."""

    def setUp(self) -> None:
        """한 정책의 한 문단과 기존 벡터 상태를 준비한다."""
        self.notice = {"id": "gov24_benefit:one", "source_api": "gov24_benefit", "source_id": "one",
                       "title": "지원 정책", "source_url": "https://example.org", "collected_at": "new",
                       "paragraphs": [{"section": "제출 서류", "text": "해당없음"}]}
        self.document = rag.paragraph_documents([self.notice])[0]
        self.connection = MagicMock()

    def prepare_existing(self, content: str, has_vector: bool = True) -> None:
        """문단의 내용과 임베딩 존재 여부를 DB 응답으로 제공한다."""
        exists = Mock()
        exists.fetchone.return_value = ("youth_support.policy_paragraphs",)
        self.connection.execute.side_effect = [exists, [
            (rag.document_id(self.document), content, {"collected_at": "old"}, has_vector)
        ]]

    def test_only_timestamp_changed_reuses_embedding(self) -> None:
        """매일 수집 시각만 달라진 문단에는 임베딩 사용량이 발생하지 않는다."""
        self.prepare_existing("해당없음")
        with patch("rag.get_embeddings") as embeddings:
            plan = rag.prepare_index(self.connection, [self.notice])
        self.assertEqual(plan.embeddings, {})
        self.assertEqual(plan.documents[0].metadata["collected_at"], "new")
        embeddings.assert_not_called()

    def test_changed_or_missing_vector_is_reembedded(self) -> None:
        """내용이 달라지거나 기존 벡터가 없으면 새 벡터를 준비한다."""
        for content, exists in (("통장 사본", True), ("해당없음", False)):
            self.prepare_existing(content, exists)
            with patch("rag.get_embeddings") as embeddings:
                embeddings.return_value.embed_documents.return_value = [[0.1, 0.2]]
                plan = rag.prepare_index(self.connection, [self.notice])
            self.assertEqual(len(plan.embeddings), 1)
            embeddings.return_value.embed_documents.assert_called_once_with(["해당없음"])

    def test_invalid_embedding_aborts_before_writes(self) -> None:
        """임베딩이 누락되거나 유효하지 않은 값이면 색인 계획을 만들지 않는다."""
        for vectors in ([], [[float("nan")]], [[]]):
            self.prepare_existing("이전 내용")
            with patch("rag.get_embeddings") as embeddings, self.assertRaises(ValueError):
                embeddings.return_value.embed_documents.return_value = vectors
                rag.prepare_index(self.connection, [self.notice])

    def test_removed_paragraph_cleanup_is_scoped(self) -> None:
        """사라진 문단 정리가 갱신한 정책 밖의 근거를 지우지 않는다."""
        self.connection.execute.return_value.fetchone.return_value = (1,)
        plan = rag.IndexPlan([self.notice["id"]], [self.document], {})
        self.assertEqual(rag.write_index(self.connection, plan), 1)
        deletion = next(call for call in self.connection.execute.call_args_list if call.args[0].startswith("DELETE"))
        self.assertEqual(deletion.args[1], ([self.notice["id"]], [rag.document_id(self.document)]))


class RefreshTransactionTests(unittest.TestCase):
    """게시 전 실패와 게시 중 실패가 성공으로 기록되지 않는지 확인한다."""

    def setUp(self) -> None:
        """API와 DB 연결만 격리하고 실제 갱신 순서와 예외 처리를 실행한다."""
        self.notice = read_notices()[0]
        self.connection = Mock()
        self.connection.transaction.return_value.__enter__ = Mock()
        self.connection.transaction.return_value.__exit__ = Mock(return_value=False)
        self.run_id = "00000000-0000-0000-0000-000000000001"
        connected = self.enterContext(patch("refresh.psycopg.connect"))
        connected.return_value.__enter__.return_value = self.connection
        self.enterContext(patch("refresh.database_url", return_value="unused"))
        self.enterContext(patch("refresh.uuid4", return_value=self.run_id))
        self.claim = self.enterContext(patch("refresh.claim_run", return_value=True))
        self.enterContext(patch("refresh.heartbeat"))
        self.enterContext(patch("refresh.api_key", return_value="test"))
        self.enterContext(patch("refresh.fetch_snapshot", return_value=[self.notice]))
        self.collect = self.enterContext(patch("refresh.collect_with_retry", return_value=self.notice))
        self.plan = rag.IndexPlan([self.notice["id"]], rag.paragraph_documents([self.notice]), {})
        self.prepare = self.enterContext(patch("refresh.prepare_index", return_value=self.plan))
        self.write_notices = self.enterContext(patch("refresh.write_notices"))
        self.write_index = self.enterContext(patch("refresh.write_index"))
        self.connection.execute.side_effect = self.execute

    def execute(self, query: str, params: tuple = ()) -> Mock:
        """실행 소유권과 정책의 저장된 수집 시각을 조회한다."""
        result = Mock()
        result.fetchone.return_value = (self.run_id,)
        result.fetchall.return_value = [(self.notice["id"], datetime.fromisoformat(self.notice["collected_at"]))]
        return result

    def test_daily_or_concurrent_duplicate_skips_api(self) -> None:
        """오늘 이미 성공했거나 다른 작업이 실행 중이면 외부 API를 부르지 않는다."""
        self.claim.return_value = False
        self.assertEqual(refresh.refresh_once()["status"], "skipped")
        self.collect.assert_not_called()
        self.write_notices.assert_not_called()

    def test_api_failure_keeps_both_stores(self) -> None:
        """API 단계에서 실패하면 정책이나 벡터 테이블에 쓰지 않는다."""
        self.collect.side_effect = RuntimeError("failed")
        with self.assertLogs("policy_refresh", level="ERROR"):
            report = refresh.refresh_once()
        self.assertEqual((report["status"], report["stage"]), ("failed", "collect"))
        self.prepare.assert_not_called()
        self.write_notices.assert_not_called()
        self.write_index.assert_not_called()

    def test_embedding_failure_keeps_both_stores(self) -> None:
        """임베딩 요청 실패도 정책 DB 적재 전에 중단한다."""
        self.prepare.side_effect = RuntimeError("failed")
        with self.assertLogs("policy_refresh", level="ERROR"):
            report = refresh.refresh_once()
        self.assertEqual((report["status"], report["stage"]), ("failed", "embed"))
        self.write_notices.assert_not_called()
        self.write_index.assert_not_called()

    def test_vector_write_failure_leaves_transaction_with_error(self) -> None:
        """벡터 쓰기 실패가 정책 적재와 같은 트랜잭션을 롤백하게 한다."""
        self.write_index.side_effect = RuntimeError("failed")
        with self.assertLogs("policy_refresh", level="ERROR"):
            report = refresh.refresh_once()
        self.assertEqual((report["status"], report["stage"]), ("failed", "publish"))
        transaction = self.connection.transaction.return_value
        self.assertIs(transaction.__exit__.call_args.args[0], RuntimeError)
        self.assertFalse(any("last_success_at = now()" in call.args[0]
                             for call in self.connection.execute.call_args_list))

    def test_success_commits_both_stores(self) -> None:
        """두 DB 쓰기가 끝난 경우에만 성공 시각을 기록한다."""
        report = refresh.refresh_once()
        self.assertEqual((report["status"], report["stage"]), ("success", "complete"))
        self.write_notices.assert_called_once()
        self.write_index.assert_called_once()
        self.assertEqual(self.connection.transaction.return_value.__exit__.call_args.args, (None, None, None))
        self.assertTrue(any("last_success_at = now()" in call.args[0]
                            for call in self.connection.execute.call_args_list))


if __name__ == "__main__":
    unittest.main()
