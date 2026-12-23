"""거주 지역을 확인하지 못한 공고의 노출 순서와 안내를 검증한다."""
import unittest
from unittest.mock import patch

from db import read_notices
from tools import match_notices


class NoticeRegionTests(unittest.TestCase):
    def test_gwangsan_for_seoul_resident(self) -> None:
        """서울 거주자에게 지역 미확인 공고를 하위에 두고 확인할 조건을 알린다."""
        rows = {row["id"]: row for row in read_notices()}
        gwangsan = rows["youth_policy:20261126005400214897"]
        national = rows["gov24_benefit:149200005023"]
        local = rows["gov24_benefit:318000000413"]
        with patch("tools.fetch_notices", return_value=[gwangsan, national, local]), patch(
            "tools.deadline_status", return_value="접수 중"
        ):
            results = match_notices(27, "서울 영등포구", "취업", "미취업")
            self.assertEqual({r["id"] for r in results[:2]}, {national["id"], local["id"]})
            self.assertEqual(results[-1]["id"], gwangsan["id"])
            self.assertIn("거주 요건 확인 필요", results[-1]["needs_check"][0])
            self.assertIn("서울 영등포구", results[-1]["needs_check"][0])
            other = match_notices(27, "서울 관악구", "취업", "미취업")
            self.assertNotIn(local["id"], [r["id"] for r in other])
