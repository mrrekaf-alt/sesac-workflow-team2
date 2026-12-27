"""등록된 정책을 공공 API에서 다시 읽고 정책·벡터 DB를 함께 갱신한다."""

import argparse
import copy
import json
import logging
import os
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import uuid4
from xml.etree.ElementTree import ParseError

import psycopg
from psycopg.types.json import Jsonb

import ingest
from db import SOURCES, TABLE, TYPES, database_url, write_notices
from rag import prepare_index, write_index

ROOT = Path(__file__).resolve().parent
KST = timezone(timedelta(hours=9))
STATE_TABLE = "youth_support.refresh_state"
JOB_NAME = "policy_daily"
LEASE_MINUTES = 30
LOGGER = logging.getLogger("policy_refresh")
KEY_NAMES = {"youth": "YOUTH_POLICY_API_KEY", "gov24": "GOV24_API_KEY",
             "local": "BOKJI_LOCAL_API_KEY", "central": "BOKJI_CENTRAL_API_KEY"}


def api_key(source: str) -> str:
    """출처별 키를 우선하고 기존 공공데이터포털 공용 키 설정도 지원한다."""
    key = os.getenv(KEY_NAMES[source])
    if not key and source != "youth":
        key = os.getenv("DATA_GO_KR_API_KEY")
    if not key:
        raise ValueError(f"{source} API 인증 설정을 확인하세요.")
    return key


def fetch_snapshot(connection: psycopg.Connection) -> list[dict[str, Any]]:
    """새 정책을 임의로 추가하지 않고 현재 DB의 등록 정책과 원본 응답을 읽는다."""
    fields = ", ".join(TYPES)
    return [row[0] for row in connection.execute(
        f"SELECT row_to_json(n) FROM (SELECT {fields} FROM {TABLE} ORDER BY id) n"
    )]


def collect_notice(previous: dict[str, Any]) -> dict[str, Any]:
    """출처와 ID가 같은 최신 상세만 받아 기존 수집기로 정규화한다."""
    source = next(name for name, api in SOURCES.items() if api == previous["source_api"])
    identifier = previous["source_id"]
    key = api_key(source)
    if source == "youth":
        params = dict(apiKeyNm=key, pageNum=1, pageSize=1, rtnType="json", plcyNo=identifier)
        payload = json.loads(ingest.read_url(ingest.API + "?" + urlencode(params))[0])
        if str(payload.get("resultCode")) != "200":
            raise ValueError("온통청년 응답 오류")
        rows = payload["result"]["youthPolicyList"]
        if len(rows) != 1 or str(rows[0]["plcyNo"]) != identifier:
            raise ValueError("온통청년 정책 ID 불일치 또는 조회 불가")
        # API 원문이 같으면 이미 확인한 마감 시각과 근거를 보존한다.
        if json.loads(previous["raw_payload"]) == rows[0]:
            refreshed = copy.deepcopy(previous)
            refreshed["collected_at"] = datetime.now(KST).isoformat()
            return refreshed
        record = ingest.collect(rows[0])
    else:
        args = argparse.Namespace(source=source, policy_id=identifier, keyword=None, page=1, size=1)
        rows = (ingest.government_rows if source == "gov24" else ingest.welfare_rows)(key, args)
        if len(rows) != 1:
            raise ValueError("서비스 상세 조회 결과가 한 건이 아닙니다.")
        summary, detail = rows[0]
        if source in {"local", "central"}:
            # 상세 API에 없는 목록의 지역 정보를 등록 정책에서 이어받는다.
            summary = {"ctpvNm": previous.get("region"), "sggNm": previous.get("district"),
                       "jurMnofNm": previous.get("provider_name"), **summary}
        record = ingest.public_record(source, summary, detail)
    refreshed = ingest.team_record(source, record)
    if refreshed["id"] != previous["id"]:
        raise ValueError("수집 전후 정책 ID가 달라 갱신을 중단합니다.")
    return refreshed


