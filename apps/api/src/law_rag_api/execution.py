"""Request-local execution budgets and one terminal event, without HTTP transport."""

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, ValidationError

from .answering import AnswerDraft, GenerationResult, GraphError, ValidationDecision
from .citations import CitationError
from .contracts import Contract, QuestionRequest
from .events import Cancelled, Completed, Event, EventSequence, Failed, FailureCode, Progress
from .evidence_pack import EvidencePack, EvidencePackError
from .nvidia_generation import GenerationError
from .rag_graph import Plan, RAGWorkflow, RunResult, Validate
from .request_limits import EXECUTION_TIMEOUT_SECONDS
from .retrieval import RetrievalError
from .search_policy import SearchConditions

type SearchCall = Callable[[SearchConditions, float], Awaitable[EvidencePack]]
type GenerateCall = Callable[[QuestionRequest, EvidencePack, float], Awaitable[GenerationResult]]
type Terminal = Annotated[Completed | Failed | Cancelled, Field(discriminator="event")]
type Phase = Literal["accepted", "retrieving", "generating", "validating"]


@dataclass(frozen=True)
class ExecutionLimits:
    total_seconds: float = EXECUTION_TIMEOUT_SECONDS
    max_model_calls: int = 2

    def __post_init__(self) -> None:
        if (
            type(self.total_seconds) not in {int, float}
            or not math.isfinite(self.total_seconds)
            or not 0 < self.total_seconds <= EXECUTION_TIMEOUT_SECONDS
            or type(self.max_model_calls) is not int
            or not 0 <= self.max_model_calls <= 2
        ):
            raise ValueError("invalid_execution_limits")


class ExecutionReport(Contract):
    terminal: Terminal = Field(repr=False)
    model_calls: int | None = Field(ge=0, strict=True)
    reserved_calls: int = Field(ge=0, le=2, strict=True)
    phases: tuple[Phase, ...]
    elapsed_ms: float = Field(ge=0, allow_inf_nan=False)
    terminal_delivered: bool


class _BudgetExceeded(Exception):
    pass


class _ConsumerClosed(Exception):
    pass


class _UserCancelled(Exception):
    pass


def _failure_code(error: Exception) -> FailureCode:
    if isinstance(error, _BudgetExceeded):
        return "budget_exceeded"
    if isinstance(error, TimeoutError):
        return "timeout"
    if isinstance(error, (EvidencePackError, ValidationError)):
        return "invalid_response"
    if isinstance(error, CitationError):
        if str(error) == "citation_sources_not_ready":
            return "corpus_not_ready"
        return "timeout" if str(error) == "citation_timeout" else "upstream_unavailable"
    if isinstance(error, (RetrievalError, GenerationError)):
        if "authentication_failed" in error.code or "access_denied" in error.code:
            return "provider_access_denied"
        if "rate_limited" in error.code:
            return "rate_limited"
        if "timeout" in error.code:
            return "timeout"
        if "budget_exceeded" in error.code:
            return "budget_exceeded"
        if error.code.startswith("invalid_") or "rejected" in error.code:
            return "invalid_response"
        return "upstream_unavailable"
    if isinstance(error, GraphError):
        return "corpus_not_ready" if str(error) == "corpus_not_ready" else "invalid_response"
    return "internal_error"


