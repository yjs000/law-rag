"""A bounded typed-event bridge to FastAPI's native SSE transport."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable
from contextlib import aclosing
from dataclasses import dataclass
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import ValidationError

from .anonymous_ownership import require_browser_mutation
from .contracts import QuestionRequest
from .errors import ErrorResponse, PublicHTTPError
from .events import (
    PROGRESS_PHASE_ORDER,
    Event,
    EventSequence,
    Failed,
    FailureCode,
    Progress,
    event_adapter,
)
from .execution import ExecutionReport, Terminal
from .question_failures import QUESTION_ERRORS, question_failure
from .question_idempotency import submission_key
from .question_recording import (
    RecordedQuestion,
    RecordProtocolError,
    question_recording,
    run_recorded_question,
)
from .question_service import run_question
from .request_limits import TRANSPORT_TIMEOUT_SECONDS
from .settings import Settings

STREAM_TIMEOUT_SECONDS = TRANSPORT_TIMEOUT_SECONDS
_PHASES = PROGRESS_PHASE_ORDER


class StreamProtocolError(Exception):
    pass


async def stream_question_events(
    request_id: UUID,
    question: QuestionRequest,
    settings: Settings,
    *,
    record: RecordedQuestion | None = None,
) -> AsyncGenerator[ServerSentEvent, None]:
    # Four monotonic progress phases and one terminal fit even a paused consumer.
    queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=8)
    sequence = EventSequence(request_id)
    last_phase, closed = -1, False

    def accept(event: Event) -> None:
        nonlocal last_phase
        if closed or sequence.terminated:
            raise StreamProtocolError
        try:
            checked = event_adapter.validate_python(event.model_dump())
            if isinstance(checked, Progress):
                phase = _PHASES[checked.phase]
                if phase <= last_phase:
                    raise StreamProtocolError
                last_phase = phase
            sequence.accept(checked)
            queue.put_nowait(checked)
        except (ValidationError, ValueError, AttributeError, asyncio.QueueFull):
            raise StreamProtocolError from None

    async def fail(code: FailureCode, retry_after: int | None = None) -> None:
        if not closed and not sequence.terminated:
            failure: Terminal = Failed(
                request_id=request_id,
                sequence=sequence.last_sequence + 1,
                event="failed",
                code=code,
                retry_after_seconds=retry_after,
            )
            if record is not None:
                candidate = record.terminal or failure
                try:
                    await record.complete(candidate)
                    failure = candidate
                except (Exception, asyncio.CancelledError):
                    # Do not publish a completed answer whose storage could not be acknowledged.
                    failure = Failed(
                        request_id=request_id,
                        sequence=sequence.last_sequence + 1,
                        event="failed",
                        code="upstream_unavailable",
                    )
            if not closed and not sequence.terminated:
                accept(failure)

    async def produce() -> None:
        try:
            async with asyncio.timeout(STREAM_TIMEOUT_SECONDS):
                if record is not None:
                    terminal = await run_recorded_question(
                        record, question, run_question, on_event=accept
                    )
                else:
                    report = await run_question(request_id, question, settings, on_event=accept)
                    if not isinstance(report, ExecutionReport):
                        raise StreamProtocolError
                    terminal = report.terminal
                if not sequence.terminated:
                    accept(terminal)
        except asyncio.CancelledError:
            raise
        except (StreamProtocolError, RecordProtocolError, ValidationError):
            await fail("invalid_response")
        except QUESTION_ERRORS as error:
            failure = question_failure(error, request_id, sequence.last_sequence + 1)
            await fail(failure.code, retry_after=failure.retry_after_seconds)
        except Exception:
            await fail("internal_error")

    producer = asyncio.create_task(produce())
    try:
        while True:
            event = await queue.get()
            yield ServerSentEvent(
                data=event.model_dump(mode="json"),
                event=event.event,
                id=f"{request_id}:{event.sequence}",
            )
            if not isinstance(event, Progress):
                sequence.finish()
                break
    finally:
        closed = True
        if not sequence.terminated and not producer.done():
            producer.cancel()
        try:
            await producer  # Complete normal provider cleanup; cancel/await on close.
        except asyncio.CancelledError:
            pass
        if record is not None and not record.finished:
            await record.cleanup(asyncio.CancelledError())


def stream_router(settings: Settings) -> APIRouter:
    router = APIRouter(max_body_size=64 * 1024)

    @dataclass(frozen=True)
    class PreparedStream:
        question: QuestionRequest
        record: RecordedQuestion | None

    async def stream_input(
        request: Request, body: QuestionRequest, conversation_id: UUID | None = None
    ) -> AsyncGenerator[PreparedStream, None]:
        if request.headers.get("last-event-id") is not None:
            raise PublicHTTPError(422, "invalid_request")
        key = submission_key(conversation_id, request.headers.get("idempotency-key"))
        if conversation_id is not None:
            require_browser_mutation(request, settings)
        async with question_recording(
            request.state.request_id,
            conversation_id,
            request.headers.get("authorization"),
            key,
            body,
            settings,
        ) as record:
            if record is not None:
                request.state.request_id = record.request_id
                if record.running:
                    raise PublicHTTPError(409, "request_in_progress")
            if settings.ai_mode != "live" and not (record is not None and record.replayed):
                if record is not None:
                    await record.complete(
                        Failed(
                            request_id=request.state.request_id,
                            sequence=1,
                            event="failed",
                            code="ai_disabled",
                        )
                    )
                raise PublicHTTPError(503, "ai_disabled")
            yield PreparedStream(body, record)

    @router.post(
        "/questions/stream",
        response_class=EventSourceResponse,
        responses={422: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
    )
    async def stream(
        request: Request,
        body: Annotated[PreparedStream, Depends(stream_input)],
    ) -> AsyncIterable[ServerSentEvent]:
        async with aclosing(
            stream_question_events(
                request.state.request_id, body.question, settings, record=body.record
            )
        ) as events:
            async for event in events:
                yield event

    return router
