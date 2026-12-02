"""Request-local record lifecycle; database transactions end before model execution."""

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from anyio import CancelScope
from pydantic import SecretStr, ValidationError
from sqlalchemy import text

from .anonymous_ownership import (
    bearer_digest,
    ownership_connection,
    require_owned_conversation,
    require_owner,
)
from .contracts import NeedsClarification, QuestionRequest
from .conversation_records import begin_question_run, finish_question_run
from .errors import PublicHTTPError
from .events import (
    PROGRESS_PHASE_ORDER,
    Cancelled,
    Completed,
    Event,
    EventSequence,
    Failed,
    Progress,
    event_adapter,
)
from .execution import ExecutionLimits, ExecutionReport, Terminal
from .question_context import ContextClarification, QuestionContext, reconfirm_changed_context
from .question_failures import question_failure
from .question_idempotency import existing_submission, question_fingerprint
from .recorded_context import (
    RecordedContext,
    context_snapshot_current,
    prepare_recorded_context,
    recorded_context_current,
)
from .request_limits import EXECUTION_TIMEOUT_SECONDS, TRANSPORT_TIMEOUT_SECONDS
from .search_policy import plan_search
from .settings import Settings

RECORD_SECONDS = 5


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
        context: QuestionContext | None = None,
        context_guard: Callable[[], Awaitable[bool]] | None = None,
    ) -> ExecutionReport: ...


@dataclass
class RecordedQuestion:
    request_id: UUID
    conversation_id: UUID
    key: UUID = field(repr=False)
    settings: Settings = field(repr=False)
    authorization: SecretStr = field(repr=False)
    sequence: EventSequence = field(init=False, repr=False)
    terminal: Terminal | None = field(default=None, init=False, repr=False)
    context: RecordedContext | None = field(default=None, init=False, repr=False)
    last_phase: int = field(default=-1, init=False)
    replayed: bool = field(default=False, init=False)
    running: bool = field(default=False, init=False)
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
            clock = (await connection.execute(text("SELECT clock_timestamp()"))).scalar_one()
            fingerprint = question_fingerprint(question, clock)
            existing = await existing_submission(
                connection, self.conversation_id, self.key, fingerprint
            )
            if existing is not None:
                self.request_id, self.terminal = existing
                self.sequence = EventSequence(self.request_id)
                self.replayed = True
                self.running = self.terminal is None
                self.finished = True  # This request owns no execution or cleanup write.
            else:
                clock = await begin_question_run(
                    connection,
                    self.conversation_id,
                    self.request_id,
                    question,
                    key=self.key,
                    fingerprint=fingerprint,
                    clock=clock,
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

    async def complete(self, terminal: Terminal) -> Terminal:
        if self.finished:
            if self.terminal is None:
                raise RecordProtocolError
            return self.terminal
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
            if (
                isinstance(terminal, Completed)
                and self.context is not None
                and not await context_snapshot_current(connection, self.context)
            ):
                terminal = reconfirm_changed_context(terminal)
                self.terminal = terminal
            try:
                await finish_question_run(
                    connection, self.conversation_id, self.request_id, terminal
                )
            except ValueError as error:
                if str(error) == "stored_run_not_found":
                    raise PublicHTTPError(404, "not_found") from None
                raise PublicHTTPError(409, "state_conflict") from None
        self.finished = True
        return terminal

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
    key: UUID | None,
    question: QuestionRequest,
    settings: Settings,
) -> AsyncIterator[RecordedQuestion | None]:
    if conversation_id is None:
        yield None
        return
    if key is None:
        raise PublicHTTPError(422, "invalid_request")
    record = RecordedQuestion(
        request_id, conversation_id, key, settings, SecretStr(authorization or "")
    )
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
    if record.replayed:
        if record.running or record.terminal is None:
            raise PublicHTTPError(409, "request_in_progress")
        # SSE replay is a new one-event stream. Its answer/request identity remains unchanged.
        terminal = record.terminal
        if on_event is not None:
            terminal = terminal.model_copy(update={"sequence": 1})
            on_event(terminal)
        return terminal
    if not record.started or record.reference_clock is None:
        raise RecordProtocolError

    def observe(event: Event) -> None:
        record.observe(event)
        # Terminal publication waits for durable commit. Progress remains synchronous/nonblocking.
        if isinstance(event, Progress) and on_event is not None:
            on_event(event)

    try:
        prepared = None
        if record.settings.ai_mode == "live":
            prepared = await prepare_recorded_context(
                record.settings,
                record.authorization,
                record.conversation_id,
                record.request_id,
                question,
                now=record.reference_clock,
            )
            record.context = prepared

        async def guard() -> bool:
            assert prepared is not None
            return await recorded_context_current(prepared, record.settings, record.authorization)

        seconds = min(
            EXECUTION_TIMEOUT_SECONDS,
            TRANSPORT_TIMEOUT_SECONDS - (time.monotonic() - record.entered) - RECORD_SECONDS,
        )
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
                context=prepared.plan if prepared is not None else None,
                context_guard=guard if prepared is not None else None,
            )
        if not isinstance(report, ExecutionReport):
            raise RecordProtocolError
        terminal = record.terminal or report.terminal
    except ContextClarification as error:
        observe(
            Progress(request_id=record.request_id, sequence=1, event="progress", phase="accepted")
        )
        terminal = Completed(
            request_id=record.request_id,
            sequence=2,
            event="completed",
            answer=NeedsClarification(
                request_id=record.request_id,
                as_of=plan_search(question, now=record.reference_clock).as_of,
                status="needs_clarification",
                questions=(error.question,),
            ),
        )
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
    terminal = await record.complete(terminal)
    if on_event is not None:
        on_event(terminal)
    return terminal