def validate_notices(notices: list[dict[str, Any]]) -> None:
    """불완전하거나 중복된 API 응답이 기존 정상 자료를 덮어쓰지 않게 한다."""
    if not notices:
        raise ValueError("등록된 정책이 없습니다.")
    identifiers: set[str] = set()
    for notice in notices:
        identifier = notice["id"]
        if (identifier in identifiers or set(notice) != set(TYPES)
                or notice["source_api"] not in SOURCES.values()
                or identifier != f"{notice['source_api']}:{notice['source_id']}"
                or not all(notice.get(key) for key in
                           ("title", "source_url", "raw_payload", "paragraphs", "collected_at"))):
            raise ValueError("정책 스키마, ID 또는 필수 근거가 올바르지 않습니다.")
        identifiers.add(identifier)
        for field, kind in TYPES.items():
            value = notice[field]
            if value is None:
                continue
            if ((kind == "text" and not isinstance(value, str))
                    or (kind == "integer" and type(value) is not int)
                    or (kind == "jsonb" and not isinstance(value, list))):
                raise ValueError("정책 필드의 타입이 올바르지 않습니다.")
            if kind in {"date", "timestamptz"}:
                parsed = datetime.fromisoformat(value)
                if kind == "timestamptz" and parsed.utcoffset() is None:
                    raise ValueError("수집 시각에 시간대가 없습니다.")
        if not any(isinstance(paragraph, dict) and str(paragraph.get("text") or "").strip()
                   for paragraph in notice["paragraphs"]):
            raise ValueError("정책의 근거 문단이 비어 있습니다.")


def collect_with_retry(previous: dict[str, Any]) -> dict[str, Any]:
    """일시적인 API 오류는 세 번까지 재시도하고 인증 정보는 기록하지 않는다."""
    for attempt in range(3):
        try:
            refreshed = collect_notice(previous)
            validate_notices([refreshed])
            return refreshed
        except (OSError, ValueError, KeyError, TypeError, ParseError) as error:
            LOGGER.warning("API 조회 실패: %s, 시도 %s/3 (%s)",
                           previous["id"], attempt + 1, type(error).__name__)
            if attempt == 2:
                raise RuntimeError(f"정책 재수집 실패: {previous['id']} ({type(error).__name__})") from None
            time.sleep(2 ** attempt)
    raise RuntimeError("API 재시도 종료")


def claim_run(connection: psycopg.Connection, run_id: str, force: bool) -> bool:
    """DB 임대로 다른 PC의 중복 실행과 같은 날의 중복 성공 실행을 막는다."""
    connection.execute("CREATE SCHEMA IF NOT EXISTS youth_support")
    connection.execute(f"""CREATE TABLE IF NOT EXISTS {STATE_TABLE} (
        job_name text PRIMARY KEY, run_id uuid, status text NOT NULL,
        started_at timestamptz, finished_at timestamptz, lease_until timestamptz,
        last_success_at timestamptz, stats jsonb NOT NULL DEFAULT '{{}}'::jsonb)""")
    return connection.execute(f"""INSERT INTO {STATE_TABLE}
        (job_name, run_id, status, started_at, lease_until)
        VALUES (%s, %s::uuid, 'running', now(), now() + make_interval(mins => %s))
        ON CONFLICT (job_name) DO UPDATE SET run_id = EXCLUDED.run_id, status = 'running',
            started_at = now(), finished_at = NULL, lease_until = EXCLUDED.lease_until,
            stats = '{{}}'::jsonb
        WHERE ({STATE_TABLE}.lease_until IS NULL OR {STATE_TABLE}.lease_until < now())
          AND (%s OR {STATE_TABLE}.last_success_at IS NULL OR
            ({STATE_TABLE}.last_success_at AT TIME ZONE 'Asia/Seoul')::date
              < (now() AT TIME ZONE 'Asia/Seoul')::date)
        RETURNING run_id""", (JOB_NAME, run_id, LEASE_MINUTES, force)).fetchone() is not None


def heartbeat(connection: psycopg.Connection, run_id: str) -> None:
    """수집 중 임대를 연장하고 다른 실행으로 소유권이 넘어가면 중단한다."""
    changed = connection.execute(f"UPDATE {STATE_TABLE} SET lease_until = now() + make_interval(mins => %s) "
                                 "WHERE job_name = %s AND run_id = %s::uuid AND status = 'running'",
                                 (LEASE_MINUTES, JOB_NAME, run_id)).rowcount
    if changed != 1:
        raise RuntimeError("갱신 작업의 실행 소유권이 만료됐습니다.")


