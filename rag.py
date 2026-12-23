"""정책 문단을 Upstage 임베딩과 PostgreSQL 벡터 검색으로 다룬다."""

import argparse
import asyncio
import os
import sys
from dataclasses import dataclass
from functools import lru_cache
from math import isfinite
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import psycopg
from psycopg.types.json import Json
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
                    "embedding_model": EMBEDDING_MODEL,
                },
            ))
    return documents


@dataclass
class IndexPlan:
    """쓰기 전에 검증한 문단과 새 임베딩을 한 트랜잭션에 전달한다."""

    record_ids: list[str]
    documents: list[Document]
    embeddings: dict[str, list[float]]


def document_id(document: Document) -> str:
    """기존 색인과 같은 정책 ID·문단 번호로 안정적인 식별자를 만든다."""
    return str(uuid5(NAMESPACE_URL,
                     f"{document.metadata['record_id']}:{document.metadata['paragraph_number']}"))


def prepare_index(connection: psycopg.Connection, notices: list[dict[str, Any]]) -> IndexPlan:
    """기존 문단과 달라진 내용만 임베딩하고 DB를 바꾸기 전에 전부 검증한다."""
    record_ids = [notice["id"] for notice in notices]
    documents = paragraph_documents(notices)
    if not record_ids or not documents:
        raise ValueError("정책이나 문단이 비어 있어 색인을 중단합니다.")
    exists = connection.execute(
        "SELECT to_regclass(%s)", (f"{SCHEMA_NAME}.{TABLE_NAME}",)
    ).fetchone()[0]
    if not exists:
        engine = PGEngine.from_connection_string(url=_engine_url())
        engine.init_vectorstore_table(
            table_name=TABLE_NAME, schema_name=SCHEMA_NAME,
            vector_size=len(get_embeddings().embed_query("청년 정책 지원 내용")),
        )
    previous = {
        str(identifier): (content, metadata or {}, has_vector)
        for identifier, content, metadata, has_vector in connection.execute(
            f"SELECT langchain_id, content, langchain_metadata, embedding IS NOT NULL "
            f"FROM {SCHEMA_NAME}.{TABLE_NAME} "
            "WHERE langchain_metadata->>'record_id' = ANY(%s::text[])", (record_ids,)
        )
    }
    changed = [document for document in documents if (
        document_id(document) not in previous
        or previous[document_id(document)][0] != document.page_content
        or not previous[document_id(document)][2]
        or previous[document_id(document)][1].get("embedding_model", EMBEDDING_MODEL) != EMBEDDING_MODEL
    )]
    embeddings: dict[str, list[float]] = {}
    for start in range(0, len(changed), 32):
        batch = changed[start:start + 32]
        vectors = get_embeddings().embed_documents([document.page_content for document in batch])
        if len(vectors) != len(batch) or any(
            not vector or not all(isfinite(value) for value in vector) for vector in vectors
        ):
            raise ValueError("임베딩 응답의 개수나 벡터 값을 확인하세요.")
        embeddings.update((document_id(document), vector) for document, vector in zip(batch, vectors))
    return IndexPlan(record_ids, documents, embeddings)


def write_index(connection: psycopg.Connection, plan: IndexPlan) -> int:
    """문단 교체와 사라진 문단 정리를 호출자의 트랜잭션 안에서 처리한다."""
    table = f"{SCHEMA_NAME}.{TABLE_NAME}"
    with connection.cursor() as cursor:
        updates = [(Json(document.metadata), document_id(document)) for document in plan.documents
                   if document_id(document) not in plan.embeddings]
        if updates:
            cursor.executemany(f"UPDATE {table} SET langchain_metadata = %s WHERE langchain_id = %s::uuid", updates)
        inserts = [(document_id(document), document.page_content,
                    str([float(value) for value in plan.embeddings[document_id(document)]]),
                    Json(document.metadata)) for document in plan.documents if document_id(document) in plan.embeddings]
        if inserts:
            cursor.executemany(
                f"INSERT INTO {table} (langchain_id, content, embedding, langchain_metadata) "
                "VALUES (%s::uuid, %s, %s::vector, %s) ON CONFLICT (langchain_id) DO UPDATE SET "
                "content = EXCLUDED.content, embedding = EXCLUDED.embedding, "
                "langchain_metadata = EXCLUDED.langchain_metadata", inserts,
            )
    identifiers = [document_id(document) for document in plan.documents]
    connection.execute(
        f"DELETE FROM {table} WHERE langchain_metadata->>'record_id' = ANY(%s::text[]) "
        "AND NOT (langchain_id = ANY(%s::uuid[]))", (plan.record_ids, identifiers),
    )
    count = connection.execute(
        f"SELECT count(*) FROM {table} WHERE langchain_metadata->>'record_id' = ANY(%s::text[])",
        (plan.record_ids,),
    ).fetchone()[0]
    if count != len(plan.documents):
        raise ValueError("벡터 문단 수가 맞지 않아 갱신을 취소합니다.")
    return count


def index_notices() -> int:
    """달라진 문단과 메타데이터를 원자적으로 색인하고 사라진 문단을 정리한다."""
    notices = fetch_notices()
    with psycopg.connect(database_url(), autocommit=True, connect_timeout=12,
                         prepare_threshold=None) as connection:
        plan = prepare_index(connection, notices)
        with connection.transaction():
            count = write_index(connection, plan)
    get_vector_store.cache_clear()
    return count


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
