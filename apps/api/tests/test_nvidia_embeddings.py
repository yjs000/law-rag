import asyncio
import json
from datetime import UTC, datetime

import pytest

from law_rag_api.nvidia_embeddings import BoundedNVIDIAEmbeddings, EmbeddingError
from law_rag_api.provider_budget import ProviderBudgetError
from law_rag_api.settings import Settings
from law_rag_api.vector_store import EMBEDDING_DIMENSIONS, EMBEDDING_MODEL


class Admission:
    def __init__(self):
        self.calls = 0
        self.deferred = []

    async def acquire(self, timeout_seconds):
        self.calls += 1

    async def defer(self, until):
        self.deferred.append(until)


class Response:
    def __init__(self, data, status=200, headers=None):
        self.status = status
        self.headers = headers or {}
        self.reason = "synthetic"
        self.data = data

    async def read(self):
        return json.dumps(self.data).encode()

    async def text(self):
        return json.dumps(self.data)


class Session:
    def __init__(self, action, calls):
        self.action, self.calls = action, calls
        self.closed = False

    async def post(self, **kwargs):
        self.calls.append(kwargs["json"])
        if self.action == "hang":
            await asyncio.Event().wait()
        if isinstance(self.action, Exception):
            raise self.action
        return self.action

    async def close(self):
        self.closed = True


def settings(**overrides):
    return Settings(_env_file=None, ai_mode="live", nvidia_api_key="synthetic-secret", **overrides)


def response(count=1):
    return Response(
        {
            "model": EMBEDDING_MODEL,
            "data": [
                {"index": i, "embedding": [float(j == i) for j in range(EMBEDDING_DIMENSIONS)]}
                for i in reversed(range(count))
            ],
        }
    )


def client(actions, *, admission=None, **limits):
    gate = admission or Admission()
    model = BoundedNVIDIAEmbeddings(settings(), gate, **limits)
    calls, sessions = [], []
    iterator = iter(actions)

    def session():
        value = Session(next(iterator), calls)
        sessions.append(value)
        return value

    model._sdk._async_client.get_async_session_fn = session
    return model, gate, calls, sessions


def test_actual_sdk_payload_modes_dimensions_no_truncation_and_session_cleanup():
    model, gate, calls, sessions = client([response(2), response()])

    async def scenario():
        batch = await model.run_batch(["  첫 문장 ", "둘째 문장"])
        assert batch.attempts == 1 and len(batch.vectors) == 2
        assert batch.vectors[0][0] == batch.vectors[1][1] == 1
        assert len(await model.aembed_query("태양광 질문")) == 4096

    asyncio.run(scenario())
    assert [call["input_type"] for call in calls] == ["passage", "query"]
    assert calls[0]["input"] == ["  첫 문장 ", "둘째 문장"]
    assert all(call["dimensions"] == 4096 and call["truncate"] == "NONE" for call in calls)
    assert all(call["model"] == EMBEDDING_MODEL for call in calls)
    assert all(call["modality"] == "text" for call in calls)
    assert gate.calls == 2
    assert all(session.closed for session in sessions)
    assert model._sdk._async_client.last_inputs == {}
    assert model._sdk._async_client.last_response is None


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "embedding_authentication_failed"),
        (402, "embedding_authentication_failed"),
        (403, "embedding_authentication_failed"),
        (400, "embedding_request_rejected"),
        (413, "embedding_request_rejected"),
    ],
)
def test_permanent_errors_are_sanitized_and_never_retried(status, code):
    model, gate, calls, sessions = client([Response({"detail": "synthetic-secret"}, status)])

    async def scenario():
        with pytest.raises(EmbeddingError, match=code) as error:
            await model.aembed_query("원문")
        assert str(error.value) == code
        assert error.value.attempts == 1
        assert error.value.__cause__ is None

    asyncio.run(scenario())
    assert len(calls) == gate.calls == 1
    assert sessions[0].closed


def test_429_cooldown_is_shared_and_not_slept_past_total_budget():
    model, gate, calls, sessions = client(
        [Response({"detail": "secret"}, 429, {"Retry-After": "60"})]
    )

    async def scenario():
        with pytest.raises(EmbeddingError, match="embedding_rate_limited") as error:
            await model.aembed_query("원문")
        assert error.value.retry_not_before > datetime.now(UTC)
        assert error.value.attempts == 1

    asyncio.run(scenario())
    assert len(gate.deferred) == len(calls) == 1
    assert sessions[0].closed


