"""Read-only, date-scoped PGVectorStore retrieval from published manifests only."""

import asyncio
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from langchain_core.documents import Document
from langchain_postgres import PGEngine, PGVectorStore
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from .contracts import SourceKind, calendar_date
from .database import create_async_database_engine, schema_is_missing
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
    effective_from: date | None
    effective_until: date | None
    source_checked_at: datetime
    verified_current_on: date | None
    raw_sha256: str
    source_format: str
    manifest_sha256: str
    source_kind: SourceKind = "national_law"
    published_on: date | None = None
    observed_state: Literal["closed", "open", "unknown"] | None = None


@dataclass(frozen=True)
class PublishedSource:
    source: RetrievedSource
    chunk_ids: frozenset[str]
    max_chars: int
    overlap: int

    @property
    def identity(self) -> tuple[object, ...]:
        source = self.source
        return (
            source.source_kind,
            source.published_on,
            source.observed_state,
            source.verified_current_on,
            source.source_id,
            source.version_id,
            source.snapshot_id,
            source.version_key,
            source.manifest_sha256,
            source.effective_from,
            source.effective_until,
            source.title,
            source.source_url,
            source.raw_sha256,
            source.source_format,
            self.chunk_ids,
            self.max_chars,
            self.overlap,
        )


@dataclass(frozen=True)
class SourceSelection:
    status: Literal["ready", "empty", "not_ready"]
    reason: str | None
    sources: tuple[PublishedSource, ...]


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
    if conditions.mode == "collected":
        available = {(row.version_id, row.snapshot_id) for row in rows}
        observed = [row for row in observed if (row.version_id, row.snapshot_id) in available]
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
            verified_current_on=(
                checked.checked_at.astimezone(ZoneInfo("Asia/Seoul")).date()
                if checked is not None
                else None
            ),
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
                AND ((:collected AND (i.finished_at AT TIME ZONE 'Asia/Seoul')::date<=:day)
                    OR (NOT :collected AND (i.finished_at AT TIME ZONE 'Asia/Seoul')::date=:day))
                AND i.source_id=v.source_id AND i.master_id=v.master_id
                AND i.effective_on=v.effective_from AND i.promulgated_on=v.promulgated_on
            GROUP BY v.source_id,s.version_id,s.snapshot_id
        """),
                {
                    "sources": list(conditions.source_ids),
                    "day": conditions.as_of,
                    "collected": conditions.mode == "collected",
                },
            )
        ).all()
    return rows, observed


async def _resolve_law_sources(
    engine: AsyncEngine, conditions: SearchConditions
) -> SourceSelection:
    """Shared manifest/date boundary for retrieval and raw-source citation checks."""
    if not conditions.source_ids or not set(conditions.source_ids) <= set(SOLAR_SOURCE_IDS):
        raise RetrievalError("invalid_retrieval_conditions")
    rows, observed = await _read_state(engine, conditions)
    chosen, status, reason = _choose_sources(rows, observed, conditions)
    if status is not None:
        return SourceSelection(status, reason, ())
    proofs = {(row.version_id, row.snapshot_id): row.checked_at for row in observed}
    sources: list[PublishedSource] = []
    for row in chosen:
        proof = proofs.get((row.version_id, row.snapshot_id))
        source = RetrievedSource(
            row.source_id,
            row.version_id,
            row.snapshot_id,
            row.version_key,
            row.title,
            row.source_url,
            row.effective_from,
            row.effective_until,
            max(row.source_checked_at, proof or row.source_checked_at),
            proof.astimezone(ZoneInfo("Asia/Seoul")).date() if proof is not None else None,
            bytes(row.raw_sha256).hex(),
            row.source_format,
            row.manifest_sha256,
        )
        sources.append(
            PublishedSource(source, frozenset(map(str, row.chunk_ids)), row.max_chars, row.overlap)
        )
    return SourceSelection("ready", None, tuple(sources))


async def resolve_published_sources(
    engine: AsyncEngine, conditions: SearchConditions
) -> SourceSelection:
    from .reference_retrieval import REFERENCE_SOURCE_KEYS, resolve_reference_sources

    if (
        not conditions.source_ids
        and not conditions.reference_source_keys
        or not set(conditions.source_ids) <= set(SOLAR_SOURCE_IDS)
        or not set(conditions.reference_source_keys) <= set(REFERENCE_SOURCE_KEYS)
        or len(set(conditions.reference_source_keys)) != len(conditions.reference_source_keys)
    ):
        raise RetrievalError("invalid_retrieval_conditions")
    sources: list[PublishedSource] = []
    if conditions.source_ids:
        law = await _resolve_law_sources(engine, conditions)
        if law.status != "ready":
            return law
        sources.extend(law.sources)
    if conditions.reference_source_keys:
        references = await resolve_reference_sources(engine, conditions)
        if references.status != "ready":
            return references
        sources.extend(references.sources)
    return SourceSelection("ready", None, tuple(sources))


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
        or not (conditions.source_ids or conditions.reference_source_keys)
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
            selection = await resolve_published_sources(engine, conditions)
            # The DB connection/transaction is closed before any model request.
            candidates = selection.sources
            if selection.status != "ready":
                return result(selection.status, selection.reason)
            # Exact source lookup may read an already published citation on its own.
            # A search over a requested corpus must not silently search only a subset.
            if {item.source.source_id for item in candidates} != set(
                conditions.source_ids + conditions.reference_source_keys
            ):
                return result("not_ready", "source_scope_incomplete")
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
                    "embedding_authentication_failed": "query_provider_access_denied",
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
            from .reference_chunks import REFERENCE_CHUNK_SCHEMA
            from .reference_retrieval import reference_date_filter

            documents = []
            for kind in ("law", "reference"):
                group = [
                    r
                    for r in candidates
                    if (r.source.source_kind == "national_law") == (kind == "law")
                ]
                if not group:
                    continue
                store = await PGVectorStore.create(
                    engine=pg_engine,
                    embedding_service=PrecomputedEmbeddingsOnly(),
                    table_name="published_chunks"
                    if kind == "law"
                    else "published_reference_chunks",
                    schema_name="retrieval",
                    metadata_columns=["embedding_spec", "version_id", "snapshot_id"],
                )
                pairs = [
                    {
                        "$and": [
                            {"version_id": {"$eq": str(r.source.version_id)}},
                            {"snapshot_id": {"$eq": str(r.source.snapshot_id)}},
                        ]
                    }
                    for r in group
                ]
                filters = [{"$or": pairs}, {"embedding_spec": {"$eq": EMBEDDING_SPEC}}]
                if kind == "law":
                    filters.extend(
                        [
                            {"chunk_schema": {"$eq": CHUNK_SCHEMA}},
                            {"unit_kind": {"$eq": "main"}},
                            {"unit_effective_from": {"$lte": conditions.as_of.isoformat()}},
                        ]
                    )
                else:
                    filters.extend(
                        [
                            {"chunk_schema": {"$eq": REFERENCE_CHUNK_SCHEMA}},
                            reference_date_filter(conditions.as_of),
                        ]
                    )
                documents.extend(
                    await store.asimilarity_search_with_score_by_vector(
                        batch.vectors[0],
                        k=k,
                        filter={"$and": filters},
                    )
                )
            # Each corpus uses the same embedding model and cosine metric. Its
            # own top-k is sufficient to compute the exact combined top-k.
            documents.sort(key=lambda pair: (pair[1], pair[0].id or ""))
            documents = documents[:k]
            fresh = await resolve_published_sources(engine, conditions)
            if fresh.status != "ready" or {row.identity for row in fresh.sources} != {
                row.identity for row in candidates
            }:
                return result("not_ready", "publication_changed")
            by_reference = {
                (str(row.source.version_id), str(row.source.snapshot_id)): row for row in candidates
            }
            hits: list[SearchHit] = []
            for rank, (original, distance) in enumerate(documents, 1):
                doc = document_with_string_ids(original)
                metadata = doc.metadata
                selected = by_reference.get((metadata["version_id"], metadata["snapshot_id"]))
                row = selected.source if selected is not None else None
                if (
                    row is None
                    or not math.isfinite(distance)
                    or selected is None
                    or doc.id not in selected.chunk_ids
                    or (
                        row.source_kind == "national_law"
                        and (
                            metadata.get("source_id") != row.source_id
                            or metadata.get("source_version") != row.version_key
                            or metadata.get("source_sha256") != row.raw_sha256
                            or metadata.get("source_format") != row.source_format
                            or metadata.get("embedding_spec") != EMBEDDING_SPEC
                            or metadata.get("chunk_schema") != CHUNK_SCHEMA
                            or metadata.get("unit_kind") != "main"
                            or calendar_date(metadata.get("unit_effective_from")) > conditions.as_of
                        )
                    )
                    or (
                        row.source_kind != "national_law"
                        and (
                            metadata.get("source_key") != row.source_id
                            or metadata.get("version_key") != row.version_key
                            or metadata.get("raw_sha256") != row.raw_sha256
                            or metadata.get("source_kind") != row.source_kind
                            or metadata.get("source_format") != row.source_format
                            or metadata.get("chunk_schema") != REFERENCE_CHUNK_SCHEMA
                            or metadata.get("embedding_spec") != EMBEDDING_SPEC
                        )
                    )
                ):
                    raise RetrievalError("invalid_retrieval_result", model_calls=calls)
                hits.append(SearchHit(doc, row, rank, float(distance)))
            if len(hits) > k:
                raise RetrievalError("invalid_retrieval_result", model_calls=calls)
            return result(
                "ok" if hits else "empty", None if hits else "no_matching_chunks", tuple(hits)
            )
    except TimeoutError:
        raise RetrievalError(
            "retrieval_timeout", model_calls=None if model_active else calls
        ) from None
    except SQLAlchemyError as error:
        if schema_is_missing(error):
            return result("not_ready", "corpus_not_ready")
        raise RetrievalError("retrieval_unavailable", model_calls=calls) from None
    except (ValueError, KeyError, TypeError, VectorStoreError):
        raise RetrievalError("retrieval_unavailable", model_calls=calls) from None
    finally:
        try:
            await pg_engine.close()
        except SQLAlchemyError:
            raise RetrievalError("retrieval_close_failed", model_calls=calls) from None
