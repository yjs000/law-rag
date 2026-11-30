"""Read-only, date-scoped PGVectorStore retrieval from published manifests only."""

import asyncio
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from langchain_core.documents import Document
from langchain_postgres import PGEngine, PGVectorStore
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from .contracts import calendar_date
from .database import create_async_database_engine
from .embedding_jobs import BatchEmbedder
from .law_chunks import CHUNK_SCHEMA
from .nvidia_embeddings import EmbeddingError
from .search_policy import SOLAR_SOURCE_IDS, SearchConditions, version_covers_date
from .vector_store import (
    EMBEDDING_SPEC,
    PrecomputedEmbeddingsOnly,
    VectorStoreError,
    document_with_string_ids,
    validate_vector,
)


class RetrievalError(Exception):
    def __init__(
        self, code: str, *, model_calls: int | None = 0, retry_not_before: datetime | None = None
    ) -> None:
        self.code, self.model_calls = code, model_calls
        self.retry_not_before = retry_not_before
        super().__init__(code)


@dataclass(frozen=True)
class RetrievedSource:
    source_id: str
    version_id: UUID
    snapshot_id: UUID
    version_key: str
    title: str
    source_url: str = field(repr=False)
    effective_from: date
    effective_until: date | None
    source_checked_at: datetime
    verified_current_on: date | None
    raw_sha256: str
    source_format: str
    manifest_sha256: str


@dataclass(frozen=True)
class SearchHit:
    document: Document = field(repr=False)
    source: RetrievedSource
    rank: int
    cosine_distance: float


@dataclass(frozen=True)
class RetrievalResult:
    status: Literal["ok", "empty", "not_ready"]
    reason: str | None
    hits: tuple[SearchHit, ...] = field(repr=False)
    model_calls: int
    elapsed_ms: float


def _choose_sources(
    rows: Sequence[Any], observed: Sequence[Any], conditions: SearchConditions
) -> tuple[list[Any], Literal["empty", "not_ready"] | None, str | None]:
    if not rows:
        return [], "not_ready", "corpus_not_ready"
    if any(row.visible_count != row.chunk_count for row in rows):
        return [], "not_ready", "index_incomplete"
    latest: dict[str, Any] = {}
    for row in sorted(observed, key=lambda item: item.checked_at, reverse=True):
        old = latest.get(row.source_id)
        if old is None or row.checked_at > old.checked_at:
            latest[row.source_id] = row
        elif row.checked_at == old.checked_at and (row.version_id, row.snapshot_id) != (
            old.version_id,
            old.snapshot_id,
        ):
            return [], "not_ready", "ambiguous_source_verification"
    available = {(row.version_id, row.snapshot_id) for row in rows}
    if any((row.version_id, row.snapshot_id) not in available for row in latest.values()):
        return [], "not_ready", "latest_source_unprepared"
    chosen: dict[str, Any] = {}
    for row in rows:
        checked = latest.get(row.source_id)
        if checked and (row.version_id, row.snapshot_id) != (
            checked.version_id,
            checked.snapshot_id,
        ):
            continue
        if conditions.mode == "current" and checked is None:
            return [], "not_ready", "date_unverified"
        if not version_covers_date(
            conditions,
            source_id=row.source_id,
            effective_from=row.effective_from,
            effective_until=row.effective_until,
            verified_current_on=conditions.as_of if checked is not None else None,
        ):
            continue
        if row.source_id in chosen:
            return [], "not_ready", "ambiguous_source_versions"
        chosen[row.source_id] = row
    if not chosen:
        return [], "empty", "unsupported_date"
    return list(chosen.values()), None, None


