from uuid import UUID

import pytest
from pydantic import ValidationError

from law_rag_api.events import EventSequence, event_adapter

REQUEST_ID = UUID("00000000-0000-4000-8000-000000000001")


def event(kind: str, sequence: int, **fields):
    return event_adapter.validate_python(
        {
            "event": kind,
            "sequence": sequence,
            "request_id": str(REQUEST_ID),
            **fields,
        }
    )


@pytest.mark.parametrize(
    "terminal,fields",
    [
        (
            "completed",
            {
                "answer": {
                    "status": "insufficient_evidence",
                    "reason": "not_found",
                    "as_of": "2026-11-30",
                    "request_id": str(REQUEST_ID),
                }
            },
        ),
        ("failed", {"code": "timeout"}),
        ("cancelled", {"reason": "client_disconnected"}),
    ],
)
def test_exactly_one_terminal_event(terminal, fields) -> None:
    stream = EventSequence(REQUEST_ID)
    stream.accept(event("progress", 1, phase="retrieving"))
    stream.accept(event(terminal, 2, **fields))
    stream.finish()
    for following in [event("progress", 3, phase="generating"), event(terminal, 3, **fields)]:
        with pytest.raises(ValueError, match="already terminated"):
            stream.accept(following)
    assert stream.last_sequence == 2


@pytest.mark.parametrize("sequence", [1, 3])
def test_duplicate_or_missing_sequence_is_rejected(sequence: int) -> None:
    stream = EventSequence(REQUEST_ID)
    stream.accept(event("progress", 1, phase="accepted"))
    with pytest.raises(ValueError, match="contiguous"):
        stream.accept(event("progress", sequence, phase="retrieving"))
    assert stream.last_sequence == 1


def test_another_request_is_rejected_without_state_change() -> None:
    stream = EventSequence(UUID("00000000-0000-4000-8000-000000000002"))
    with pytest.raises(ValueError, match="another request"):
        stream.accept(event("progress", 1, phase="accepted"))
    assert stream.last_sequence == 0


def test_eof_before_terminal_is_incomplete() -> None:
    with pytest.raises(ValueError, match="without a terminal"):
        EventSequence(REQUEST_ID).finish()


def test_progress_cannot_contain_unverified_answer_text() -> None:
    with pytest.raises(ValidationError):
        event("progress", 1, phase="generating", text="unverified-model-output")


def test_failure_does_not_expose_provider_details() -> None:
    with pytest.raises(ValidationError) as error:
        event("failed", 1, code="timeout", detail="private-value")
    assert "private-value" not in str(error.value)


def test_completed_answer_must_belong_to_request() -> None:
    with pytest.raises(ValidationError):
        event(
            "completed",
            1,
            answer={
                "status": "out_of_scope",
                "explanation": "지원 범위 밖입니다.",
                "as_of": "2026-11-30",
                "request_id": "00000000-0000-4000-8000-000000000002",
            },
        )


def test_wire_round_trip() -> None:
    original = event("cancelled", 1, reason="user_cancelled")
    assert event_adapter.validate_json(original.model_dump_json()) == original


@pytest.mark.parametrize(
    "code,retryable",
    [
        ("rate_limited", True),
        ("timeout", True),
        ("upstream_unavailable", True),
        ("provider_access_denied", False),
        ("ai_disabled", False),
        ("corpus_not_ready", False),
        ("invalid_request", False),
    ],
)
def test_retry_policy_is_enforced_by_contract(code, retryable):
    from uuid import uuid4

    from law_rag_api.events import Failed

    failure = Failed(request_id=uuid4(), sequence=1, event="failed", code=code)
    assert failure.retryable is retryable
    assert event_adapter.validate_json(failure.model_dump_json()) == failure
    with pytest.raises(ValueError):
        Failed(request_id=uuid4(), sequence=1, event="failed", code=code, retryable=not retryable)