def test_transient_retry_has_a_hard_attempt_limit(monkeypatch):
    async def no_wait(_):
        pass

    monkeypatch.setattr("law_rag_api.nvidia_embeddings.asyncio.sleep", no_wait)
    model, gate, calls, sessions = client(
        [Response({"detail": "first"}, 503), Response({"detail": "second"}, 503)]
    )

    async def scenario():
        with pytest.raises(EmbeddingError, match="embedding_unavailable") as error:
            await model.aembed_documents(["원문"])
        assert error.value.attempts == 2

    asyncio.run(scenario())
    assert len(calls) == gate.calls == 2
    assert all(session.closed for session in sessions)


@pytest.mark.parametrize("action", ["hang", Response({}, 202, {"NVCF-REQID": "synthetic"})])
def test_timeout_closes_session_and_202_does_not_start_hidden_polling(action):
    model, gate, calls, sessions = client(
        [action], request_seconds=0.02, total_seconds=0.05, max_attempts=1
    )

    async def scenario():
        with pytest.raises(EmbeddingError, match="embedding_timeout"):
            await model.aembed_query("원문")

    asyncio.run(scenario())
    assert len(calls) == 1
    assert sessions[0].closed


def test_total_deadline_includes_admission_wait():
    class Slow(Admission):
        async def acquire(self, timeout_seconds):
            await asyncio.Event().wait()

    model, _, calls, sessions = client(
        [], admission=Slow(), request_seconds=0.01, total_seconds=0.02
    )

    async def scenario():
        with pytest.raises(EmbeddingError, match="embedding_budget_exceeded") as error:
            await model.aembed_query("원문")
        assert error.value.attempts == 0

    asyncio.run(scenario())
    assert calls == sessions == []


@pytest.mark.parametrize("malform", ["indices", "dimension", "count", "nonfinite", "model"])
def test_response_schema_never_silently_associates_wrong_vectors(malform):
    answer = response(2)
    if malform == "indices":
        answer.data["data"][0]["index"] = answer.data["data"][1]["index"]
    elif malform == "dimension":
        answer.data["data"][0]["embedding"] = [1.0]
    elif malform == "count":
        answer.data["data"].pop()
    elif malform == "nonfinite":
        answer.data["data"][0]["embedding"][0] = float("nan")
    else:
        answer.data["model"] = "different-model"
    model, _, calls, sessions = client([answer])

    async def scenario():
        with pytest.raises(EmbeddingError, match="invalid_embedding_response"):
            await model.aembed_documents(["첫 문장", "둘째 문장"])

    asyncio.run(scenario())
    assert len(calls) == 1 and sessions[0].closed


def test_cancellation_propagates_and_releases_sdk_session():
    model, _, calls, sessions = client(["hang"])

    async def scenario():
        task = asyncio.create_task(model.aembed_query("원문"))
        while not calls:
            await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert sessions[0].closed
    assert model._sdk._async_client.last_inputs == {}


def test_constructor_does_not_call_model_discovery_or_send_credentials(monkeypatch):
    import requests

    monkeypatch.setattr(
        requests.Session, "request", lambda *a, **kw: pytest.fail("implicit request")
    )
    model = BoundedNVIDIAEmbeddings(settings(), Admission())
    assert model._sdk._client.timeout == 15
    assert model._sdk._async_client.timeout == 15
    assert model._sdk.usage_telemetry_enabled is False


@pytest.mark.parametrize(
    "texts",
    [
        [],
        [""],
        ["  "],
        ["가" * 4001],
        ["원문"] * 9,
        ['<img src="https://example.invalid/image.png">'],
        ["data:image/png;base64,example"],
    ],
)
def test_bad_input_is_not_cut_or_sent(texts):
    model, _, calls, _ = client([])
    with pytest.raises(EmbeddingError, match="invalid_embedding_input"):
        asyncio.run(model.aembed_documents(texts))
    assert calls == []


def test_disabled_mode_and_other_endpoints_are_rejected_before_sdk_creation():
    for config in [
        Settings(_env_file=None, ai_mode="disabled"),
        settings(nvidia_base_url="https://example.invalid/v1"),
        settings(nvidia_embedding_model="different-model"),
    ]:
        with pytest.raises(EmbeddingError, match="embedding_not_configured"):
            BoundedNVIDIAEmbeddings(config, Admission())


def test_unavailable_shared_budget_does_not_fall_back_to_unlimited_calls():
    class Unavailable(Admission):
        async def acquire(self, timeout_seconds):
            raise ProviderBudgetError("private failure")

    model, _, calls, _ = client([], admission=Unavailable())
    with pytest.raises(EmbeddingError, match="embedding_admission_failed"):
        asyncio.run(model.aembed_query("원문"))
    assert calls == []
