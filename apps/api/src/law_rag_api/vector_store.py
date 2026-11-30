"""Private precomputed-vector storage; model calls happen outside DB operations."""

import json
import math
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from numbers import Real
from typing import Any
from uuid import UUID

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_postgres import PGEngine, PGVectorStore
from pydantic import SecretStr
from sqlalchemy import Connection, event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from .database import postgresql_url
from .law_chunks import CHUNK_SCHEMA

EMBEDDING_MODEL = "nvidia/nemotron-3.5-embed-8b"
EMBEDDING_DIMENSIONS = 4096
# This is our serialization/configuration revision, not a provider weights digest.
EMBEDDING_SPEC = f"{EMBEDDING_MODEL}|{EMBEDDING_DIMENSIONS}|passage-query|v1"
MAX_BATCH = 100


class VectorStoreError(Exception):
    pass


class _PrecomputedOnly(Embeddings):
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise VectorStoreError("explicit_embedding_required")

    def embed_query(self, text: str) -> list[float]:
        raise VectorStoreError("explicit_embedding_required")


def validate_vector(vector: Sequence[float]) -> None:
    if (
        len(vector) != EMBEDDING_DIMENSIONS
        or any(
            isinstance(v, bool) or not isinstance(v, Real) or not math.isfinite(v) for v in vector
        )
        or not any(v != 0 for v in vector)
    ):
        raise VectorStoreError("invalid_embedding")


def _document_with_string_ids(document: Document) -> Document:
    metadata = dict(document.metadata)
    for key in ("version_id", "snapshot_id"):
        metadata[key] = str(metadata[key])
    return Document(id=document.id, page_content=document.page_content, metadata=metadata)


class VectorStore:
    def __init__(self, store: PGVectorStore) -> None:
        self._store = store

    async def put(self, documents: Sequence[Document], vectors: list[list[float]]) -> list[str]:
        if not documents or len(documents) != len(vectors) or len(documents) > MAX_BATCH:
            raise VectorStoreError("invalid_vector_batch")
        ids: list[str] = []
        metadata: list[dict[str, Any]] = []
        try:
            for document, vector in zip(documents, vectors, strict=True):
                validate_vector(vector)
                identifier = str(UUID(document.id or ""))
                data = dict(document.metadata)
                if (
                    data.get("chunk_schema") != CHUNK_SCHEMA
                    or not document.page_content.strip()
                    or not 1 <= len(document.page_content) <= 4000
                    or data.get("embedding_spec", EMBEDDING_SPEC) != EMBEDDING_SPEC
                ):
                    raise VectorStoreError("invalid_chunk_metadata")
                for key in ("version_id", "snapshot_id"):
                    data[key] = str(UUID(data[key]))
                data["embedding_spec"] = EMBEDDING_SPEC
                json.dumps(data, allow_nan=False)
                ids.append(identifier)
                metadata.append(data)
        except (ValueError, KeyError, TypeError):
            raise VectorStoreError("invalid_chunk_metadata") from None
        if len(set(ids)) != len(ids):
            raise VectorStoreError("duplicate_chunk_id")
        try:
            return await self._store.aadd_embeddings(
                [doc.page_content for doc in documents], vectors, metadata, ids
            )
        except (SQLAlchemyError, ValueError):
            # The SDK commits per row. A later failure can leave earlier rows staged;
            # publication must be gated by the separate indexing ledger.
            raise VectorStoreError("vector_write_failed") from None

    async def get(self, ids: Sequence[str]) -> list[Document]:
        if len(ids) > MAX_BATCH:
            raise VectorStoreError("invalid_vector_batch")
        if not ids:
            return []
        try:
            normalized = [str(UUID(identifier)) for identifier in ids]
            result = await self._store.aget_by_ids(normalized)
            return [_document_with_string_ids(doc) for doc in result]
        except (SQLAlchemyError, ValueError):
            raise VectorStoreError("vector_read_failed") from None

    async def search(self, vector: list[float], *, k: int = 4) -> list[Document]:
        validate_vector(vector)
        if type(k) is not int or not 1 <= k <= 30:
            raise VectorStoreError("invalid_search_limit")
        try:
            result = await self._store.asimilarity_search_by_vector(
                vector, k=k, filter={"embedding_spec": {"$eq": EMBEDDING_SPEC}}
            )
            return [_document_with_string_ids(doc) for doc in result]
        except (SQLAlchemyError, ValueError):
            raise VectorStoreError("vector_search_failed") from None


@asynccontextmanager
async def open_vector_store(database_url: SecretStr) -> AsyncIterator[VectorStore]:
    """Connect to an existing migrated table; never create/alter it at runtime."""
    try:
        engine = create_async_engine(
            postgresql_url(database_url),
            connect_args={"connect_timeout": 5, "prepare_threshold": None},
            poolclass=NullPool,
            hide_parameters=True,
        )
    except (SQLAlchemyError, ValueError):
        raise VectorStoreError("vector_store_unavailable") from None

    @event.listens_for(engine.sync_engine, "begin")
    def local_settings(connection: Connection) -> None:
        # Transaction-local settings also work through Supabase Transaction Pooler.
        connection.exec_driver_sql("SET LOCAL search_path = pg_catalog, public, extensions")
        connection.exec_driver_sql("SET LOCAL statement_timeout = '10s'")

    pg_engine = PGEngine.from_engine(engine)
    try:
        try:
            store = await PGVectorStore.create(
                engine=pg_engine,
                embedding_service=_PrecomputedOnly(),
                table_name="chunks",
                schema_name="retrieval",
                metadata_columns=["embedding_spec", "version_id", "snapshot_id"],
            )
        except (SQLAlchemyError, ValueError):
            raise VectorStoreError("vector_store_unavailable") from None
        yield VectorStore(store)
    finally:
        try:
            await pg_engine.close()
        except SQLAlchemyError:
            raise VectorStoreError("vector_store_close_failed") from None