async def _read_state(
    engine: AsyncEngine, conditions: SearchConditions
) -> tuple[Sequence[Any], Sequence[Any]]:
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                text("""
            SELECT p.*,v.source_id,v.version_key,v.title,v.source_url,
                v.effective_from,v.effective_until,s.raw_sha256,s.source_format,
                (SELECT count(*) FROM retrieval.published_chunks c
                    WHERE c.version_id=p.version_id AND c.snapshot_id=p.snapshot_id)
                    AS visible_count
            FROM retrieval.published_snapshots p
            JOIN legal.law_versions v USING(version_id)
            JOIN legal.law_snapshots s ON s.snapshot_id=p.snapshot_id
            WHERE v.search_state='ready' AND v.source_id=ANY(CAST(:sources AS text[]))
                AND p.embedding_spec=:spec AND p.chunk_schema=:schema
        """),
                {
                    "sources": list(conditions.source_ids),
                    "spec": EMBEDDING_SPEC,
                    "schema": CHUNK_SCHEMA,
                },
            )
        ).all()
        observed = (
            await connection.execute(
                text("""
            SELECT v.source_id,s.version_id,s.snapshot_id,max(i.finished_at) AS checked_at
            FROM legal.law_snapshots s JOIN legal.law_versions v USING(version_id)
            JOIN legal.ingestion_items i ON i.snapshot_id=s.snapshot_id
            JOIN legal.ingestion_runs r ON r.run_id=i.run_id
            WHERE i.status='succeeded' AND NOT r.history
                AND v.source_id=ANY(CAST(:sources AS text[]))
                AND (i.finished_at AT TIME ZONE 'Asia/Seoul')::date=:day
                AND i.source_id=v.source_id AND i.master_id=v.master_id
                AND i.effective_on=v.effective_from AND i.promulgated_on=v.promulgated_on
            GROUP BY v.source_id,s.version_id,s.snapshot_id
        """),
                {"sources": list(conditions.source_ids), "day": conditions.as_of},
            )
        ).all()
    return rows, observed


