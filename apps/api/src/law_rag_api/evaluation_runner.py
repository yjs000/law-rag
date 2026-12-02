"""Explicit local evaluation, reusing production retrieval/answer boundaries.

Receipts are private and remain unreviewed. No automatic judge, source update,
remote upload, retry, or change to a user's request is performed.
"""

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

from langsmith import tracing_context
from sqlalchemy.engine import make_url

from .answering import GenerationOutputFailure
from .citations import verify_evidence
from .corpus_reference import collected_reference_day
from .evaluation_inputs import EvaluationCase, EvaluationError, EvaluationInputs
from .evaluation_records import (
    CaseRecord,
    EvaluationMode,
    RunRecord,
    code_identity,
    corpus_identity,
    private_directory,
    write_record,
)
from .events import Completed, Event, Failed, Progress
from .evidence_pack import EvidencePack, PackedEvidence, evidence_from_hit
from .execution import ExecutionLimits
from .nvidia_embeddings import BASE_URL, BoundedNVIDIAEmbeddings
from .nvidia_generation import GENERATION_MODEL
from .provider_budget import open_provider_budget
from .question_admission import QUESTION_START_INTERVAL_SECONDS, QuestionAdmissionError
from .question_service import run_question
from .reference_retrieval import REFERENCE_SOURCE_KEYS
from .retrieval import RetrievalError, retrieve_published
from .search_policy import SearchConditions, plan_search
from .settings import Settings
from .vector_store import EMBEDDING_MODEL


def validate_execution(settings: Settings, *, allow_remote: bool) -> None:
    if settings.environment == "production" or settings.vercel_env in {"production", "preview"}:
        raise EvaluationError("evaluation_requires_isolated_development")
    if (
        settings.ai_mode != "live"
        or settings.database_url is None
        or settings.nvidia_api_key is None
        or not settings.nvidia_api_key.get_secret_value().strip()
    ):
        raise EvaluationError("evaluation_live_provider_and_database_required")
    if (
        settings.nvidia_base_url.rstrip("/") != BASE_URL
        or settings.nvidia_embedding_model != EMBEDDING_MODEL
        or settings.nvidia_generation_model != GENERATION_MODEL
    ):
        raise EvaluationError("evaluation_provider_configuration_not_supported")
    url = make_url(settings.database_url.get_secret_value())
    if url.host not in {"localhost", "127.0.0.1", "::1"} and not allow_remote:
        raise EvaluationError("remote_evaluation_requires_allow_remote")


async def _retrieval_case(
    case: EvaluationCase,
    inputs: EvaluationInputs,
    settings: Settings,
    now: datetime,
    on_phase: Callable[[str], None],
) -> dict[str, Any]:
    from dataclasses import replace

    plan = plan_search(case.request, now=now)
    if not isinstance(plan, SearchConditions):
        return {
            "outcome": "completed",
            "plan_result": type(plan).__name__,
            "search_status": "not_run",
        }
    plan = replace(plan, reference_source_keys=REFERENCE_SOURCE_KEYS)
    if settings.database_url is None:
        raise EvaluationError("evaluation_database_required")
    if plan.date_basis == "current_date":
        day = await collected_reference_day(
            settings.database_url, today=now.astimezone(ZoneInfo("Asia/Seoul")).date()
        )
        if day is None:
            return {
                "outcome": "not_ready",
                "search_status": "not_ready",
                "failure_code": "corpus_not_ready",
                "model_calls": 0,
            }
        plan = plan_search(case.request, now=now, collected_on=day)
        assert isinstance(plan, SearchConditions)
        plan = replace(plan, reference_source_keys=REFERENCE_SOURCE_KEYS)
    async with open_provider_budget(settings.database_url, rpm=settings.nvidia_rpm) as admission:
        embedder = BoundedNVIDIAEmbeddings(settings, admission, max_attempts=1)
        result = await retrieve_published(
            plan, database_url=settings.database_url, embedder=embedder, k=inputs.policy["k"]
        )
    if result.status != "ok":
        return {
            "outcome": "not_ready" if result.status == "not_ready" else "completed",
            "search_status": result.status,
            "failure_code": result.reason,
            "model_calls": result.model_calls,
            "reserved_calls": 1,
            "retrieval_ms": result.elapsed_ms,
        }
    items = tuple(evidence_from_hit(hit, plan) for hit in result.hits)
    pack = EvidencePack(
        as_of=plan.as_of,
        status="ready",
        reason=None,
        items=items,
        omitted_chunks=0,
        model_calls=result.model_calls,
        retrieval_ms=result.elapsed_ms,
    )
    on_phase("validating")
    checked = await verify_evidence(
        plan,
        pack,
        {item.evidence.evidence_id for item in items},
        database_url=settings.database_url,
    )
    return {
        "outcome": "completed" if checked.code == "valid" else "failed",
        "search_status": result.status,
        "source_check_code": checked.code,
        "failure_code": None if checked.code == "valid" else "invalid_provenance",
        "retrieval_items": items,
        "model_calls": result.model_calls,
        "reserved_calls": 1,
        "retrieval_ms": result.elapsed_ms,
    }


