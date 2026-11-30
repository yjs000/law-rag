"""Bounded LangChain NVIDIA embedding adapter for the selected hosted model."""

import asyncio
import json
import math
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

from langchain_core.embeddings import Embeddings
from langchain_nvidia_ai_endpoints import Model, NVIDIAEmbeddings, register_model

from .http_retry import retry_after_time
from .law_normalization import contains_inline_image
from .provider_budget import ProviderBudgetError
from .settings import Settings
from .vector_store import EMBEDDING_DIMENSIONS, EMBEDDING_MODEL, VectorStoreError, validate_vector

BASE_URL = "https://integrate.api.nvidia.com/v1"
MAX_EMBEDDING_BATCH = 8

# The model was validated against this endpoint. Registration prevents an implicit
# synchronous /models lookup when SDK 1.5.0 does not yet know this model ID.
register_model(
    Model(
        id=EMBEDDING_MODEL,
        model_type="embedding",
        client="NVIDIAEmbeddings",
        endpoint=f"{BASE_URL}/embeddings",
    )
)


class Admission(Protocol):
    async def acquire(self, timeout_seconds: float) -> None: ...
    async def defer(self, until: datetime) -> None: ...


class EmbeddingError(Exception):
    def __init__(
        self, code: str, *, attempts: int = 0, retry_not_before: datetime | None = None
    ) -> None:
        self.code = code
        self.attempts = attempts
        self.retry_not_before = retry_not_before
        super().__init__(code)


@dataclass(frozen=True)
class EmbeddingBatch:
    vectors: list[list[float]] = field(repr=False)
    attempts: int


