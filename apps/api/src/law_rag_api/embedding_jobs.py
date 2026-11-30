"""Bounded embedding/storage batches with explicit partial results for retry."""

import asyncio
import hashlib
import json
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Literal, Protocol

from langchain_core.documents import Document

from .nvidia_embeddings import MAX_EMBEDDING_BATCH, EmbeddingBatch, EmbeddingError
from .vector_store import EMBEDDING_SPEC, VectorStoreError, validate_vector


class BatchEmbedder(Protocol):
    async def run_batch(
        self,
        texts: list[str],
        *,
        kind: Literal["passage", "query"] = "passage",
        attempt_limit: int | None = None,
        total_seconds: float | None = None,
    ) -> EmbeddingBatch: ...


class ChunkWriter(Protocol):
    async def put(self, documents: Sequence[Document], vectors: list[list[float]]) -> list[str]: ...
    async def get(self, ids: Sequence[str]) -> list[Document]: ...


@dataclass(frozen=True)
class EmbeddingItem:
    chunk_id: str
    fingerprint: str
    status: Literal["stored", "embedded", "failed"]
    attempts: int = 0
    error_code: str | None = None
    retry_not_before: datetime | None = None
    vector: tuple[float, ...] | None = field(default=None, repr=False)


@dataclass(frozen=True)
class EmbeddingReport:
    items: tuple[EmbeddingItem, ...] = field(repr=False)
    model_calls: int
    embedding_spec: str = EMBEDDING_SPEC

    @property
    def stored(self) -> int:
        return sum(item.status == "stored" for item in self.items)