async def run_evaluation(
    inputs: EvaluationInputs,
    settings: Settings,
    *,
    mode: EvaluationMode,
    selected_ids: tuple[str, ...] = (),
    now: datetime,
    output: Path | None = None,
    dry_run: bool = False,
    allow_remote: bool = False,
    on_case: Callable[[CaseRecord], None] | None = None,
) -> tuple[Path, RunRecord]:
    if now.tzinfo is None or now.utcoffset() is None or mode not in {"retrieval", "answer"}:
        raise EvaluationError("invalid_evaluation_configuration")
    with tracing_context(enabled=False):
        identifiers = {case.case_id for case in inputs.cases}
        if len(set(selected_ids)) != len(selected_ids) or not set(selected_ids) <= identifiers:
            raise EvaluationError("invalid_evaluation_case_selection")
        if not dry_run:
            validate_execution(settings, allow_remote=allow_remote)
        cases = tuple(
            case for case in inputs.cases if not selected_ids or case.case_id in selected_ids
        )
        directory = private_directory(output)
        record = RunRecord(
            run_id=uuid4(),
            mode=mode,
            status="dry_run" if dry_run else "running",
            reference_clock=now,
            started_at=datetime.now(UTC),
            dataset_id=inputs.dataset_id,
            input_hashes=inputs.hashes,
            identity=code_identity(inputs, settings, mode),
            planned_case_ids=tuple(case.case_id for case in inputs.cases),
            selected_case_ids=tuple(case.case_id for case in cases),
        )
        write_record(directory, "run.json", record)
        if dry_run:
            return directory, record
        completed: list[str] = []
        status = "completed"
        try:
            identity = record.identity | {
                "published_source_versions_snapshots_manifests": await corpus_identity(settings)
            }
            if settings.database_url is not None:
                day = await collected_reference_day(
                    settings.database_url, today=now.astimezone(ZoneInfo("Asia/Seoul")).date()
                )
                identity["collected_reference_day"] = day.isoformat() if day else None
            record = record.model_copy(update={"identity": identity})
            if identity["published_source_versions_snapshots_manifests"]["state"] == "unavailable":
                raise EvaluationError("evaluation_corpus_unavailable")
            for index, case in enumerate(cases):
                if index and mode == "answer":
                    # Pace new questions rather than retrying a rejected request.
                    # No DB connection is held, and case latency excludes this delay.
                    await asyncio.sleep(
                        max(QUESTION_START_INTERVAL_SECONDS, 120 / settings.nvidia_rpm)
                    )
                started = time.monotonic()
                phase = "accepted"
                phase_started = started
                durations: dict[str, float] = {}
                validation: dict[str, object] = {}
                usage: dict[str, int | float | None] = {}
                diagnostics: dict[str, GenerationOutputFailure] = {}

                def generation_failure(
                    value: GenerationOutputFailure,
                    target: dict[str, GenerationOutputFailure] = diagnostics,
                ) -> None:
                    target["generation_output_failure"] = value

                def set_phase(value: str, target: dict[str, float] = durations) -> None:
                    nonlocal phase, phase_started
                    stamp = time.monotonic()
                    target[phase] = target.get(phase, 0) + (stamp - phase_started) * 1000
                    phase, phase_started = value, stamp

                def progress(event: Event) -> None:
                    if isinstance(event, Progress):
                        set_phase(event.phase)

                def validated(
                    source_code: str,
                    decision_code: str,
                    items: tuple[PackedEvidence, ...],
                    target: dict[str, object] = validation,
                ) -> None:
                    target.update(
                        source_check_code=source_code,
                        validation_code=decision_code,
                        cited_items=items,
                    )

                def generation_usage(
                    input_tokens: int | None,
                    output_tokens: int | None,
                    elapsed_ms: float,
                    target: dict[str, int | float | None] = usage,
                ) -> None:
                    target.update(
                        input_tokens=input_tokens,
                        output_tokens=output_tokens,
                        generation_ms=elapsed_ms,
                    )

                values: dict[str, Any]
                try:
                    if mode == "retrieval":
                        set_phase("retrieving")
                        async with asyncio.timeout(ExecutionLimits().total_seconds):
                            values = await _retrieval_case(case, inputs, settings, now, set_phase)
                    else:
                        async with asyncio.timeout(ExecutionLimits().total_seconds):
                            result = await run_question(
                                uuid4(),
                                case.request,
                                settings,
                                now=now,
                                on_event=progress,
                                on_generation_usage=generation_usage,
                                on_generation_failure=generation_failure,
                                on_validation=validated,
                            )
                        terminal = result.terminal
                        values = {
                            "outcome": "completed"
                            if isinstance(terminal, Completed)
                            else ("not_ready" if terminal.code == "corpus_not_ready" else "failed")
                            if isinstance(terminal, Failed)
                            else "cancelled",
                            "model_calls": result.model_calls,
                            "reserved_calls": result.reserved_calls,
                            "terminal": terminal,
                            "answer_status": terminal.answer.status
                            if isinstance(terminal, Completed)
                            else None,
                            "failure_code": terminal.code if isinstance(terminal, Failed) else None,
                            **usage,
                            **validation,
                        }
                except asyncio.CancelledError:
                    set_phase(phase)
                    receipt = CaseRecord(
                        phase_ms=durations,
                        run_id=record.run_id,
                        case_id=case.case_id,
                        mode=mode,
                        outcome="cancelled",
                        phase=phase,
                        model_calls=None,
                        reserved_calls=1 if mode == "retrieval" else None,
                        elapsed_ms=(time.monotonic() - started) * 1000,
                    )
                    write_record(directory, case.case_id + ".json", receipt)
                    completed.append(case.case_id)
                    status = "cancelled"
                    raise
                except QuestionAdmissionError as error:
                    values = {
                        "outcome": "not_ready" if error.code == "corpus_not_ready" else "failed",
                        "failure_code": error.code,
                        "model_calls": 0,
                    }
                except RetrievalError as error:
                    values = {
                        "outcome": "failed",
                        "failure_code": error.code,
                        "model_calls": error.model_calls,
                        "reserved_calls": 1,
                    }
                except TimeoutError:
                    values = {
                        "outcome": "failed",
                        "failure_code": "timeout",
                        "model_calls": None,
                        "reserved_calls": 1 if mode == "retrieval" else None,
                    }
                except Exception:
                    # Never serialize provider/DB exceptions, validation input or secrets.
                    values = {
                        "outcome": "failed",
                        "failure_code": "evaluation_case_failed",
                        "model_calls": None,
                        "reserved_calls": 1 if mode == "retrieval" else None,
                    }
                set_phase(phase)
                receipt = CaseRecord(
                    phase_ms=durations,
                    run_id=record.run_id,
                    case_id=case.case_id,
                    mode=mode,
                    phase=phase,
                    elapsed_ms=(time.monotonic() - started) * 1000,
                    **values,
                    generation_output_failure=diagnostics.get("generation_output_failure"),
                )
                write_record(directory, case.case_id + ".json", receipt)
                completed.append(case.case_id)
                record = record.model_copy(update={"recorded_case_ids": tuple(completed)})
                write_record(directory, "run.json", record)
                if on_case is not None:
                    on_case(receipt)
                if receipt.outcome in {"failed", "not_ready", "cancelled"}:
                    status = "failed"
                if receipt.failure_code in {
                    "provider_access_denied",
                    "query_provider_access_denied",
                    "rate_limited",
                    "query_provider_rate_limited",
                }:
                    break  # Shared access/cooldown failures are not retried through other cases.
        except asyncio.CancelledError:
            status = "cancelled"
            raise
        except BaseException:
            status = "failed"
            raise
        finally:
            record = record.model_copy(
                update={
                    "status": status,
                    "finished_at": datetime.now(UTC),
                    "recorded_case_ids": tuple(completed),
                }
            )
            write_record(directory, "run.json", record)
        return directory, record