async def retrieve_published(
    conditions: SearchConditions,
    *,
    database_url: SecretStr,
    embedder: BatchEmbedder,
    k: int = 6,
    timeout_seconds: float = 20,
) -> RetrievalResult:
    if (
        type(k) is not int
        or not 1 <= k <= 30
        or type(timeout_seconds) not in {int, float}
        or not math.isfinite(timeout_seconds)
        or not 0 < timeout_seconds <= 120
        or not conditions.source_ids
        or not set(conditions.source_ids) <= set(SOLAR_SOURCE_IDS)
        or not conditions.query.strip()
        or len(conditions.query) > 4000
    ):
        raise RetrievalError("invalid_retrieval_conditions")
    started = time.monotonic()
    calls = 0
    model_active = False

    def result(
        status: Literal["ok", "empty", "not_ready"],
        reason: str | None,
        hits: tuple[SearchHit, ...] = (),
    ) -> RetrievalResult:
        return RetrievalResult(status, reason, hits, calls, (time.monotonic() - started) * 1000)

    try:
        engine = create_async_database_engine(database_url)
    except (SQLAlchemyError, ValueError):
        raise RetrievalError("retrieval_unavailable") from None
    pg_engine = PGEngine.from_engine(engine)
    try:
        async with asyncio.timeout(timeout_seconds):
            rows, observed = await _read_state(engine, conditions)
            # The DB connection/transaction is closed before any model request.
            candidates, status, reason = _choose_sources(rows, observed, conditions)
            if status is not None:
                return result(status, reason)
            remaining = timeout_seconds - (time.monotonic() - started)
            if remaining <= 0:
                raise RetrievalError("retrieval_timeout")
            model_active = True
            try:
                batch = await embedder.run_batch(
                    [conditions.query],
                    kind="query",
                    attempt_limit=1,
                    total_seconds=min(60, remaining),
                )
            except EmbeddingError as error:
                calls, model_active = error.attempts, False
                code = {
                    "embedding_timeout": "query_provider_timeout",
                    "embedding_budget_exceeded": "query_provider_timeout",
                    "embedding_rate_limited": "query_provider_rate_limited",
                    "invalid_embedding_input": "query_input_rejected",
                    "embedding_request_rejected": "query_input_rejected",
                    "invalid_embedding_response": "invalid_query_embedding",
                }.get(error.code, "query_provider_unavailable")
                raise RetrievalError(
                    code, model_calls=calls, retry_not_before=error.retry_not_before
                ) from None
            calls, model_active = batch.attempts, False
            if len(batch.vectors) != 1 or type(calls) is not int or not 0 <= calls <= 1:
                raise RetrievalError("invalid_query_embedding", model_calls=calls)
            try:
                validate_vector(batch.vectors[0])
            except VectorStoreError:
                raise RetrievalError("invalid_query_embedding", model_calls=calls) from None
            store = await PGVectorStore.create(
                engine=pg_engine,
                embedding_service=PrecomputedEmbeddingsOnly(),
                table_name="published_chunks",
                schema_name="retrieval",
                metadata_columns=["embedding_spec", "version_id", "snapshot_id"],
            )
            pairs = [
                {
                    "$and": [
                        {"version_id": {"$eq": str(row.version_id)}},
                        {"snapshot_id": {"$eq": str(row.snapshot_id)}},
                    ]
                }
                for row in candidates
            ]
            documents = await store.asimilarity_search_with_score_by_vector(
                batch.vectors[0],
                k=k,
                filter={
                    "$and": [
                        {"$or": pairs},
                        {"embedding_spec": {"$eq": EMBEDDING_SPEC}},
                        {"chunk_schema": {"$eq": CHUNK_SCHEMA}},
                        {"unit_kind": {"$eq": "main"}},
                        {"unit_effective_from": {"$lte": conditions.as_of.isoformat()}},
                    ]
                },
            )
            fresh_rows, fresh_observed = await _read_state(engine, conditions)
            fresh, fresh_status, _ = _choose_sources(fresh_rows, fresh_observed, conditions)

            def signature(row: Any) -> tuple[Any, ...]:
                return (
                    row.source_id,
                    row.version_id,
                    row.snapshot_id,
                    row.manifest_sha256,
                    row.effective_from,
                    row.effective_until,
                    row.title,
                    row.source_url,
                    bytes(row.raw_sha256),
                    row.source_format,
                )

            if fresh_status is not None or {signature(row) for row in fresh} != {
                signature(row) for row in candidates
            }:
                return result("not_ready", "publication_changed")
            by_reference = {(str(row.version_id), str(row.snapshot_id)): row for row in candidates}
            members = {
                str(row.snapshot_id): {str(identifier) for identifier in row.chunk_ids}
                for row in candidates
            }
            verified_at = {
                (str(row.version_id), str(row.snapshot_id)): row.checked_at for row in observed
            }
            hits: list[SearchHit] = []
            for rank, (original, distance) in enumerate(documents, 1):
                doc = document_with_string_ids(original)
                metadata = doc.metadata
                row = by_reference.get((metadata["version_id"], metadata["snapshot_id"]))
                if (
                    row is None
                    or not math.isfinite(distance)
                    or doc.id not in members[metadata["snapshot_id"]]
                    or metadata.get("source_id") != row.source_id
                    or metadata.get("source_version") != row.version_key
                    or metadata.get("source_sha256") != bytes(row.raw_sha256).hex()
                    or metadata.get("source_format") != row.source_format
                    or metadata.get("embedding_spec") != EMBEDDING_SPEC
                    or metadata.get("chunk_schema") != CHUNK_SCHEMA
                    or metadata.get("unit_kind") != "main"
                    or calendar_date(metadata.get("unit_effective_from")) > conditions.as_of
                ):
                    raise RetrievalError("invalid_retrieval_result", model_calls=calls)
                proof = verified_at.get((str(row.version_id), str(row.snapshot_id)))
                source = RetrievedSource(
                    source_id=row.source_id,
                    version_id=row.version_id,
                    snapshot_id=row.snapshot_id,
                    version_key=row.version_key,
                    title=row.title,
                    source_url=row.source_url,
                    effective_from=row.effective_from,
                    effective_until=row.effective_until,
                    source_checked_at=max(row.source_checked_at, proof or row.source_checked_at),
                    verified_current_on=conditions.as_of if proof is not None else None,
                    raw_sha256=bytes(row.raw_sha256).hex(),
                    source_format=row.source_format,
                    manifest_sha256=row.manifest_sha256,
                )
                hits.append(SearchHit(doc, source, rank, float(distance)))
            if len(hits) > k:
                raise RetrievalError("invalid_retrieval_result", model_calls=calls)
            return result(
                "ok" if hits else "empty", None if hits else "no_matching_chunks", tuple(hits)
            )
    except TimeoutError:
        raise RetrievalError(
            "retrieval_timeout", model_calls=None if model_active else calls
        ) from None
    except (SQLAlchemyError, ValueError, KeyError, TypeError, VectorStoreError):
        raise RetrievalError("retrieval_unavailable", model_calls=calls) from None
    finally:
        try:
            await pg_engine.close()
        except SQLAlchemyError:
            raise RetrievalError("retrieval_close_failed", model_calls=calls) from None
