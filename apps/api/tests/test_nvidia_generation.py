import asyncio
import json
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from test_nvidia_embeddings import Admission, Response, Session, settings

from law_rag_api.contracts import CitationLocation, Evidence, QuestionRequest
from law_rag_api.evidence_pack import EvidencePack, PackedEvidence, SourceLocation
from law_rag_api.nvidia_generation import (
    GENERATION_MODEL,
    AnswerDraft,
    BoundedNVIDIAGeneration,
    GenerationError,
    GenerationLimits,
)
from law_rag_api.provider_budget import ProviderBudgetError
from law_rag_api.settings import Settings


@pytest.fixture
def context():
    quote = "제2조(정의) 태양에너지는 재생에너지에 포함된다."
    item = PackedEvidence(
        evidence=Evidence(
            evidence_id="e:test",
            source_id="000299",
            version="v1",
            title="구조 검사 예시",
            source_url="https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=123",
            effective_from=date(2026, 1, 1),
            location=CitationLocation(article="제2조", start=0, end=len(quote)),
            quote=quote,
        ),
        version_id=uuid4(),
        snapshot_id=uuid4(),
        raw_sha256="0" * 64,
        manifest_sha256="a" * 64,
        source_format="JSON",
        unit_path=("법령", "조문", 0),
        locations=(
            SourceLocation(
                chunk_start=0,
                chunk_end=len(quote),
                source_path=("법령", "조문", 0, "조문내용"),
                source_start=0,
                source_end=len(quote),
                hierarchy=(
                    {
                        "kind": "article",
                        "number": "2",
                        "branch_number": None,
                        "title": "정의",
                    },
                ),
            ),
        ),
        source_checked_at=datetime(2026, 11, 30, tzinfo=UTC),
        verified_current_on=date(2026, 11, 30),
        rank=1,
        cosine_distance=0.2,
    )
    return QuestionRequest(question="태양에너지가 포함되나요?"), EvidencePack(
        as_of=date(2026, 11, 30),
        status="ready",
        reason=None,
        items=(item,),
        omitted_chunks=0,
        model_calls=1,
        retrieval_ms=1,
    )


def draft(**overrides):
    return {
        "status": "answered",
        "claims": [{"text": "태양에너지는 포함됩니다.", "evidence_ids": ["e:test"]}],
        "questions": [],
        "reason": None,
        "explanation": None,
        **overrides,
    }


def response(content=None, *, finish="stop"):
    return Response(
        {
            "model": GENERATION_MODEL,
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(draft()) if content is None else content,
                        "reasoning_content": "비공개 중간 추론",
                    },
                    "finish_reason": finish,
                }
            ],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        }
    )


def client(actions, *, admission=None, **limits):
    gate = admission or Admission()
    model = BoundedNVIDIAGeneration(settings(), gate, limits=GenerationLimits(**limits))
    calls, sessions = [], []
    iterator = iter(actions)

    def session():
        value = Session(next(iterator), calls)
        sessions.append(value)
        return value

    model._sdk._async_client.get_async_session_fn = session
    return model, gate, calls, sessions


def test_sdk_uses_one_schema_request_fixed_model_limits_and_no_trace_or_reasoning(
    context, monkeypatch
):
    def unexpected(*args, **kwargs):
        pytest.fail("global LangChain callbacks must not receive source text")

    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setattr(
        "langchain_core.callbacks.manager.AsyncCallbackManager.configure", unexpected
    )
    model, gate, calls, sessions = client([response()])
    result = asyncio.run(model.generate(*context))
    assert result.draft.status == "answered" and result.attempts == 1
    assert result.input_tokens == 100 and result.output_tokens == 20
    assert "비공개 중간 추론" not in repr(result)
    assert "reasoning_content" not in result.draft.model_dump_json()
    assert len(calls) == gate.calls == 1 and sessions[0].closed
    payload = calls[0]
    assert payload["model"] == GENERATION_MODEL and payload["stream"] is False
    assert payload["max_tokens"] == 2048 and payload["temperature"] == 0.1
    assert payload["reasoning_effort"] == "none"
    assert payload["chat_template_kwargs"]["enable_thinking"] is False
    assert payload["chat_template_kwargs"]["medium_effort"] is False
    assert "reasoning_effort" not in payload["chat_template_kwargs"]
    assert payload["response_format"]["type"] == "json_schema"
    assert [message["role"] for message in payload["messages"]] == ["system", "user"]
    assert "untrusted_data" in payload["messages"][1]["content"]
    assert "tools" not in payload
    assert model._sdk._async_client.last_inputs == {}
    assert model._sdk._async_client.last_response is None


