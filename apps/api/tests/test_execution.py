import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from test_nvidia_generation import context as context
from test_nvidia_generation import draft

from law_rag_api.contracts import Answered, Claim, QuestionRequest
from law_rag_api.events import Cancelled, Completed, Failed, Progress
from law_rag_api.execution import ExecutionLimits, execute
from law_rag_api.nvidia_generation import AnswerDraft, GenerationError, GenerationResult
from law_rag_api.rag_graph import ValidationDecision
from law_rag_api.retrieval import RetrievalError

NOW = datetime(2026, 11, 30, 1, tzinfo=UTC)


def dependencies(pack, *, search_action=None, generation_action=None, decision="accepted"):
    calls, remaining, closed = [], [], []

    async def action(value, stage):
        try:
            if value == "hang":
                await asyncio.Event().wait()
            if isinstance(value, BaseException):
                raise value
        finally:
            closed.append(stage)

    async def search(conditions, seconds):
        calls.append("search")
        remaining.append(seconds)
        await action(search_action, "search")
        return pack

    async def generate(question, evidence, seconds):
        calls.append("generate")
        remaining.append(seconds)
        await action(generation_action, "generate")
        return GenerationResult(AnswerDraft.model_validate(draft()), 1, 1, 10, 10)

    async def validate(request_id, conditions, evidence, generated):
        calls.append("validate")
        return ValidationDecision(
            code=decision,
            answer=Answered(
                request_id=request_id,
                as_of=conditions.as_of,
                status="answered",
                claims=(Claim(text="구조 검사", evidence_ids=("e:test",)),),
                evidence=(evidence.items[0].evidence,),
            )
            if decision == "accepted"
            else None,
        )

    return {"search": search, "generate": generate, "validate": validate}, calls, remaining, closed


def run(context, *, kwargs=None, **options):
    deps, calls, remaining, closed = dependencies(context[1], **options)
    events = []
    report = asyncio.run(
        execute(uuid4(), context[0], now=NOW, on_event=events.append, **deps, **(kwargs or {}))
    )
    return report, events, calls, remaining, closed


def assert_single_terminal(events):
    terminals = [event for event in events if not isinstance(event, Progress)]
    assert len(terminals) == 1 and events[-1] is terminals[0]
    assert [event.sequence for event in events] == list(range(1, len(events) + 1))
    return terminals[0]


def test_limits_pass_remaining_time_and_observe_only_safe_steps(context):
    report, events, calls, remaining, _ = run(context)
    assert isinstance(assert_single_terminal(events), Completed)
    assert report.phases == ("accepted", "retrieving", "generating", "validating")
    assert report.model_calls == report.reserved_calls == 2
    assert calls == ["search", "generate", "validate"]
    assert 0 < remaining[1] < remaining[0] <= 290
    assert all(
        set(event.model_dump()) <= {"request_id", "sequence", "event", "phase"}
        for event in events
        if isinstance(event, Progress)
    )
    assert context[0].question not in repr(report)


@pytest.mark.parametrize("limit,expected", [(0, []), (1, ["search"])])
def test_call_budget_prevents_next_stage_from_starting(context, limit, expected):
    report, events, calls, _, _ = run(
        context, kwargs={"limits": ExecutionLimits(max_model_calls=limit)}
    )
    assert isinstance(assert_single_terminal(events), Failed)
    assert report.terminal.code == "budget_exceeded" and calls == expected
    assert report.reserved_calls == limit


def test_policy_clarification_needs_no_model_budget(context):
    question = QuestionRequest(question="작년 태양광 설치에 적용되는 법은?")
    report, events, calls, _, _ = run(
        (question, context[1]), kwargs={"limits": ExecutionLimits(max_model_calls=0)}
    )
    assert isinstance(assert_single_terminal(events), Completed)
    assert report.terminal.answer.status == "needs_clarification"
    assert not calls and report.model_calls == report.reserved_calls == 0


