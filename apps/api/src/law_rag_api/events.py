"""Validated progress and terminal events, independent of HTTP/SSE transport."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import ConfigDict, Field, TypeAdapter, model_validator

from .contracts import Answer, Contract


class EventContext(Contract):
    request_id: UUID
    sequence: int = Field(gt=0, strict=True)


PROGRESS_PHASE_ORDER = {"accepted": 0, "retrieving": 1, "generating": 2, "validating": 3}


class Progress(EventContext):
    event: Literal["progress"]
    phase: Literal["accepted", "retrieving", "generating", "validating"]


class Completed(EventContext):
    event: Literal["completed"]
    answer: Answer = Field(repr=False)

    @model_validator(mode="after")
    def matching_request(self) -> Self:
        if self.answer.request_id != self.request_id:
            raise ValueError("answer must belong to the event request")
        return self


type FailureCode = Literal[
    "invalid_request",
    "rate_limited",
    "budget_exceeded",
    "timeout",
    "upstream_unavailable",
    "invalid_response",
    "internal_error",
    "corpus_not_ready",
    "ai_disabled",
    "provider_access_denied",
]


def can_retry(code: str) -> bool:
    return code in {
        "rate_limited",
        "timeout",
        "upstream_unavailable",
        "invalid_response",
        "internal_error",
    }


class Failed(EventContext):
    event: Literal["failed"]
    # No free-form provider errors, request bodies, or credentials in the wire contract.
    code: FailureCode
    retryable: bool = Field(default=False, strict=True)
    retry_after_seconds: int | None = Field(default=None, ge=1, strict=True)

    @model_validator(mode="after")
    def retry_policy(self) -> Self:
        expected = can_retry(self.code)
        if "retryable" in self.model_fields_set and self.retryable != expected:
            raise ValueError("retry policy must match failure code")
        object.__setattr__(self, "retryable", expected)
        if self.retry_after_seconds is not None and self.code != "rate_limited":
            raise ValueError("retry delay is only valid for rate limiting")
        return self


class Cancelled(EventContext):
    event: Literal["cancelled"]
    reason: Literal["user_cancelled", "client_disconnected"]


Event = Annotated[Progress | Completed | Failed | Cancelled, Field(discriminator="event")]
event_adapter: TypeAdapter[Event] = TypeAdapter(Event, config=ConfigDict(hide_input_in_errors=True))


class EventSequence:
    """One request-local stream; the caller must serialize writes to this instance.

    This is not durable execution state or an ownership/idempotency mechanism.
    Never publish unvalidated model text as progress. Completed is published only
    after the later citation and semantic gates have accepted the answer.
    """

    def __init__(self, request_id: UUID) -> None:
        self.request_id = request_id
        self.last_sequence = 0
        self.terminated = False

    def accept(self, event: Event) -> None:
        if self.terminated:
            raise ValueError("stream has already terminated")
        if event.request_id != self.request_id:
            raise ValueError("event belongs to another request")
        if event.sequence != self.last_sequence + 1:
            raise ValueError("event sequence must be contiguous starting at one")
        self.last_sequence = event.sequence
        self.terminated = not isinstance(event, Progress)

    def finish(self) -> None:
        if not self.terminated:
            raise ValueError("stream ended without a terminal event")
