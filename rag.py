"""정책 문단을 Upstage 임베딩과 PostgreSQL 벡터 검색으로 다룬다."""

import argparse
import asyncio
import os
import sys
from functools import lru_cache
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import psycopg
from langchain_core.documents import Document
from langchain_postgres import PGEngine, PGVectorStore
from langchain_upstage import UpstageEmbeddings

from db import database_url, fetch_notices

if sys.platform == "win32":
    # psycopg 비동기 연결은 Windows 기본 Proactor 루프에서 실행되지 않는다.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

TABLE_NAME = "policy_paragraphs"
SCHEMA_NAME = "youth_support"
EMBEDDING_MODEL = "solar-embedding-1-large"


@lru_cache(maxsize=1)
def get_embeddings() -> UpstageEmbeddings:
    """환경변수의 Upstage 키를 사용하는 임베딩 객체를 만든다."""
    if not os.getenv("UPSTAGE_API_KEY"):
        raise ValueError("UPSTAGE_API_KEY 설정을 확인하세요.")
    return UpstageEmbeddings(model=EMBEDDING_MODEL)


def _engine_url() -> str:
    """psycopg3 드라이버를 지정한 SQLAlchemy 연결 주소를 만든다."""
    return database_url().replace("postgresql://", "postgresql+psycopg://", 1)


@lru_cache(maxsize=1)
def get_vector_store() -> PGVectorStore:
    """팀 DB의 정책 문단 벡터 테이블에 연결한다."""
    engine = PGEngine.from_connection_string(url=_engine_url())
    return PGVectorStore.create_sync(
        engine=engine,
        table_name=TABLE_NAME,
        schema_name=SCHEMA_NAME,
        embedding_service=get_embeddings(),
    )


def paragraph_documents(notices: list[dict[str, Any]]) -> list[Document]:
    """공고의 출처별 문단을 번호와 원문 링크가 있는 문서로 만든다."""
    documents: list[Document] = []
    for notice in notices:
        for number, paragraph in enumerate(notice.get("paragraphs") or [], start=1):
            text = (paragraph.get("text") or "").strip()
            if not text:
                continue
            documents.append(Document(
                page_content=text,
                metadata={
                    "record_id": notice["id"],
                    "source_api": notice["source_api"],
                    "source_id": notice["source_id"],
                    "title": notice["title"],
                    "section": paragraph.get("section") or "정책 안내",
                    "paragraph_number": number,
                    "url": paragraph.get("url") or notice["source_url"],
                    "collected_at": notice.get("collected_at") or "",
                },
            ))
    return documents


def index_notices() -> int:
    """공고 DB의 문단을 벡터 테이블에 추가하고 색인 수를 반환한다."""
    notices = fetch_notices()
    documents = paragraph_documents(notices)
    if not documents:
        return 0
    engine = PGEngine.from_connection_string(url=_engine_url())
    dimension = len(get_embeddings().embed_query("청년 정책 지원 내용"))
    with psycopg.connect(database_url(), connect_timeout=12) as connection:
        exists = connection.execute(
            "SELECT to_regclass(%s)", (f"{SCHEMA_NAME}.{TABLE_NAME}",)
        ).fetchone()[0]
    if not exists:
        engine.init_vectorstore_table(
            table_name=TABLE_NAME,
            vector_size=dimension,
            schema_name=SCHEMA_NAME,
        )
    store = PGVectorStore.create_sync(
        engine=engine,
        table_name=TABLE_NAME,
        schema_name=SCHEMA_NAME,
        embedding_service=get_embeddings(),
    )
    document_ids = [
        str(uuid5(NAMESPACE_URL, f"{doc.metadata['record_id']}:{doc.metadata['paragraph_number']}"))
        for doc in documents
    ]
    store.add_documents(documents, ids=document_ids)
    get_vector_store.cache_clear()
    return len(documents)


def search_paragraphs(query: str, record_id: str | None = None, limit: int = 6) -> list[dict[str, Any]]:
    """질문과 가까운 문단을 찾고 필요하면 정책 ID로 검색 범위를 제한한다."""
    filters = {"record_id": record_id} if record_id else None
    matches = get_vector_store().similarity_search(query, k=limit, filter=filters)
    return [
        {"text": doc.page_content, **doc.metadata}
        for doc in matches
    ]


def main() -> None:
    """--index 옵션으로 DB의 정책 문단을 벡터 테이블에 색인한다."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index", action="store_true", help="정책 문단 임베딩 색인")
    args = parser.parse_args()
    if args.index:
        print(f"정책 문단 색인 완료: {index_notices()}건")
    else:
        parser.error("--index 옵션을 지정하세요.")


if __name__ == "__main__":
    main()