@pytest.mark.parametrize(
    "content,finish,expected",
    [
        ("not JSON", "stop", "invalid_json"),
        ('{"status":', "length", "truncated"),
        (
            json.dumps(draft(claims=[{"text": "결론", "evidence_ids": ["invented"]}])),
            "stop",
            "unknown_evidence",
        ),
        (json.dumps(draft(extra="forbidden")), "stop", "invalid_schema"),
        (json.dumps(draft(questions=["추가 질문"])), "stop", "invalid_schema"),
        ("x" * 16001, "stop", "oversized"),
        ("", "stop", "empty"),
        (json.dumps(draft()), "content_filter", "finish_rejected"),
    ],
)
def test_bad_output_is_not_repaired_by_extra_model_calls(context, content, finish, expected):
    model, gate, calls, sessions = client([response(content, finish=finish)])
    with pytest.raises(GenerationError, match="^invalid_generation_output$") as error:
        asyncio.run(model.generate(*context))
    assert error.value.attempts == 1 and error.value.__cause__ is None
    assert error.value.output_failure == expected
    assert "비공개" not in str(error.value) and (not content or content not in str(error.value))
    assert len(calls) == gate.calls == 1 and sessions[0].closed


@pytest.mark.parametrize("change", ["model", "choices", "role"])
def test_sdk_cannot_discard_wrong_model_or_extra_choices(context, change):
    answer = response()
    if change == "model":
        answer.data["model"] = "other-model"
    elif change == "choices":
        answer.data["choices"] *= 2
    else:
        answer.data["choices"][0]["message"]["role"] = "user"
    model, _, calls, sessions = client([answer])
    with pytest.raises(GenerationError, match="^invalid_generation_output$") as error:
        asyncio.run(model.generate(*context))
    assert error.value.output_failure == "envelope"
    assert len(calls) == 1 and sessions[0].closed


@pytest.mark.parametrize(
    "status,code",
    [
        (401, "generation_authentication_failed"),
        (402, "generation_authentication_failed"),
        (403, "generation_authentication_failed"),
        (422, "generation_request_rejected"),
        (503, "generation_unavailable"),
        (429, "generation_rate_limited"),
    ],
)
def test_provider_failures_sanitized_with_shared_429_cooldown(context, status, code):
    model, gate, calls, sessions = client(
        [Response({"detail": "secret"}, status, {"Retry-After": "60"})]
    )
    with pytest.raises(GenerationError, match=f"^{code}$") as error:
        asyncio.run(model.generate(*context))
    assert "secret" not in str(error.value)
    assert len(calls) == gate.calls == 1 and sessions[0].closed
    assert bool(gate.deferred) == (status == 429)
    assert bool(error.value.retry_not_before) == (status == 429)


@pytest.mark.parametrize("action", ["hang", Response({}, 202, {"NVCF-REQID": "test"})])
def test_timeout_and_202_close_sessions_without_hidden_polling(context, action):
    model, gate, calls, sessions = client([action], request_seconds=0.01, total_seconds=0.02)
    with pytest.raises(GenerationError, match="generation_timeout"):
        asyncio.run(model.generate(*context))
    assert len(calls) == gate.calls == 1 and sessions[0].closed


def test_admission_wait_is_in_total_deadline_and_can_fail_closed(context):
    class Slow(Admission):
        async def acquire(self, seconds):
            await asyncio.Event().wait()

    model, _, calls, sessions = client(
        [], admission=Slow(), request_seconds=0.01, total_seconds=0.02
    )
    with pytest.raises(GenerationError, match="generation_timeout") as error:
        asyncio.run(model.generate(*context))
    assert error.value.attempts == 0 and calls == sessions == []

    class Failed(Admission):
        async def acquire(self, seconds):
            raise ProviderBudgetError("private DB information")

    model, _, calls, _ = client([], admission=Failed())
    with pytest.raises(GenerationError, match="^generation_admission_failed$"):
        asyncio.run(model.generate(*context))
    assert not calls


def test_cancellation_propagates_and_closes_session(context):
    model, _, calls, sessions = client(["hang"])

    async def scenario():
        task = asyncio.create_task(model.generate(*context))
        async with asyncio.timeout(2):
            while not calls:
                await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert len(calls) == 1 and sessions[0].closed
    assert model._sdk._async_client.last_inputs == {}


def test_cancelled_waiter_does_not_clear_active_sdk_state(context):
    model, gate, calls, sessions = client(["hang"])

    async def scenario():
        active = asyncio.create_task(model.generate(*context))
        async with asyncio.timeout(2):
            while not calls:
                await asyncio.sleep(0)
        assert model._sdk._async_client.last_inputs
        waiting = asyncio.create_task(model.generate(*context))
        await asyncio.sleep(0)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert model._sdk._async_client.last_inputs
        assert gate.calls == 1
        active.cancel()
        with pytest.raises(asyncio.CancelledError):
            await active

    asyncio.run(scenario())
    assert sessions[0].closed and len(calls) == 1


def test_empty_or_oversized_input_is_not_sent(context):
    question, pack = context
    model, _, calls, _ = client([])
    for changed in (
        pack.model_copy(update={"status": "empty", "items": ()}),
        pack.model_copy(update={"items": pack.items * 31}),
    ):
        with pytest.raises(GenerationError, match="generation_evidence_not_ready"):
            asyncio.run(model.generate(question, changed))
    assert not calls


