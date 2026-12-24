"""Railway 실행 모드와 Discord 연결 상태 점검을 검증한다."""

import json
import os
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from aiohttp.test_utils import TestClient, TestServer

from activity_server import create_activity_app
import railway_start


class ActivityHealthTests(unittest.IsolatedAsyncioTestCase):
    """봇이 연결되기 전에는 배포가 정상으로 판정되지 않는지 검사한다."""

    async def client(self, ready: bool) -> TestClient:
        """외부 Discord 인증 호출 없이 상태 점검용 서버를 연다."""
        bot = Mock(demo=False)
        bot.is_ready.return_value = ready
        client = TestClient(TestServer(create_activity_app(Mock(), "public-id", "test-secret", bot)))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def test_disconnected_is_not_healthy(self) -> None:
        """HTTP 서버만 살아 있고 Discord가 끊겼으면 503을 반환한다."""
        client = await self.client(False)
        response = await client.get("/healthz")
        self.assertEqual(response.status, 503)
        self.assertFalse((await response.json())["discord_connected"])

    async def test_connected_health_hides_credentials(self) -> None:
        """정상 응답은 연결 상태와 백엔드만 공개하고 비밀키를 포함하지 않는다."""
        client = await self.client(True)
        response = await client.get("/healthz")
        self.assertEqual(response.status, 200)
        data = await response.json()
        self.assertEqual(data, {"status": "ok", "discord_connected": True, "backend": "graph"})
        self.assertNotIn("test-secret", json.dumps(data))


class RailwayStartTests(unittest.TestCase):
    """배포 시 시연 백엔드가 선택되거나 갱신 시각이 바뀌는 회귀를 막는다."""

    def test_real_backend_and_activity_arguments(self) -> None:
        """필수 환경변수가 있으면 실제 그래프와 Activity로 시작한다."""
        names = ["DISCORD_BOT_TOKEN", "DISCORD_GUILD_ID", "DISCORD_LAUNCHER_CHANNEL_ID",
                 "ACTIVITY_CLIENT_ID", "ACTIVITY_CLIENT_SECRET", "SUPABASE_DB_URL", "UPSTAGE_API_KEY"]
        with patch.dict(os.environ, dict.fromkeys(names, "test"), clear=True):
            arguments = railway_start.bot_arguments()
        self.assertEqual(arguments[arguments.index("--backend") + 1], "graph")
        self.assertIn("--activity", arguments)
        self.assertNotIn("mock", arguments)

    def test_missing_secret_is_rejected_without_value(self) -> None:
        """환경변수가 빠지면 이름만 안내하고 시연 모드로 대체하지 않는다."""
        with patch.dict(os.environ, {"DISCORD_BOT_TOKEN": "SECRET"}, clear=True), self.assertRaises(ValueError) as caught:
            railway_start.bot_arguments()
        self.assertIn("ACTIVITY_CLIENT_SECRET", str(caught.exception))
        self.assertNotIn("SECRET", str(caught.exception).replace("ACTIVITY_CLIENT_SECRET", ""))

    def test_next_refresh_uses_korean_time(self) -> None:
        """서버가 UTC여도 한국 시간 03시에 맞춰 다음 실행을 정한다."""
        before = datetime(2026, 12, 23, 17, 59, tzinfo=timezone.utc)
        target = railway_start.next_refresh(before)
        self.assertEqual(target.isoformat(), "2026-12-24T03:00:00+09:00")
        self.assertEqual(railway_start.next_refresh(target), target + timedelta(days=1))

    def test_failed_refresh_retries_after_thirty_minutes(self) -> None:
        """자동 갱신 실패가 봇을 종료하지 않고 30분 후 재시도로 이어진다."""
        stop = threading.Event()
        result = Mock(returncode=1, stdout='{"status":"failed","collected":0}')
        with patch("railway_start.subprocess.run", return_value=result), patch.object(
            stop, "wait", side_effect=lambda _: stop.set()
        ) as wait:
            railway_start.refresh_worker(stop)
        wait.assert_called_once_with(1800)


if __name__ == "__main__":
    unittest.main()
