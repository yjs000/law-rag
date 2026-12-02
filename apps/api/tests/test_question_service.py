import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from test_retrieval import NOW, Model, prepare_scope
from test_retrieval import corpus as corpus

from law_rag_api.contracts import QuestionRequest
from law_rag_api.events import Completed, Failed, Progress
from law_rag_api.nvidia_generation import AnswerDraft, GenerationResult
from law_rag_api.question_service import QuestionServiceError, run_question
from law_rag_api.settings import Settings


def install_models(monkeypatch, *, bad_id=False):
    calls = []

    class Embedder(Model):
        def __init__(self, *args, **kwargs):
            super().__init__()

        async def run_batch(self, *args, **kwargs):
            calls.append("embed")
            return await super().run_batch(*args, **kwargs)

    class Generator:
        def __init__(self, *args, **kwargs):
            pass

        async def generate(self, question, pack, **kwargs):
            calls.append("generate")
            identifier = "e:invented" if bad_id else pack.items[0].evidence.evidence_id
            generated = AnswerDraft(
                status="answered",
                claims=({"text": "검사 주장", "evidence_ids": (identifier,)},),
                questions=(),
                reason=None,
                explanation=None,
            )
            return GenerationResult(generated, 1, 1, 100, 20)

    monkeypatch.setattr("law_rag_api.question_service.BoundedNVIDIAEmbeddings", Embedder)
    monkeypatch.setattr("law_rag_api.question_service.BoundedNVIDIAGeneration", Generator)
    return calls


def settings():
    return Settings(
        _env_file=None,
        ai_mode="live",
        nvidia_api_key="synthetic",
        database_url=os.environ["TEST_DATABASE_URL"],
    )


def test_real_db_search_graph_citation_gate_and_final_event_are_assembled(
    corpus, collect, monkeypatch
):
    prepare_scope(corpus, collect, include_references=True)
    calls = install_models(monkeypatch)
    events = []
    result = asyncio.run(
        run_question(
            uuid4(),
            QuestionRequest(question="태양광 정의를 설명해 주세요."),
            settings(),
            now=NOW,
            on_event=events.append,
        )
    )
    assert isinstance(result.terminal, Completed) and result.terminal.answer.status == "answered"
    assert calls == ["embed", "generate"] and result.model_calls == 2
    assert [event.phase for event in events if isinstance(event, Progress)] == [
        "accepted",
        "retrieving",
        "generating",
        "validating",
    ]
    assert all("claims" not in event.model_dump_json() for event in events[:-1])
    assert result.terminal.answer.evidence[0].source_url.startswith("https://www.law.go.kr/LSW/")


def test_unknown_model_citation_never_emits_answer_body(corpus, collect, monkeypatch):
    prepare_scope(corpus, collect, include_references=True)
    calls = install_models(monkeypatch, bad_id=True)
    events = []
    result = asyncio.run(
        run_question(
            uuid4(),
            QuestionRequest(question="태양광 정의"),
            settings(),
            now=NOW,
            on_event=events.append,
        )
    )
    assert isinstance(result.terminal, Failed) and result.terminal.code == "invalid_response"
    assert calls == ["embed", "generate"]
    assert all("검사 주장" not in event.model_dump_json() for event in events)


def test_unprepared_corpus_stops_before_models_and_remains_system_failure(
    corpus, collect, monkeypatch
):
    prepare_scope(corpus, collect, include_references=True)
    with corpus.begin() as connection:
        connection.execute(text("UPDATE legal.law_versions SET search_state='not_indexed'"))
    calls = install_models(monkeypatch)
    result = asyncio.run(
        run_question(uuid4(), QuestionRequest(question="태양광 정의"), settings(), now=NOW)
    )
    assert isinstance(result.terminal, Failed) and result.terminal.code == "corpus_not_ready"
    assert not calls and result.model_calls == 0