async def execute(
    request_id: UUID,
    question: QuestionRequest,
    *,
    now: datetime,
    search: SearchCall,
    generate: GenerateCall,
    validate: Validate,
    planner: Plan | None = None,
    limits: ExecutionLimits | None = None,
    cancel: asyncio.Event | None = None,
    on_event: Callable[[Event], None] | None = None,
) -> ExecutionReport:
    """Callbacks must be synchronous/nonblocking; raw states are never emitted.

    search/generate receive the remaining deadline and must use the bounded
    adapters (one query embedding / one generation). No automatic retries occur.
    Caller task cancellation propagates after recording its terminal event.
    """
    limits = limits or ExecutionLimits()
    started = time.monotonic()
    deadline = started + limits.total_seconds
    sequence = EventSequence(request_id)
    terminal: Completed | Failed | Cancelled | None = None
    delivered = True
    phases: list[Phase] = []
    reserved, actual_calls = 0, 0
    unknown_calls = False

    def publish(event: Event) -> None:
        nonlocal terminal, delivered
        sequence.accept(event)
        if not isinstance(event, Progress):
            terminal = event
        try:
            if on_event is not None:
                on_event(event)
        except Exception:
            if terminal is not None:
                delivered = False  # The committed terminal is never replaced.
            else:
                raise _ConsumerClosed from None

    def checkpoint() -> float:
        if cancel is not None and cancel.is_set():
            raise _UserCancelled
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return remaining

    def phase(value: Phase) -> None:
        checkpoint()
        phases.append(value)
        publish(
            Progress(
                request_id=request_id,
                sequence=sequence.last_sequence + 1,
                event="progress",
                phase=value,
            )
        )

    def reserve() -> None:
        nonlocal reserved
        checkpoint()
        if reserved >= limits.max_model_calls:
            raise _BudgetExceeded
        # Reserve a conservative one-call slot before entering a model-capable
        # stage, even when that stage later reports no remote request was needed.
        reserved += 1

    def record(count: int | None) -> None:
        nonlocal actual_calls, unknown_calls
        if count is None:
            unknown_calls = True
        elif type(count) is not int or not 0 <= count <= 1:
            unknown_calls = True
            raise _BudgetExceeded
        else:
            actual_calls += count

    async def bounded_search(conditions: SearchConditions) -> EvidencePack:
        reserve()
        phase("retrieving")
        remaining = checkpoint()
        try:
            pack = await search(conditions, remaining)
        except RetrievalError as error:
            record(error.model_calls)
            raise
        except BaseException:
            record(None)
            raise
        record(pack.model_calls)
        checkpoint()
        return pack

    async def bounded_generate(value: QuestionRequest, pack: EvidencePack) -> GenerationResult:
        reserve()
        phase("generating")
        remaining = checkpoint()
        try:
            result = await generate(value, pack, remaining)
        except GenerationError as error:
            record(error.attempts)
            raise
        except BaseException:
            record(None)
            raise
        record(result.attempts)
        checkpoint()
        return result

    async def verify(
        request: UUID, conditions: SearchConditions, pack: EvidencePack, draft: AnswerDraft
    ) -> ValidationDecision:
        phase("validating")
        decision = await validate(request, conditions, pack, draft)
        checkpoint()
        return decision

    workflow = RAGWorkflow(
        search=bounded_search, generate=bounded_generate, validate=verify, planner=planner
    )
    task: asyncio.Task[RunResult] | None = None
    watcher: asyncio.Task[bool] | None = None

    async def stop() -> None:
        if task is not None:
            if not task.done():
                task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    def cancelled(reason: Literal["user_cancelled", "client_disconnected"]) -> None:
        publish(
            Cancelled(
                request_id=request_id,
                sequence=sequence.last_sequence + 1,
                event="cancelled",
                reason=reason,
            )
        )

    try:
        async with asyncio.timeout(max(0, deadline - time.monotonic())):
            phase("accepted")
            task = asyncio.create_task(workflow.run(request_id, question, now=now))
            if cancel is not None:
                watcher = asyncio.create_task(cancel.wait())
                done, _ = await asyncio.wait((task, watcher), return_when=asyncio.FIRST_COMPLETED)
                if watcher in done:
                    raise _UserCancelled
            result = await task
            checkpoint()
            if result.answer is None:
                raise GraphError("validation_rejected")
            publish(
                Completed(
                    request_id=request_id,
                    sequence=sequence.last_sequence + 1,
                    event="completed",
                    answer=result.answer,
                )
            )
    except _UserCancelled:
        await stop()
        cancelled("user_cancelled")
    except _ConsumerClosed:
        await stop()
        cancelled("client_disconnected")
    except asyncio.CancelledError:
        await stop()
        if terminal is None:
            cancelled("client_disconnected")
        raise
    except Exception as error:
        await stop()
        if terminal is None:
            publish(
                Failed(
                    request_id=request_id,
                    sequence=sequence.last_sequence + 1,
                    event="failed",
                    code=_failure_code(error),
                    retry_after_seconds=(
                        max(
                            1,
                            math.ceil((error.retry_not_before - datetime.now(UTC)).total_seconds()),
                        )
                        if isinstance(error, (RetrievalError, GenerationError))
                        and _failure_code(error) == "rate_limited"
                        and error.retry_not_before is not None
                        else None
                    ),
                )
            )
    finally:
        if watcher is not None:
            watcher.cancel()
            try:
                await watcher
            except asyncio.CancelledError:
                pass
    sequence.finish()
    assert terminal is not None
    return ExecutionReport(
        terminal=terminal,
        model_calls=None if unknown_calls else actual_calls,
        reserved_calls=reserved,
        phases=tuple(phases),
        elapsed_ms=(time.monotonic() - started) * 1000,
        terminal_delivered=delivered,
    )
