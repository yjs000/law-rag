"""Request-local record lifecycle; database transactions end before model execution."""

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from anyio import CancelScope
from pydantic import SecretStr, ValidationError

from .anonymous_ownership import (
    bearer_digest,
    ownership_connection,
    require_owned_conversation,
    require_owner,
)
from .contracts import QuestionRequest
from .conversation_records import begin_question_run, finish_question_run
from .errors import PublicHTTPError
from .events import (
    PROGRESS_PHASE_ORDER,
    Cancelled,
    Event,
    EventSequence,
    Failed,
    Progress,
    event_adapter,
)
from .execution import ExecutionLimits, ExecutionReport, Terminal
from .question_failures import question_failure
from .settings import Settings

RECORD_SECONDS = 5
RECORDED_REQUEST_SECONDS = 60


class RecordProtocolError(Exception):
    pass


class QuestionRunner(Protocol):
    async def __call__(
        self,
        request_id: UUID,
        question: QuestionRequest,
        settings: Settings,
        *,
        now: datetime | None = None,
        limits: ExecutionLimits | None = None,
        on_event: Callable[[Event], None] | None = None,
    ) -> ExecutionReport: ...


@dataclass
class RecordedQuestion:
    request_id: UUID
    conversation_id: UUID
    settings: Settings = field(repr=False)
    authorization: SecretStr = field(repr=False)
    sequence: EventSequence = field(init=False, repr=False)
    terminal: Terminal | None = field(default=None, init=False, repr=False)
    last_phase: int = field(default=-1, init=False)
    reference_clock: datetime | None = field(default=None, init=False)
    started: bool = field(default=False, init=False)
    finished: bool = field(default=False, init=False)
    attempted: bool = field(default=False, init=False)
    cleanup_attempted: bool = field(default=False, init=False)
    entered: float = field(default_factory=time.monotonic, init=False)

    def __post_init__(self) -> None:
        self.sequence = EventSequence(self.request_id)

    async def start(self, question: QuestionRequest) -> None:
        self.attempted = True
        authorization = self.authorization.get_secret_value()
        bearer_digest(authorization)
        async with (
            asyncio.timeout(RECORD_SECONDS),
            ownership_connection(self.settings) as connection,
        ):
            owner = await require_owner(connection, authorization)
            await require_owned_conversation(
                connection, owner, self.conversation_id, for_update=True
            )
            clock = await begin_question_run(
                connection, self.conversation_id, self.request_id, question
            )
        self.reference_clock = clock.astimezone(UTC)
        self.started = True

    def observe(self, event: Event) -> None:
        try:
            checked = event_adapter.validate_python(event.model_dump())
            if isinstance(checked, Progress):
                phase = PROGRESS_PHASE_ORDER[checked.phase]
                if phase <= self.last_phase:
                    raise RecordProtocolError
                self.last_phase = phase
            self.sequence.accept(checked)
            if not isinstance(checked, Progress):
                self.terminal = checked
        except (ValidationError, ValueError, AttributeError):
            raise RecordProtocolError from None

    async def complete(self, terminal: Terminal) -> None:
        if self.finished:
            return
        if self.terminal is None:
            self.observe(terminal)
        elif self.terminal != terminal:
            raise RecordProtocolError
        authorization = self.authorization.get_secret_value()
        bearer_digest(authorization)
        async with (
            asyncio.timeout(RECORD_SECONDS),
            ownership_connection(self.settings) as connection,
        ):
            owner = await require_owner(connection, authorization)
            await require_owned_conversation(
                connection, owner, self.conversation_id, for_update=True
            )
            try:
                await finish_question_run(
                    connection, self.conversation_id, self.request_id, terminal
                )
            except ValueError as error:
                if str(error) == "stored_run_not_found":
                    raise PublicHTTPError(404, "not_found") from None
                raise PublicHTTPError(409, "state_conflict") from None
        self.finished = True

    async def cleanup(self, error: BaseException | None) -> None:
        if self.finished or not self.attempted or self.cleanup_attempted:
            return
        self.cleanup_attempted = True
        terminal = self.terminal
        if terminal is None:
            if error is None or isinstance(error, (asyncio.CancelledError, GeneratorExit)):
                terminal = Cancelled(
                    request_id=self.request_id,
                    sequence=self.sequence.last_sequence + 1,
                    event="cancelled",
                    reason="client_disconnected",
                )
            else:
                terminal = question_failure(
                    error if isinstance(error, Exception) else RuntimeError(),
                    self.request_id,
                    self.sequence.last_sequence + 1,
                )
        try:
            # SSE cancels its AnyIO scope repeatedly on disconnect; shield only bounded DB cleanup.
            with CancelScope(shield=True):
                await self.complete(terminal)
        except (Exception, asyncio.CancelledError):
            # A lost/ambiguous database write leaves the original running record for later recovery.
            # Never fabricate a successful save or recreate explicitly discarded ownership.
            pass


@asynccontextmanager
async def question_recording(
    request_id: UUID,
    conversation_id: UUID | None,
    authorization: str | None,
    question: QuestionRequest,
    settings: Settings,
) -> AsyncIterator[RecordedQuestion | None]:
    if conversation_id is None:
        yield None
        return
    record = RecordedQuestion(request_id, conversation_id, settings, SecretStr(authorization or ""))
    failure: BaseException | None = None
    try:
        await record.start(question)
        yield record
    except BaseException as error:
        failure = error
        raise
    finally:
        await record.cleanup(failure)


async def run_recorded_question(
    record: RecordedQuestion,
    question: QuestionRequest,
    runner: QuestionRunner,
    *,
    on_event: Callable[[Event], None] | None = None,
) -> Terminal:
    if not record.started or record.reference_clock is None:
        raise RecordProtocolError

    def observe(event: Event) -> None:
        record.observe(event)
        # Terminal publication waits for durable commit. Progress remains synchronous/nonblocking.
        if isinstance(event, Progress) and on_event is not None:
            on_event(event)

    try:
        seconds = RECORDED_REQUEST_SECONDS - (time.monotonic() - record.entered) - RECORD_SECONDS
        if seconds <= 0:
            raise TimeoutError
        async with asyncio.timeout(seconds):
            report = await runner(
                record.request_id,
                question,
                record.settings,
                now=record.reference_clock,
                limits=ExecutionLimits(total_seconds=seconds),
                on_event=observe,
            )
        if not isinstance(report, ExecutionReport):
            raise RecordProtocolError
        terminal = record.terminal or report.terminal
    except asyncio.CancelledError:
        raise
    except TimeoutError as error:
        if record.terminal is None:
            terminal = question_failure(error, record.request_id, record.sequence.last_sequence + 1)
        elif isinstance(record.terminal, Cancelled):
            terminal = question_failure(error, record.request_id, record.terminal.sequence)
            record.terminal = terminal
        else:
            terminal = record.terminal
    except Exception as error:
        terminal = record.terminal or (
            Failed(
                request_id=record.request_id,
                sequence=record.sequence.last_sequence + 1,
                event="failed",
                code="invalid_response",
            )
            if isinstance(error, RecordProtocolError)
            else question_failure(error, record.request_id, record.sequence.last_sequence + 1)
        )
    await record.complete(terminal)
    if on_event is not None:
        on_event(terminal)
    return terminal