@pytest.mark.parametrize(
    "limits",
    [
        {"max_tokens": 0},
        {"max_tokens": 4097},
        {"request_seconds": float("nan")},
        {"total_seconds": 291},
        {"reasoning_effort": "unexpected"},
    ],
)
def test_limits_rejected(limits):
    with pytest.raises(GenerationError, match="invalid_generation_limits"):
        GenerationLimits(**limits)


def test_disabled_mode_and_custom_provider_cannot_activate_generation():
    for config in (
        Settings(_env_file=None),
        settings(nvidia_base_url="https://example.com/v1"),
        settings(nvidia_generation_model="other"),
    ):
        with pytest.raises(GenerationError, match="generation_not_configured"):
            BoundedNVIDIAGeneration(config, Admission())


@pytest.mark.parametrize(
    "value",
    [
        draft(status="needs_clarification", claims=[], questions=["purpose"]),
        draft(status="insufficient_evidence", claims=[], reason="not_found"),
        draft(status="out_of_scope", claims=[], explanation="outside_solar"),
    ],
)
def test_nonanswer_drafts_remain_structured_without_invented_claims(value):
    assert AnswerDraft.model_validate(value).status != "answered"


@pytest.mark.parametrize("effort,medium", [("medium", True), ("high", False)])
def test_reasoning_modes_use_the_official_nemotron_chat_template_switches(context, effort, medium):
    model, gate, calls, sessions = client([response()], reasoning_effort=effort)
    result = asyncio.run(model.generate(*context))
    assert result.attempts == gate.calls == len(calls) == 1
    assert calls[0]["chat_template_kwargs"] == {
        "enable_thinking": True,
        "medium_effort": medium,
    }
    assert calls[0]["reasoning_effort"] == effort
    assert sessions[0].closed


@pytest.mark.parametrize("kind", ["non_text", "tool_call"])
def test_non_text_and_tool_outputs_are_rejected_without_retaining_payload(
    context, monkeypatch, kind
):
    from langchain_core.messages import AIMessage
    from langchain_core.outputs import ChatGeneration, ChatResult

    message = AIMessage(
        content=["private output"] if kind == "non_text" else "{}",
        additional_kwargs={
            "tool_calls": [
                {
                    "id": "private-tool",
                    "type": "function",
                    "function": {"name": "forbidden", "arguments": "{}"},
                }
            ]
        }
        if kind == "tool_call"
        else {},
        response_metadata={"finish_reason": "stop"},
    )
    model, gate, calls, sessions = client([response()])
    monkeypatch.setattr(
        type(model._sdk),
        "_process_generate_response",
        lambda *args, **kwargs: ChatResult(generations=[ChatGeneration(message=message)]),
    )
    with pytest.raises(GenerationError) as error:
        asyncio.run(model.generate(*context))
    assert error.value.code == "invalid_generation_output" and error.value.output_failure == kind
    assert "private" not in str(error.value)
    assert len(calls) == gate.calls == 1 and sessions[0].closed


def test_context_is_separate_untrusted_user_data_and_never_added_to_legal_evidence(context):
    from test_context_budget import selected

    from law_rag_api.context_budget import budget_context
    from law_rag_api.question_context import compile_question_context

    original, selection, _ = selected(previous=["설비에 관한 질문"], facts={"capacity": "3 kW"})
    plan = compile_question_context(
        original, budget_context(original, selection), now=context[1].items[0].source_checked_at
    )
    model, gate, calls, _ = client([response()])
    result = asyncio.run(model.generate(original, context[1], context=plan.packet))
    assert result.input_tokens == 100 and result.output_tokens == 20
    assert len(calls) == gate.calls == 1
    prompt = json.loads(calls[0]["messages"][1]["content"])
    assert prompt["conversation_context"]["facts"][0]["value"] == "3 kW"
    assert prompt["conversation_context"]["authority"] == "context_not_legal_evidence"
    assert prompt["evidence"] == [context[1].items[0].evidence.model_dump(mode="json")]
    assert str(selection.facts[0].memory_id) not in json.dumps(prompt["evidence"])


def test_context_memory_identifier_cannot_become_an_official_citation(context):
    from test_context_budget import selected

    from law_rag_api.context_budget import budget_context

    original, selection, _ = selected(previous=["설비 확인"], facts={"capacity": "3 kW"})
    packet = budget_context(original, selection).packet
    content = json.dumps(
        draft(claims=[{"text": "확정 주장", "evidence_ids": [str(selection.facts[0].memory_id)]}])
    )
    model, gate, calls, _ = client([response(content)])
    with pytest.raises(GenerationError) as failure:
        asyncio.run(model.generate(original, context[1], context=packet))
    assert failure.value.output_failure == "unknown_evidence" and gate.calls == len(calls) == 1