class BoundedNVIDIAEmbeddings(Embeddings):
    def __init__(
        self,
        settings: Settings,
        admission: Admission,
        *,
        request_seconds: float = 15,
        total_seconds: float = 60,
        max_attempts: int = 2,
    ) -> None:
        if (
            settings.ai_mode != "live"
            or not settings.nvidia_api_key
            or not settings.nvidia_api_key.get_secret_value().strip()
            or settings.nvidia_base_url.rstrip("/") != BASE_URL
            or settings.nvidia_embedding_model != EMBEDDING_MODEL
        ):
            raise EmbeddingError("embedding_not_configured")
        if (
            type(request_seconds) not in {int, float}
            or not math.isfinite(request_seconds)
            or not 0 < request_seconds <= 30
            or type(total_seconds) not in {int, float}
            or not math.isfinite(total_seconds)
            or not request_seconds <= total_seconds <= 120
            or type(max_attempts) is not int
            or not 1 <= max_attempts <= 2
        ):
            raise EmbeddingError("invalid_embedding_limits")
        self._admission = admission
        self._request_seconds = request_seconds
        self._total_seconds = total_seconds
        self._max_attempts = max_attempts
        self._lock = asyncio.Lock()
        try:
            self._sdk = NVIDIAEmbeddings(
                model=EMBEDDING_MODEL,
                api_key=settings.nvidia_api_key.get_secret_value(),
                base_url=BASE_URL,
                dimensions=EMBEDDING_DIMENSIONS,
                truncate="NONE",
                max_batch_size=MAX_EMBEDDING_BATCH,
                usage_telemetry_enabled=False,
            )
        except Exception:
            raise EmbeddingError("embedding_not_configured") from None
        # SDK constructor ignores embedding timeout. The outer asyncio deadline is
        # authoritative; these bound connect/read too. No 202 polling fits inside it.
        self._sdk._client.timeout = request_seconds
        self._sdk._async_client.timeout = request_seconds
        self._sdk._async_client.interval = 120

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        raise EmbeddingError("async_embedding_required")

    def embed_query(self, text: str) -> list[float]:
        raise EmbeddingError("async_embedding_required")

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return (await self.run_batch(texts, kind="passage")).vectors

    async def aembed_query(self, text: str) -> list[float]:
        return (await self.run_batch([text], kind="query")).vectors[0]

    async def _infer(
        self, texts: list[str], kind: Literal["passage", "query"]
    ) -> list[list[float]]:
        # Validate response indices before SDK sorting discards them. These hooks
        # are intentionally isolated and covered against the pinned SDK version.
        payload = self._sdk._prepare_payload(texts, kind)
        # Legal source markup is literal text, never an image/tool input.
        payload["modality"] = "text"
        raw = await self._sdk._async_client.aget_req(payload=payload)
        try:
            result = json.loads(raw)
            rows = result["data"]
            if (
                not isinstance(rows, list)
                or len(rows) != len(texts)
                or result.get("model", EMBEDDING_MODEL) != EMBEDDING_MODEL
                or any(type(row["index"]) is not int for row in rows)
                or {row["index"] for row in rows} != set(range(len(texts)))
            ):
                raise ValueError
            vectors = self._sdk._process_response(result)
            for vector in vectors:
                validate_vector(vector)
            return vectors
        except (ValueError, TypeError, KeyError, VectorStoreError, OverflowError):
            raise EmbeddingError("invalid_embedding_response") from None

    def _failure(self, error: Exception, attempts: int) -> EmbeddingError:
        if isinstance(error, TimeoutError):
            return EmbeddingError("embedding_timeout", attempts=attempts)
        response = self._sdk._async_client.last_response
        status = getattr(response, "status", None)
        if status == 429 and response is not None:
            now = datetime.now(UTC)
            until = retry_after_time(response.headers.get("Retry-After"), now)
            return EmbeddingError(
                "embedding_rate_limited",
                attempts=attempts,
                retry_not_before=until or now + timedelta(seconds=60),
            )
        if status in {401, 402, 403}:
            return EmbeddingError("embedding_authentication_failed", attempts=attempts)
        if status in {400, 404, 413, 422}:
            return EmbeddingError("embedding_request_rejected", attempts=attempts)
        return EmbeddingError("embedding_unavailable", attempts=attempts)

    async def run_batch(
        self,
        texts: list[str],
        *,
        kind: Literal["passage", "query"] = "passage",
        attempt_limit: int | None = None,
        total_seconds: float | None = None,
    ) -> EmbeddingBatch:
        if (
            kind not in {"passage", "query"}
            or not 1 <= len(texts) <= MAX_EMBEDDING_BATCH
            or (kind == "query" and len(texts) != 1)
            or any(
                not isinstance(text, str)
                or not text.strip()
                or len(text) > 4000
                or contains_inline_image(text)
                for text in texts
            )
        ):
            raise EmbeddingError("invalid_embedding_input")
        limit = self._max_attempts if attempt_limit is None else attempt_limit
        seconds = self._total_seconds if total_seconds is None else total_seconds
        if (
            type(limit) is not int
            or not 1 <= limit <= 2
            or type(seconds) not in {int, float}
            or not math.isfinite(seconds)
            or not 0 < seconds <= 120
        ):
            raise EmbeddingError("invalid_embedding_limits")
        limit = min(limit, self._max_attempts)
        seconds = min(seconds, self._total_seconds)
        attempts = 0
        cooldown: datetime | None = None
        deadline = time.monotonic() + seconds
        try:
            async with asyncio.timeout(seconds), self._lock:
                while attempts < limit:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise EmbeddingError("embedding_budget_exceeded", attempts=attempts)
                    await self._admission.acquire(min(remaining, 120))
                    if time.monotonic() >= deadline:
                        raise EmbeddingError("embedding_budget_exceeded", attempts=attempts)
                    attempts += 1
                    self._sdk._async_client.last_response = None
                    try:
                        async with asyncio.timeout(
                            min(self._request_seconds, deadline - time.monotonic())
                        ):
                            vectors = await self._infer(texts, kind)
                        return EmbeddingBatch(vectors, attempts)
                    except EmbeddingError:
                        raise EmbeddingError(
                            "invalid_embedding_response", attempts=attempts
                        ) from None
                    except Exception as error:
                        failure = self._failure(error, attempts)
                        if failure.retry_not_before is not None:
                            cooldown = failure.retry_not_before
                            await self._admission.defer(failure.retry_not_before)
                        if (
                            failure.code
                            in {"embedding_authentication_failed", "embedding_request_rejected"}
                            or attempts >= limit
                        ):
                            raise failure from None
                        delay = (
                            max(0, (failure.retry_not_before - datetime.now(UTC)).total_seconds())
                            if failure.retry_not_before
                            else float(attempts)
                        )
                        if delay >= deadline - time.monotonic():
                            raise failure from None
                        await asyncio.sleep(delay)
                    finally:
                        self._sdk._async_client.last_inputs = {}
                        self._sdk._async_client.last_response = None
        except ProviderBudgetError:
            raise EmbeddingError(
                "embedding_admission_failed", attempts=attempts, retry_not_before=cooldown
            ) from None
        except TimeoutError:
            raise EmbeddingError("embedding_budget_exceeded", attempts=attempts) from None
        raise EmbeddingError("embedding_budget_exceeded", attempts=attempts)
