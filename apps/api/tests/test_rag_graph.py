import asyncio
from datetime import UTC, date, datetime
from uuid import uuid4

import pytest
from test_nvidia_generation import context as context
from test_nvidia_generation import draft

from law_rag_api.contracts import Answered, Claim, InsufficientEvidence, QuestionRequest
from law_rag_api.nvidia_generation import AnswerDraft, GenerationResult
from law_rag_api.rag_graph import GraphError, RAGWorkflow, ValidationDecision

NOW = datetime(2026, 11, 30, 1, tzinfo=UTC)


def workflow(pack, *, decision=None, failure=None):
    calls = []

    async def search(conditions):
        calls.append("search")
        if failure:
            raise failure
        return pack

    async def generate(question, evidence):
        calls.append("generate")
        return GenerationResult(AnswerDraft.model_validate(draft()), 1, 1, 100, 20)

    async def validate(request_id, conditions, evidence, generated):
        calls.append("validate")
        if decision is not None:
            return decision
        # Stub verifier tests orchestration only, never raw-source/semantic quality.
        return ValidationDecision(
            code="accepted",
            answer=Answered(
                request_id=request_id,
                as_of=conditions.as_of,
                status="answered",
                claims=(Claim(text="구조 검사 결과", evidence_ids=("e:test",)),),
                evidence=(evidence.items[0].evidence,),
            ),
        )

    return RAGWorkflow(search=search, generate=generate, validate=validate), calls


def test_normal_path_separates_search_pack_draft_and_explicit_verification(context):
    question, pack = context
    graph, calls = workflow(pack)
    request_id = uuid4()
    result = asyncio.run(graph.run(request_id, question, now=NOW))
    assert result.status == "completed" and result.answer.request_id == request_id
    assert result.validation_code == "accepted"
    assert calls == ["search", "generate", "validate"]
    assert "generation" not in result.model_dump() and "question" not in result.model_dump()
    assert question.question not in repr(result)


@pytest.mark.parametrize(
    "question,status",
    [
        (QuestionRequest(question="작년에 설치한 태양광 허가는요?"), "needs_clarification"),
        (
            QuestionRequest(
                question="기준일과 사건 날짜",
                as_of=date(2026, 11, 20),
                event_date=date(2026, 11, 19),
            ),
            "needs_clarification",
        ),
        (QuestionRequest(question="미래 법률", as_of=date(2027, 1, 1)), "insufficient_evidence"),
    ],
)
def test_policy_abstention_does_not_start_search_or_generation(context, question, status):
    graph, calls = workflow(context[1])
    result = asyncio.run(graph.run(uuid4(), question, now=NOW))
    assert result.status == "abstained" and result.answer.status == status
    assert result.validation_code is None and calls == []


@pytest.mark.parametrize(
    "reason,expected",
    [("no_matching_chunks", "not_found"), ("unsupported_date", "unsupported_date")],
)
def test_empty_search_abstains_without_generation(context, reason, expected):
    question, pack = context
    graph, calls = workflow(
        pack.model_copy(update={"status": "empty", "reason": reason, "items": ()})
    )
    result = asyncio.run(graph.run(uuid4(), question, now=NOW))
    assert result.answer.status == "insufficient_evidence" and result.answer.reason == expected
    assert calls == ["search"]


def test_unprepared_and_search_failures_are_errors_not_insufficient_evidence(context):
    question, pack = context
    graph, calls = workflow(pack.model_copy(update={"status": "not_ready", "items": ()}))
    with pytest.raises(GraphError, match="corpus_not_ready"):
        asyncio.run(graph.run(uuid4(), question, now=NOW))
    assert calls == ["search"]
    graph, calls = workflow(pack, failure=TimeoutError("synthetic"))
    with pytest.raises(TimeoutError):
        asyncio.run(graph.run(uuid4(), question, now=NOW))
    assert calls == ["search"]


@pytest.mark.parametrize(
    "code", ["invalid_citation", "unsupported_claim", "validation_not_configured"]
)
def test_rejected_validation_exposes_no_draft_and_never_regenerates(context, code):
    question, pack = context
    graph, calls = workflow(pack, decision=ValidationDecision(code=code, answer=None))
    result = asyncio.run(graph.run(uuid4(), question, now=NOW))
    assert result.status == "validation_rejected" and result.answer is None
    assert result.validation_code == code
    assert calls == ["search", "generate", "validate"]
    assert "claims" not in result.model_dump_json()


def test_cross_request_or_date_verifier_answers_rejected(context):
    question, pack = context
    for request_id, as_of in ((uuid4(), pack.as_of), (None, date(2026, 11, 29))):
        actual_request = uuid4()
        decision = ValidationDecision(
            code="accepted",
            answer=InsufficientEvidence(
                request_id=request_id or actual_request,
                as_of=as_of,
                status="insufficient_evidence",
                reason="not_found",
            ),
        )
        graph, _ = workflow(pack, decision=decision)
        with pytest.raises(GraphError, match="validation_context_mismatch"):
            asyncio.run(graph.run(actual_request, question, now=NOW))


def test_no_permissive_default_validator():
    with pytest.raises(TypeError):
        RAGWorkflow(search=lambda: None, generate=lambda: None)


def test_global_tracing_disabled_for_sensitive_graph_state(context, monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "true")

    def unexpected(*args, **kwargs):
        pytest.fail("legal graph state must not reach exported LangSmith traces")

    monkeypatch.setattr(
        "langchain_core.tracers.langchain.LangChainTracer.on_chain_start", unexpected
    )
    graph, calls = workflow(context[1])
    asyncio.run(graph.run(uuid4(), context[0], now=NOW))
    assert calls == ["search", "generate", "validate"]


def test_concurrent_requests_have_no_shared_memory_or_checkpoint(context):
    graph, _ = workflow(context[1])
    ids = (uuid4(), uuid4())

    async def scenario():
        return await asyncio.gather(
            *(graph.run(request_id, context[0], now=NOW) for request_id in ids)
        )

    results = asyncio.run(scenario())
    assert tuple(item.answer.request_id for item in results) == ids
    assert graph._graph.checkpointer is None
