"""Assemble the bounded real adapters; separate from HTTP and model prompts."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from .answer_gate import decide_answer
from .answering import (
    AnswerDraft,
    GenerationOutputFailure,
    GenerationResult,
    GraphError,
    ValidationDecision,
)
from .citations import verify_citations
from .contracts import QuestionRequest
from .corpus_reference import collected_reference_day
from .events import Completed, Event, Failed, Progress
from .evidence_pack import EvidencePack, PackedEvidence, pack_evidence
from .execution import ExecutionLimits, ExecutionReport, execute
from .nvidia_embeddings import BoundedNVIDIAEmbeddings
from .nvidia_generation import BoundedNVIDIAGeneration, GenerationError
from .provider_budget import open_provider_budget
from .question_admission import question_slot
from .question_context import QuestionContext, reconfirm_changed_context
from .reference_retrieval import REFERENCE_SOURCE_KEYS
from .request_limits import GENERATION_TIMEOUT_SECONDS, VALIDATION_RESERVE_SECONDS
from .retrieval import retrieve_published
from .search_policy import SearchConditions, SearchPlan, plan_search
from .settings import Settings


class QuestionServiceError(Exception):
    pass


async def run_question(
    request_id: UUID,
    question: QuestionRequest,
    settings: Settings,
    *,
    now: datetime | None = None,
    limits: ExecutionLimits | None = None,
    cancel: asyncio.Event | None = None,
    on_event: Callable[[Event], None] | None = None,
    context: QuestionContext | None = None,
    context_guard: Callable[[], Awaitable[bool]] | None = None,
    on_generation_usage: Callable[[int | None, int | None, float], None] | None = None,
    on_generation_failure: Callable[[GenerationOutputFailure], None] | None = None,
    on_validation: Callable[[str, str, tuple[PackedEvidence, ...]], None] | None = None,
) -> ExecutionReport:
    if settings.ai_mode != "live":
        raise QuestionServiceError("ai_disabled")
    if context is not None:
        if context.original_question != question or context_guard is None:
            raise QuestionServiceError("invalid_question_context")
        question = context.effective_question
    database_url = settings.database_url
    if database_url is None:
        raise QuestionServiceError("question_service_not_configured")
    async with (
        question_slot(database_url, request_id, rpm=settings.nvidia_rpm),
        open_provider_budget(database_url, rpm=settings.nvidia_rpm) as admission,
    ):
        embedder = BoundedNVIDIAEmbeddings(settings, admission, max_attempts=1)
        generator = BoundedNVIDIAGeneration(settings, admission)

        async def planner(value: QuestionRequest, clock: datetime) -> SearchPlan:
            selected = plan_search(value, now=clock)
            if not isinstance(selected, SearchConditions) or selected.date_basis != "current_date":
                return selected
            day = await collected_reference_day(
                database_url, today=clock.astimezone(ZoneInfo("Asia/Seoul")).date()
            )
            if day is None:
                raise GraphError("corpus_not_ready")
            return plan_search(value, now=clock, collected_on=day)

        async def search(conditions: SearchConditions, seconds: float) -> EvidencePack:
            conditions = replace(
                conditions,
                reference_source_keys=REFERENCE_SOURCE_KEYS,
                query=context.retrieval_query if context is not None else conditions.query,
            )
            result = await retrieve_published(
                conditions,
                database_url=database_url,
                embedder=embedder,
                timeout_seconds=min(20, seconds),
            )
            return pack_evidence(result, conditions)

        async def generate(
            value: QuestionRequest, pack: EvidencePack, seconds: float
        ) -> GenerationResult:
            if seconds <= VALIDATION_RESERVE_SECONDS:
                raise GenerationError("generation_timeout")
            try:
                result = await generator.generate(
                    value,
                    pack,
                    total_seconds=min(
                        GENERATION_TIMEOUT_SECONDS, seconds - VALIDATION_RESERVE_SECONDS
                    ),
                    **({"context": context.packet} if context is not None else {}),
                )
            except GenerationError as error:
                if error.output_failure is not None and on_generation_failure is not None:
                    on_generation_failure(error.output_failure)
                raise
            if on_generation_usage is not None:
                on_generation_usage(result.input_tokens, result.output_tokens, result.elapsed_ms)
            return result

        async def validate(
            request: UUID, conditions: SearchConditions, pack: EvidencePack, draft: AnswerDraft
        ) -> ValidationDecision:
            conditions = replace(conditions, reference_source_keys=REFERENCE_SOURCE_KEYS)
            citations = await verify_citations(conditions, pack, draft, database_url=database_url)
            decision = decide_answer(
                request,
                conditions,
                pack,
                draft,
                citations,
                confirmed_fact_keys=context.confirmed_fact_keys
                if context is not None
                else frozenset(),
            )
            if on_validation is not None:
                on_validation(citations.code, decision.code, citations.evidence)
            return decision

        def publish_progress(event: Event) -> None:
            if isinstance(event, Progress) and on_event is not None:
                on_event(event)

        report = await execute(
            request_id,
            question,
            now=now or datetime.now(UTC),
            search=search,
            generate=generate,
            validate=validate,
            planner=planner,
            limits=limits,
            cancel=cancel,
            on_event=publish_progress if context is not None else on_event,
        )
        if context is not None:
            terminal = report.terminal
            if isinstance(terminal, Completed):
                assert context_guard is not None
                try:
                    current = await context_guard()
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    terminal = Failed(
                        request_id=request_id,
                        sequence=terminal.sequence,
                        event="failed",
                        code="timeout"
                        if isinstance(error, TimeoutError)
                        else "upstream_unavailable",
                    )
                    current = True
                if not current:
                    assert isinstance(terminal, Completed)
                    terminal = reconfirm_changed_context(terminal)
            if on_event is not None:
                on_event(terminal)
            report = report.model_copy(update={"terminal": terminal})
        return report