def _fingerprint(document: Document) -> str:
    metadata = dict(document.metadata)
    if metadata.pop("embedding_spec", EMBEDDING_SPEC) != EMBEDDING_SPEC:
        raise EmbeddingError("embedding_checkpoint_mismatch")
    try:
        content = json.dumps(
            [document.page_content, metadata],
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
    except (TypeError, ValueError, UnicodeError):
        raise EmbeddingError("invalid_chunk_metadata") from None
    return hashlib.sha256(content).hexdigest()


async def embed_and_store(
    documents: Sequence[Document],
    embedder: BatchEmbedder,
    store: ChunkWriter,
    *,
    previous: EmbeddingReport | None = None,
    max_calls: int = 40,
    max_seconds: float = 300,
) -> EmbeddingReport:
    """Keep prior successes; retries of a failed DB write reuse already computed vectors.

    Stored chunks are checked even without a previous report. Failed attempt counts
    and vectors not yet stored remain in-memory, not a durable execution ledger.
    Publication requires a separate manifest/verification step.
    """
    if (
        not 1 <= len(documents) <= 20000
        or type(max_calls) is not int
        or not 0 <= max_calls <= 100
        or type(max_seconds) not in {int, float}
        or not math.isfinite(max_seconds)
        or not 0 < max_seconds <= 600
        or (previous is not None and previous.embedding_spec != EMBEDDING_SPEC)
    ):
        raise EmbeddingError("invalid_embedding_job")
    by_id: dict[str, Document] = {}
    state: dict[str, EmbeddingItem] = {}
    old = {item.chunk_id: item for item in previous.items} if previous else {}
    if previous and len(old) != len(previous.items):
        raise EmbeddingError("invalid_embedding_checkpoint")
    for document in documents:
        if not document.id or document.id in by_id or not document.page_content.strip():
            raise EmbeddingError("invalid_embedding_job")
        fingerprint = _fingerprint(document)
        item = old.get(document.id)
        if item:
            until = item.retry_not_before
            if (
                item.fingerprint != fingerprint
                or type(item.attempts) is not int
                or not 0 <= item.attempts <= 3
                or item.status not in {"stored", "embedded", "failed"}
                or (until is not None and (until.tzinfo is None or until.utcoffset() is None))
                or (item.status == "embedded" and item.vector is None)
            ):
                raise EmbeddingError("embedding_checkpoint_mismatch")
            if item.status == "embedded":
                try:
                    validate_vector(item.vector or ())
                except VectorStoreError:
                    raise EmbeddingError("invalid_embedding_checkpoint") from None
        by_id[document.id] = document
        state[document.id] = item or EmbeddingItem(document.id, fingerprint, "failed")
    if old.keys() - by_id.keys():
        raise EmbeddingError("embedding_checkpoint_mismatch")
    deadline = time.monotonic() + max_seconds
    calls = 0

    # Scan all requested IDs before any inference. A colliding ID must not trigger
    # partial writes or silently replace an earlier source/model configuration.
    identifiers = list(by_id)
    found_ids: set[str] = set()
    try:
        for start in range(0, len(identifiers), 100):
            remaining = deadline - time.monotonic()
            async with asyncio.timeout(max(0, remaining)):
                existing = await store.get(identifiers[start : start + 100])
            for found in existing:
                identifier = found.id
                if (
                    identifier not in by_id
                    or identifier in found_ids
                    or found.metadata.get("embedding_spec") != EMBEDDING_SPEC
                    or _fingerprint(found) != state[identifier].fingerprint
                ):
                    raise EmbeddingError("indexed_chunk_conflict")
                found_ids.add(identifier)
                state[identifier] = replace(
                    state[identifier],
                    status="stored",
                    vector=None,
                    error_code=None,
                    retry_not_before=None,
                )
    except TimeoutError:
        raise EmbeddingError("embedding_job_timeout") from None
    for identifier, item in state.items():
        if item.status == "stored" and identifier not in found_ids:
            raise EmbeddingError("indexed_chunk_missing")

    async def write(ids: list[str]) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            for identifier in ids:
                state[identifier] = replace(state[identifier], error_code="embedding_job_timeout")
            return
        try:
            async with asyncio.timeout(remaining):
                saved = await store.put(
                    [by_id[identifier] for identifier in ids],
                    [list(state[identifier].vector or ()) for identifier in ids],
                )
                if len(saved) != len(ids) or set(saved) != set(ids):
                    raise VectorStoreError("vector_write_failed")
            for identifier in ids:
                state[identifier] = replace(
                    state[identifier],
                    status="stored",
                    vector=None,
                    error_code=None,
                )
        except (VectorStoreError, TimeoutError):
            # Per-row commits can leave a prefix. Verify it before deciding what
            # still needs storing; never regenerate successfully embedded text.
            confirmed: dict[str, Document] = {}
            remaining = deadline - time.monotonic()
            if remaining > 0:
                try:
                    async with asyncio.timeout(remaining):
                        confirmed = {doc.id: doc for doc in await store.get(ids) if doc.id}
                except (VectorStoreError, TimeoutError):
                    pass
            for identifier in ids:
                found, expected = confirmed.get(identifier), by_id[identifier]
                matches = (
                    found is not None
                    and found.page_content == expected.page_content
                    and found.metadata == expected.metadata | {"embedding_spec": EMBEDDING_SPEC}
                )
                state[identifier] = replace(
                    state[identifier],
                    status="stored" if matches else "embedded",
                    vector=None if matches else state[identifier].vector,
                    error_code=None if matches else "vector_write_failed",
                )

    embedded = [key for key, item in state.items() if item.status == "embedded"]
    for start in range(0, len(embedded), MAX_EMBEDDING_BATCH):
        await write(embedded[start : start + MAX_EMBEDDING_BATCH])
    pending = [key for key, item in state.items() if item.status == "failed"]

    def retryable(item: EmbeddingItem) -> bool:
        until = item.retry_not_before
        return item.attempts < 3 and (until is None or until <= datetime.now(UTC))

    for start in range(0, len(pending), MAX_EMBEDDING_BATCH):
        ids = [key for key in pending[start : start + MAX_EMBEDDING_BATCH] if retryable(state[key])]
        if not ids:
            continue
        remaining = deadline - time.monotonic()
        if remaining <= 0 or calls >= max_calls:
            code = "embedding_job_timeout" if remaining <= 0 else "embedding_call_budget_exceeded"
            for identifier in ids:
                state[identifier] = replace(state[identifier], error_code=code)
            continue
        limit = min(2, max_calls - calls, *(3 - state[key].attempts for key in ids))
        try:
            batch = await embedder.run_batch(
                [by_id[key].page_content for key in ids],
                attempt_limit=limit,
                total_seconds=min(remaining, 60),
            )
        except EmbeddingError as error:
            calls += error.attempts
            for identifier in ids:
                state[identifier] = replace(
                    state[identifier],
                    attempts=state[identifier].attempts + error.attempts,
                    error_code=error.code,
                    retry_not_before=error.retry_not_before,
                )
            continue
        calls += batch.attempts
        if len(batch.vectors) != len(ids):
            raise EmbeddingError("invalid_embedding_response", attempts=batch.attempts)
        for identifier, vector in zip(ids, batch.vectors, strict=True):
            state[identifier] = replace(
                state[identifier],
                status="embedded",
                vector=tuple(vector),
                attempts=state[identifier].attempts + batch.attempts,
                retry_not_before=None,
                error_code=None,
            )
        await write(ids)
    return EmbeddingReport(tuple(state.values()), calls)