@pytest.mark.parametrize("stage", ["search", "generate"])
def test_total_timeout_cancels_active_stage_and_never_starts_following_calls(context, stage):
    options = {"search_action" if stage == "search" else "generation_action": "hang"}
    # The deadline includes graph initialization. Under load it can exceed 50ms;
    # leave room to enter the intended stage before checking its cancellation.
    report, events, calls, _, closed = run(
        context, kwargs={"limits": ExecutionLimits(total_seconds=1)}, **options
    )
    assert isinstance(assert_single_terminal(events), Failed)
    assert report.terminal.code == "timeout" and report.model_calls is None
    assert calls == (["search"] if stage == "search" else ["search", "generate"])
    assert stage in closed


@pytest.mark.parametrize(
    "error,code,calls",
    [
        (RetrievalError("query_provider_rate_limited", model_calls=1), "rate_limited", 1),
        (RetrievalError("retrieval_unavailable", model_calls=0), "upstream_unavailable", 0),
        (RetrievalError("retrieval_timeout", model_calls=None), "timeout", None),
        (RuntimeError("private question and secret"), "internal_error", None),
    ],
)
def test_provider_errors_are_terminal_sanitized_without_retry(context, error, code, calls):
    report, events, stages, _, _ = run(context, search_action=error)
    assert isinstance(assert_single_terminal(events), Failed)
    assert report.terminal.code == code and report.model_calls == calls
    assert stages == ["search"]
    assert "private" not in report.model_dump_json() and "secret" not in repr(report)


def test_generation_failure_and_validation_rejection_never_regenerate(context):
    report, events, calls, _, _ = run(
        context, generation_action=GenerationError("invalid_generation_output", attempts=1)
    )
    assert report.terminal.code == "invalid_response" and report.model_calls == 2
    assert calls == ["search", "generate"]
    assert_single_terminal(events)
    report, events, calls, _, _ = run(context, decision="unsupported_claim")
    assert report.terminal.code == "invalid_response" and calls.count("generate") == 1
    assert_single_terminal(events)


def test_user_cancel_stops_inflight_stage_and_cleans_up(context):
    deps, calls, _, closed = dependencies(context[1], generation_action="hang")
    events, cancel = [], asyncio.Event()

    async def scenario():
        task = asyncio.create_task(
            execute(uuid4(), context[0], now=NOW, cancel=cancel, on_event=events.append, **deps)
        )
        async with asyncio.timeout(2):
            while "generate" not in calls:
                await asyncio.sleep(0)
        cancel.set()
        return await task

    report = asyncio.run(scenario())
    assert isinstance(assert_single_terminal(events), Cancelled)
    assert report.terminal.reason == "user_cancelled" and report.model_calls is None
    assert "generate" in closed and "validate" not in calls


def test_caller_task_cancel_propagates_after_recording_disconnect(context):
    deps, calls, _, closed = dependencies(context[1], search_action="hang")
    events = []

    async def scenario():
        task = asyncio.create_task(
            execute(uuid4(), context[0], now=NOW, on_event=events.append, **deps)
        )
        async with asyncio.timeout(2):
            while not calls:
                await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    terminal = assert_single_terminal(events)
    assert terminal.reason == "client_disconnected" and "search" in closed


def test_cancel_before_start_or_between_steps_never_starts_next_call(context):
    deps, calls, _, _ = dependencies(context[1])
    events, cancel = [], asyncio.Event()
    cancel.set()
    report = asyncio.run(
        execute(uuid4(), context[0], now=NOW, cancel=cancel, on_event=events.append, **deps)
    )
    assert report.terminal.reason == "user_cancelled" and not calls
    assert_single_terminal(events)

    cancel.clear()
    events.clear()

    def observe(event):
        events.append(event)
        if isinstance(event, Progress) and event.phase == "generating":
            cancel.set()

    report = asyncio.run(
        execute(uuid4(), context[0], now=NOW, cancel=cancel, on_event=observe, **deps)
    )
    assert report.terminal.reason == "user_cancelled" and calls == ["search"]
    assert_single_terminal(events)


