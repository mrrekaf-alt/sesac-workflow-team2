"""팀 공통 공고 JSON을 점검하고 Supabase PostgreSQL에 적재한다."""
import argparse
import json
import os
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parent
TABLE = "youth_support.notices"
SOURCES = {"youth": "youth_policy", "gov24": "gov24_benefit",
           "local": "bokji_local", "central": "bokji_central"}
TEXT_FIELDS = """id source_api source_id duplicate_group_id title provider_name region district
region_code employment_condition income_condition housing_condition target_condition selection_criteria
condition_codes_json description support_content application_period_raw application_method
required_documents application_url source_url last_updated raw_payload""".split()
TYPES = {**dict.fromkeys(TEXT_FIELDS, "text"), "target_age_min": "integer", "target_age_max": "integer",
         "application_start": "date", "application_end": "date", "collected_at": "timestamptz",
         "deadline_at": "timestamptz", "paragraphs": "jsonb", "evidence": "jsonb", "lookup": "jsonb"}


def read_notices() -> list[dict]:
    """DB 연결 전에 파일의 ID, 스키마, 날짜와 필수 근거를 확인한다."""
    notices = []
    ids = set()
    for path in sorted((ROOT / "data/docs").glob("*/*.json")):
        row = json.loads(path.read_text(encoding="utf-8"))
        if set(row) != set(TYPES) or not all(row.get(key) for key in
                ("title", "source_url", "raw_payload", "paragraphs", "collected_at")):
            raise ValueError(f"{path.name}: 공통 스키마 또는 필수 필드 확인 필요")
        source = SOURCES.get(path.parent.name)
        if not source or row["id"] != f"{source}:{path.stem}" or row["id"] in ids or (
                row["source_api"], row["source_id"]) != (source, path.stem):
            raise ValueError(f"{path.name}: ID 중복 또는 출처 불일치")
        for field, kind in TYPES.items():
            value = row[field]
            if value is None:
                continue
            if kind == "text" and not isinstance(value, str) or kind == "integer" and type(value) is not int:
                raise ValueError(f"{path.name}: {field} 타입 오류")
            if kind == "jsonb" and not isinstance(value, list):
                raise ValueError(f"{path.name}: {field} 배열 필요")
            if kind == "date":
                date.fromisoformat(value)
            if kind == "timestamptz" and datetime.fromisoformat(value).utcoffset() is None:
                raise ValueError(f"{path.name}: {field} 시간대 필요")
        ids.add(row["id"])
        notices.append(row)
    if not notices:
        raise ValueError("적재할 공고 파일이 없습니다.")
    return notices


def database_url() -> str:
    """로컬 또는 배포 환경의 DB 접속 설정을 읽는다."""
    if (ROOT / ".env").is_file():
        load_dotenv(ROOT / ".env", encoding="utf-8-sig", interpolate=False)
    dsn = os.getenv("SUPABASE_DB_URL")
    if not dsn:
        raise ValueError("SUPABASE_DB_URL 설정을 확인하세요.")
    return dsn.replace("postgresql+psycopg://", "postgresql://", 1).replace(
        "postgresql+asyncpg://", "postgresql://", 1)


def fetch_notices(notice_id: str | None = None) -> list[dict]:
    """챗봇이 사용할 공고와 문단을 DB에서 읽고 내부 원본 응답은 제외한다."""
    fields = ", ".join(k for k in TYPES if k not in {"raw_payload", "lookup"})
    query = f"SELECT row_to_json(n) FROM (SELECT {fields} FROM {TABLE}"
    params = ()
    if notice_id is not None:
        query += " WHERE id = %s"
        params = (notice_id,)
    try:
        with psycopg.connect(database_url(), connect_timeout=12, prepare_threshold=None) as conn:
            return [row[0] for row in conn.execute(query + " ORDER BY id) n", params)]
    except psycopg.Error:
        raise RuntimeError("공고 DB 조회 실패") from None


def write_notices(connection: psycopg.Connection, notices: list[dict]) -> int:
    """호출자의 트랜잭션에 공고를 적재해 벡터 색인과 함께 확정할 수 있게 한다."""
    columns = ", ".join(TYPES)
    definition = ", ".join(f"{name} {kind}" for name, kind in TYPES.items())
    updates = ", ".join(f"{name} = EXCLUDED.{name}" for name in TYPES if name != "id")
    ids = [row["id"] for row in notices]
    connection.execute("CREATE SCHEMA IF NOT EXISTS youth_support")
    connection.execute(f"CREATE TABLE IF NOT EXISTS {TABLE} ({definition}, PRIMARY KEY (id), UNIQUE (source_api, source_id))")
    connection.execute(f"""INSERT INTO {TABLE} AS saved ({columns})
            SELECT {columns} FROM jsonb_populate_recordset(NULL::{TABLE}, %s)
            ON CONFLICT (id) DO UPDATE SET {updates}
            WHERE saved.collected_at <= EXCLUDED.collected_at AND saved IS DISTINCT FROM EXCLUDED""",
                     (Jsonb(notices),))
    found = connection.execute(f"SELECT count(*) FROM {TABLE} WHERE id = ANY(%s::text[])", (ids,)).fetchone()[0]
    if found != len(ids):
        raise ValueError("저장 후 조회 건수가 입력과 달라 적재를 취소했습니다.")
    return found


def load_notices(dsn: str, notices: list[dict]) -> int:
    """한 트랜잭션에서 공고를 삽입·갱신하고 입력한 ID 전체를 다시 조회한다."""
    dsn = dsn.replace("postgresql+psycopg://", "postgresql://", 1).replace(
        "postgresql+asyncpg://", "postgresql://", 1)
    with psycopg.connect(dsn, connect_timeout=12, prepare_threshold=None) as connection:
        return write_notices(connection, notices)


def main() -> None:
    """기본 실행은 로컬 검증이며 --apply를 지정하면 DB에 적재한다."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="검증 후 Supabase에 저장")
    args = parser.parse_args()
    notices = read_notices()
    print(f"입력 검증 {len(notices)}건", dict(Counter(row["source_api"] for row in notices)))
    if args.apply:
        if (ROOT / ".env").is_file():
            load_dotenv(ROOT / ".env", encoding="utf-8-sig", interpolate=False)
        dsn = os.getenv("SUPABASE_DB_URL")
        if not dsn:
            sys.exit("SUPABASE_DB_URL 설정을 확인하세요.")
        try:
            count = load_notices(dsn, notices)
        except psycopg.Error as error:
            sys.exit(f"DB 적재 실패 ({type(error).__name__}, SQLSTATE {error.sqlstate or '-'}). 접속 설정과 테이블 권한을 확인하세요.")
        print(f"{TABLE} 적재 및 ID 확인 완료: {count}건")


if __name__ == "__main__":
    main()