def test_disabled_preview_or_production_never_opens_provider_or_db(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("disabled AI must not create external adapters")

    monkeypatch.setattr("law_rag_api.question_service.open_provider_budget", unexpected)
    for target in (
        {"environment": "development"},
        {"vercel_env": "preview"},
        {"environment": "production"},
    ):
        config = Settings(
            _env_file=None,
            ai_mode="disabled",
            database_url=None,
            nvidia_api_key=None,
            law_api_oc=None,
            supabase_secret_key=None,
            **target,
        )
        with pytest.raises(QuestionServiceError, match="^ai_disabled$"):
            asyncio.run(run_question(uuid4(), QuestionRequest(question="질문"), config))


def test_repeated_service_request_is_rejected_before_more_models(corpus, collect, monkeypatch):
    from law_rag_api.question_admission import QuestionAdmissionError

    prepare_scope(corpus, collect, include_references=True)
    calls = install_models(monkeypatch)

    async def scenario():
        await run_question(uuid4(), QuestionRequest(question="태양광 정의"), settings(), now=NOW)
        assert calls == ["embed", "generate"]
        with pytest.raises(QuestionAdmissionError, match="rate_limited"):
            await run_question(uuid4(), QuestionRequest(question="다른 질문"), settings(), now=NOW)
        assert calls == ["embed", "generate"]

    asyncio.run(scenario())


def test_short_budget_reserves_verification_time_instead_of_starting_generation(
    corpus, collect, monkeypatch
):
    from law_rag_api.execution import ExecutionLimits

    prepare_scope(corpus, collect, include_references=True)
    calls = install_models(monkeypatch)
    result = asyncio.run(
        run_question(
            uuid4(),
            QuestionRequest(question="태양광 정의"),
            settings(),
            now=NOW,
            limits=ExecutionLimits(total_seconds=5),
        )
    )
    assert isinstance(result.terminal, Failed) and result.terminal.code == "timeout"
    assert result.model_calls == 1 and calls == ["embed"]


def test_time_policy_outlives_execution_and_reserves_cleanup():
    from law_rag_api.question_admission import CLEANUP_SECONDS
    from law_rag_api.request_limits import (
        ADMISSION_TIMEOUT_SECONDS,
        EXECUTION_TIMEOUT_SECONDS,
        GENERATION_TIMEOUT_SECONDS,
        QUESTION_LEASE_SECONDS,
        TRANSPORT_TIMEOUT_SECONDS,
        VALIDATION_RESERVE_SECONDS,
    )

    assert GENERATION_TIMEOUT_SECONDS + VALIDATION_RESERVE_SECONDS < EXECUTION_TIMEOUT_SECONDS
    assert EXECUTION_TIMEOUT_SECONDS < TRANSPORT_TIMEOUT_SECONDS <= 300
    assert QUESTION_LEASE_SECONDS > ADMISSION_TIMEOUT_SECONDS + CLEANUP_SECONDS


def test_next_day_default_uses_published_data_and_source_view_without_new_collection(
    corpus, collect, monkeypatch
):
    from datetime import timedelta

    from pydantic import SecretStr

    from law_rag_api.source_lookup import lookup_source

    prepare_scope(corpus, collect, include_references=True)
    calls = install_models(monkeypatch)
    next_day = NOW + timedelta(days=1)
    result = asyncio.run(
        run_question(
            uuid4(),
            QuestionRequest(question="태양광 정의를 설명해 주세요."),
            settings(),
            now=next_day,
        )
    )
    assert isinstance(result.terminal, Completed)
    answer = result.terminal.answer
    assert answer.status == "answered" and answer.as_of == NOW.date()
    assert calls == ["embed", "generate"]
    source = asyncio.run(
        lookup_source(
            answer.evidence[0].evidence_id,
            answer.as_of,
            database_url=SecretStr(os.environ["TEST_DATABASE_URL"]),
            now=next_day,
        )
    )
    assert source.item.evidence == answer.evidence[0]
    with corpus.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM retrieval.question_leases")) == 0
