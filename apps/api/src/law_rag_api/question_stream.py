"""A bounded typed-event bridge to FastAPI's native SSE transport."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterable
from contextlib import aclosing
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent
from pydantic import ValidationError

from .contracts import QuestionRequest
from .errors import ErrorResponse, PublicHTTPError
from .events import Event, EventSequence, Failed, FailureCode, Progress, event_adapter
from .execution import ExecutionReport
from .nvidia_embeddings import EmbeddingError
from .nvidia_generation import GenerationError
from .provider_budget import ProviderBudgetError
from .question_admission import QuestionAdmissionError
from .question_service import QuestionServiceError, run_question
from .request_limits import TRANSPORT_TIMEOUT_SECONDS
from .settings import Settings

STREAM_TIMEOUT_SECONDS = TRANSPORT_TIMEOUT_SECONDS
_PHASES = {"accepted": 0, "retrieving": 1, "generating": 2, "validating": 3}


class StreamProtocolError(Exception):
    pass


async def stream_question_events(
    request_id: UUID, question: QuestionRequest, settings: Settings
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

    def fail(code: FailureCode, retry_after: int | None = None) -> None:
        if not closed and not sequence.terminated:
            accept(
                Failed(
                    request_id=request_id,
                    sequence=sequence.last_sequence + 1,
                    event="failed",
                    code=code,
                    retry_after_seconds=retry_after,
                )
            )

    async def produce() -> None:
        try:
            async with asyncio.timeout(STREAM_TIMEOUT_SECONDS):
                report = await run_question(request_id, question, settings, on_event=accept)
                if not isinstance(report, ExecutionReport):
                    raise StreamProtocolError
                if not sequence.terminated:
                    accept(report.terminal)
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            fail("timeout")
        except (StreamProtocolError, ValidationError):
            fail("invalid_response")
        except QuestionAdmissionError as error:
            fail(
                "rate_limited"
                if error.code == "rate_limited"
                else "corpus_not_ready"
                if error.code == "corpus_not_ready"
                else "upstream_unavailable",
                retry_after=error.retry_after,
            )
        except QuestionServiceError as error:
            fail("ai_disabled" if str(error) == "ai_disabled" else "upstream_unavailable")
        except (EmbeddingError, GenerationError, ProviderBudgetError):
            fail("upstream_unavailable")
        except Exception:
            fail("internal_error")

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


def stream_router(settings: Settings) -> APIRouter:
    router = APIRouter(max_body_size=64 * 1024)

    async def stream_input(request: Request, body: QuestionRequest) -> QuestionRequest:
        if request.headers.get("last-event-id") is not None:
            # This request-local stream has no replay/ownership/session store.
            raise PublicHTTPError(422, "invalid_request")
        if settings.ai_mode != "live":
            raise PublicHTTPError(503, "ai_disabled")
        return body

    @router.post(
        "/questions/stream",
        response_class=EventSourceResponse,
        responses={422: {"model": ErrorResponse}, 503: {"model": ErrorResponse}},
    )
    async def stream(
        request: Request,
        body: Annotated[QuestionRequest, Depends(stream_input)],
    ) -> AsyncIterable[ServerSentEvent]:
        async with aclosing(
            stream_question_events(request.state.request_id, body, settings)
        ) as events:
            async for event in events:
                yield event

    return router
