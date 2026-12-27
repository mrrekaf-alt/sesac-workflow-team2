"""Railway에서 실제 정책 Activity 봇과 일일 갱신을 함께 실행한다."""

import json
import logging
import os
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
KST = timezone(timedelta(hours=9))
LOGGER = logging.getLogger("railway_start")


def next_refresh(now: datetime) -> datetime:
    """다음 한국 시간 새벽 3시를 계산한다."""
    local = now.astimezone(KST)
    target = local.replace(hour=3, minute=0, second=0, microsecond=0)
    return target if target > local else target + timedelta(days=1)


def bot_arguments() -> list[str]:
    """환경변수를 검사하고 시연 자료 없이 실행할 봇 인자를 만든다."""
    required = ["DISCORD_BOT_TOKEN", "DISCORD_GUILD_ID", "DISCORD_LAUNCHER_CHANNEL_ID",
                "ACTIVITY_CLIENT_ID", "ACTIVITY_CLIENT_SECRET", "SUPABASE_DB_URL", "UPSTAGE_API_KEY"]
    missing = [name for name in required if not os.getenv(name, "").strip()]
    if missing:
        raise ValueError("Railway 환경변수 누락: " + ", ".join(missing))
    return ["bot.py", "--backend", "graph", "--activity", "--launcher-channel",
            os.environ["DISCORD_LAUNCHER_CHANNEL_ID"], "--post-launcher"]


def refresh_worker(stop: threading.Event) -> None:
    """시작 시 누락된 갱신을 보충하고 이후 새벽 3시와 실패 재시도를 실행한다."""
    while not stop.is_set():
        failed = True
        try:
            result = subprocess.run([sys.executable, "-B", str(ROOT / "refresh.py")],
                                    cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                                    timeout=7200, check=False)
            report = json.loads(result.stdout.strip().splitlines()[-1])
            failed = result.returncode != 0
            LOGGER.info("정책 자동 갱신: %s, 수집 %s건, 문단 %s개", report.get("status"),
                        report.get("collected", 0), report.get("paragraphs", 0))
        except (OSError, ValueError, IndexError, subprocess.TimeoutExpired) as error:
            LOGGER.error("정책 갱신 프로세스 오류 (%s)", type(error).__name__)
        now = datetime.now(KST)
        wait = 1800 if failed else (next_refresh(now) - now).total_seconds()
        LOGGER.info("다음 정책 갱신 확인: %s", (now + timedelta(seconds=wait)).isoformat())
        stop.wait(wait)


def main() -> int:
    """실제 그래프 봇을 시작하고 종료하면 갱신 예약도 종료한다."""
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        arguments = bot_arguments()
    except ValueError as error:
        LOGGER.error("%s", error)
        return 1
    os.environ.setdefault("ACTIVITY_HOST", "0.0.0.0")
    stop = threading.Event()
    if os.getenv("POLICY_REFRESH_ENABLED", "0") == "1":
        threading.Thread(target=refresh_worker, args=(stop,), daemon=True,
                         name="policy-daily-refresh").start()
    from bot import main as run_bot

    sys.argv = arguments
    LOGGER.info("실제 정책 DB와 Discord Activity 백엔드를 시작합니다.")
    try:
        run_bot()
        return 0
    finally:
        stop.set()


if __name__ == "__main__":
    raise SystemExit(main())