def refresh_once(force: bool = False) -> dict[str, Any]:
    """재수집과 임베딩을 준비한 뒤 정책·벡터·성공 시각을 한꺼번에 확정한다."""
    run_id = str(uuid4())
    report: dict[str, Any] = {"run_id": run_id, "started_at": datetime.now(KST).isoformat(),
                              "status": "running", "stage": "claim", "collected": 0}
    with psycopg.connect(database_url(), connect_timeout=12, autocommit=True,
                         prepare_threshold=None) as connection:
        if not claim_run(connection, run_id, force):
            return {**report, "status": "skipped", "reason": "실행 중이거나 오늘 이미 갱신 완료"}
        try:
            previous = fetch_snapshot(connection)
            validate_notices(previous)
            for source in {notice["source_api"] for notice in previous}:
                api_key(next(name for name, api in SOURCES.items() if api == source))
            report["stage"] = "collect"
            refreshed = []
            for notice in previous:
                heartbeat(connection, run_id)
                refreshed.append(collect_with_retry(notice))
                report["collected"] = len(refreshed)
                LOGGER.info("API 재수집 %s/%s: %s", len(refreshed), len(previous), notice["id"])
            validate_notices(refreshed)
            report["stage"] = "embed"
            heartbeat(connection, run_id)
            plan = prepare_index(connection, refreshed)
            report.update(notices=len(refreshed), paragraphs=len(plan.documents),
                          reembedded=len(plan.embeddings), sources=dict(Counter(
                              notice["source_api"] for notice in refreshed)))
            report["stage"] = "publish"
            with connection.transaction():
                owned = connection.execute(f"SELECT run_id::text FROM {STATE_TABLE} "
                                           "WHERE job_name = %s FOR UPDATE", (JOB_NAME,)).fetchone()
                if not owned or owned[0] != run_id:
                    raise RuntimeError("갱신 작업의 실행 소유권이 바뀌었습니다.")
                write_notices(connection, refreshed)
                saved = dict(connection.execute(f"SELECT id, collected_at FROM {TABLE} "
                                                 "WHERE id = ANY(%s::text[]) FOR UPDATE",
                                                 ([notice["id"] for notice in refreshed],)).fetchall())
                if any(saved[notice["id"]] != datetime.fromisoformat(notice["collected_at"])
                       for notice in refreshed):
                    raise RuntimeError("더 최신인 정책이 있어 이전 색인으로 덮어쓰지 않습니다.")
                write_index(connection, plan)
                report.update(status="success", stage="complete", finished_at=datetime.now(KST).isoformat())
                connection.execute(f"UPDATE {STATE_TABLE} SET status = 'success', finished_at = now(), "
                                   "last_success_at = now(), lease_until = NULL, stats = %s "
                                   "WHERE job_name = %s AND run_id = %s::uuid",
                                   (Jsonb(report), JOB_NAME, run_id))
            LOGGER.info("정책·벡터 DB 갱신 완료: 정책 %s건, 문단 %s개, 재임베딩 %s개",
                        report["notices"], report["paragraphs"], report["reembedded"])
        except Exception as error:
            report.update(status="failed", error_type=type(error).__name__,
                          finished_at=datetime.now(KST).isoformat())
            LOGGER.error("갱신 중단: 단계 %s (%s). 기존 정책·벡터 DB를 유지합니다.",
                         report["stage"], report["error_type"])
            connection.execute(f"UPDATE {STATE_TABLE} SET status = 'failed', finished_at = now(), "
                               "lease_until = NULL, stats = %s WHERE job_name = %s AND run_id = %s::uuid",
                               (Jsonb(report), JOB_NAME, run_id))
    return report


def refresh_status() -> dict[str, Any]:
    """키를 노출하지 않고 마지막 실행 상태와 성공 시각을 조회한다."""
    with psycopg.connect(database_url(), connect_timeout=12, prepare_threshold=None) as connection:
        if not connection.execute("SELECT to_regclass(%s)", (STATE_TABLE,)).fetchone()[0]:
            return {"status": "not_started"}
        row = connection.execute(f"SELECT row_to_json(s) FROM (SELECT status, started_at, finished_at, "
                                 f"last_success_at, stats FROM {STATE_TABLE} WHERE job_name = %s) s",
                                 (JOB_NAME,)).fetchone()
    return row[0] if row else {"status": "not_started"}


def main() -> int:
    """예약 작업은 기본 실행을 사용하고 수동 점검에는 상태·강제 실행을 제공한다."""
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--force", action="store_true", help="오늘 성공했어도 다시 갱신")
    group.add_argument("--status", action="store_true", help="마지막 성공·실패 상태만 조회")
    args = parser.parse_args()
    folder = ROOT / "outputs"
    folder.mkdir(exist_ok=True)
    handler = RotatingFileHandler(folder / "refresh.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, handlers=[handler])
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    LOGGER.setLevel(logging.INFO)
    try:
        report = refresh_status() if args.status else refresh_once(force=args.force)
    except Exception as error:
        report = {"status": "failed", "error_type": type(error).__name__}
        LOGGER.error("갱신 작업을 시작하거나 상태를 기록하지 못했습니다 (%s)", type(error).__name__)
    if not args.status and report["status"] != "skipped":
        temporary = folder / f"refresh-{uuid4().hex}.tmp"
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(folder / "refresh-latest.json")
    print(json.dumps(report, ensure_ascii=True))
    return int(report["status"] == "failed")


if __name__ == "__main__":
    raise SystemExit(main())