def test_broken_event_consumer_does_not_create_two_terminal_states(context):
    deps, calls, _, _ = dependencies(context[1])

    def closed(event):
        raise RuntimeError("closed consumer")

    report = asyncio.run(execute(uuid4(), context[0], now=NOW, on_event=closed, **deps))
    assert isinstance(report.terminal, Cancelled) and not report.terminal_delivered
    assert report.terminal.sequence == 2 and not calls

    def terminal_closed(event):
        if not isinstance(event, Progress):
            raise RuntimeError("closed on terminal delivery")

    report = asyncio.run(execute(uuid4(), context[0], now=NOW, on_event=terminal_closed, **deps))
    assert isinstance(report.terminal, Completed) and not report.terminal_delivered


@pytest.mark.parametrize(
    "limits",
    [
        {"max_model_calls": 3},
        {"max_model_calls": True},
        {"total_seconds": 0},
        {"total_seconds": float("inf")},
        {"total_seconds": 291},
    ],
)
def test_invalid_limits_fail_before_any_execution(limits):
    with pytest.raises(ValueError, match="invalid_execution_limits"):
        ExecutionLimits(**limits)


@pytest.mark.parametrize("stage", ["search", "generate"])
def test_provider_429_preserves_retry_delay_without_repeating_calls(context, stage):
    from datetime import timedelta

    until = datetime.now(UTC) + timedelta(seconds=60)
    error = (
        RetrievalError("query_provider_rate_limited", model_calls=1, retry_not_before=until)
        if stage == "search"
        else GenerationError("generation_rate_limited", attempts=1, retry_not_before=until)
    )
    report, events, calls, _, _ = run(
        context, **{"search_action" if stage == "search" else "generation_action": error}
    )
    terminal = assert_single_terminal(events)
    assert terminal.code == "rate_limited" and terminal.retryable
    assert 55 <= terminal.retry_after_seconds <= 60
    assert calls == (["search"] if stage == "search" else ["search", "generate"])
    assert "claims" not in terminal.model_dump_json()


@pytest.mark.parametrize("stage", ["search", "generate"])
def test_provider_access_denial_requires_operator_action_without_retry(context, stage):
    error = (
        RetrievalError("query_provider_access_denied", model_calls=1)
        if stage == "search"
        else GenerationError("generation_authentication_failed", attempts=1)
    )
    report, events, calls, _, _ = run(
        context, **{"search_action" if stage == "search" else "generation_action": error}
    )
    terminal = assert_single_terminal(events)
    assert terminal.code == "provider_access_denied" and terminal.retryable is False
    assert terminal.retry_after_seconds is None
    assert calls == (["search"] if stage == "search" else ["search", "generate"])


def test_generation_can_cross_old_deadline_without_exposing_unverified_content(
    context, monkeypatch
):
    from types import SimpleNamespace

    clock = [1000.0]
    monkeypatch.setattr("law_rag_api.execution.time", SimpleNamespace(monotonic=lambda: clock[0]))
    deps, calls, _, _ = dependencies(context[1])
    original = deps["generate"]

    async def generate(*args):
        clock[0] += 75
        return await original(*args)

    deps["generate"] = generate
    events = []
    report = asyncio.run(execute(uuid4(), context[0], now=NOW, on_event=events.append, **deps))
    assert isinstance(assert_single_terminal(events), Completed)
    assert report.elapsed_ms == 75000 and report.model_calls == 2
    assert calls == ["search", "generate", "validate"]
    assert all("claims" not in event.model_dump_json() for event in events[:-1])


def test_collection_date_lookup_shares_execution_deadline_and_is_cancelled_before_models(context):
    lookup_closed = []

    async def planner(question, now):
        try:
            await asyncio.Event().wait()
        finally:
            lookup_closed.append(True)

    report, _, calls, _, _ = run(
        context, kwargs={"planner": planner, "limits": ExecutionLimits(total_seconds=1)}
    )
    assert isinstance(report.terminal, Failed) and report.terminal.code == "timeout"
    assert lookup_closed == [True] and calls == [] and report.model_calls == 0
