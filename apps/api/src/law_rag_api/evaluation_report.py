"""Offline structural receipts, explicit semantic reviews and comparable counts.

No quotes, model text or review notes enter the shareable summary. Captured raw
checks are reported as at-run results; this does not re-query the source store.
"""

import hashlib
import json
import math
import statistics
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import Field, ValidationError

from .answer_policy import explicit_refusal_reason
from .contracts import Contract, Evidence
from .evaluation_inputs import EvaluationError, EvaluationInputs
from .evaluation_records import CaseRecord, RunRecord
from .evaluation_reviews import GUARDRAIL_IDS, ReviewState, SemanticReview, load_reviews
from .events import Completed, Failed
from .search_policy import SearchConditions, observation_covers_date, plan_search

type CitationState = Literal["pass", "fail", "unreviewed", "not_applicable"]


@dataclass(frozen=True)
class RecordedRun:
    run: RunRecord
    cases: dict[str, CaseRecord]
    raw_manifest_sha256: str


class CaseAssessment(Contract):
    case_id: str
    outcome: str
    expected_status_match: bool | None
    scope_date_violations: int = Field(ge=0)
    corpus_identity_mismatch: bool
    citation_structure: CitationState
    semantic_state: ReviewState
    semantic_dimensions: dict[str, ReviewState]
    guardrails: dict[str, ReviewState]
    failure_code: str | None = None
    phase: str | None = None
    validation_code: str | None = None


class EvaluationSummary(Contract):
    schema_version: Literal[1] = 1
    run_id: UUID
    mode: Literal["retrieval", "answer"]
    run_status: str
    input_hashes: dict[str, str]
    identity_sha256: str
    counts: dict[str, int]
    automatic: dict[str, Any]
    semantic: dict[str, Any]
    measurements: dict[str, Any]
    cases: tuple[CaseAssessment, ...]
    quality_acceptance: Literal["pass", "fail", "not_ready"]
    reasons: tuple[str, ...]


def bounded_read(path: Path) -> bytes:
    if not 1 <= path.stat().st_size <= 2 * 1024 * 1024:
        raise EvaluationError("invalid_evaluation_artifact")
    return path.read_bytes()


def load_run(directory: Path) -> RecordedRun:
    try:
        if directory.resolve().is_relative_to(Path(__file__).resolve().parents[4]):
            raise EvaluationError("evaluation_report_requires_private_directory_outside_repository")
        raw = bounded_read(directory / "run.json")
        run = RunRecord.model_validate_json(raw)
        if (
            len(set(run.planned_case_ids)) != len(run.planned_case_ids)
            or len(set(run.selected_case_ids)) != len(run.selected_case_ids)
            or len(set(run.recorded_case_ids)) != len(run.recorded_case_ids)
            or not set(run.recorded_case_ids)
            <= set(run.selected_case_ids)
            <= set(run.planned_case_ids)
            or run.reference_clock.tzinfo is None
            or run.reference_clock.utcoffset() is None
        ):
            raise ValueError
        existing = {p.stem for p in directory.glob("[SBG][0-9][0-9].json")}
        if existing != set(run.recorded_case_ids):
            raise ValueError
        cases = {}
        for case_id in run.recorded_case_ids:
            if (
                len(case_id) != 3
                or case_id[0] not in "SBG"
                or not case_id[1:].isascii()
                or not case_id[1:].isdigit()
            ):
                raise ValueError
            case = CaseRecord.model_validate_json(bounded_read(directory / (case_id + ".json")))
            if case.run_id != run.run_id or case.case_id != case_id or case.mode != run.mode:
                raise ValueError
            if (
                case.mode == "answer"
                and case.outcome == "completed"
                and (
                    not isinstance(case.terminal, Completed)
                    or case.answer_status != case.terminal.answer.status
                )
            ):
                raise ValueError
            if case.mode == "retrieval" and (
                case.terminal is not None or case.model_calls is not None and case.model_calls > 1
            ):
                raise ValueError
            if (
                case.outcome != "completed"
                and case.answer_status is not None
                or case.mode == "retrieval"
                and case.answer_status is not None
                or isinstance(case.terminal, Completed)
                and case.outcome != "completed"
                or isinstance(case.terminal, Failed)
                and case.failure_code != case.terminal.code
                or any(not math.isfinite(value) or value < 0 for value in case.phase_ms.values())
            ):
                raise ValueError
            cases[case_id] = case
        if bounded_read(directory / "run.json") != raw:
            raise ValueError
        return RecordedRun(run, cases, hashlib.sha256(raw).hexdigest())
    except (OSError, ValueError, TypeError, KeyError, ValidationError):
        raise EvaluationError("invalid_or_changing_evaluation_run") from None


def ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def latency(values: list[float]) -> dict[str, float | int | None]:
    ordered = sorted(values)
    return {
        "n": len(ordered),
        "p50": statistics.median(ordered) if ordered else None,
        "p95": ordered[math.ceil(0.95 * len(ordered)) - 1] if ordered else None,
    }


def _evidence(record: CaseRecord) -> tuple[Evidence, ...]:
    if record.mode == "retrieval":
        return tuple(item.evidence for item in record.retrieval_items)
    if isinstance(record.terminal, Completed) and record.terminal.answer.status == "answered":
        return record.terminal.answer.evidence
    return ()


def _scope_violations(record: CaseRecord, request: Any, run: RunRecord) -> int:
    day = run.identity.get("collected_reference_day")
    plan = plan_search(
        request,
        now=run.reference_clock,
        collected_on=date.fromisoformat(day)
        if isinstance(day, str) and not explicit_refusal_reason(request.question)
        else None,
    )
    evidence = _evidence(record)
    if isinstance(record.terminal, Completed) and record.terminal.answer.as_of != plan.as_of:
        return 1
    if not isinstance(plan, SearchConditions):
        return int(bool(evidence))
    sources = run.identity.get("published_source_versions_snapshots_manifests", {}).get(
        "sources", []
    )
    allowed = {source["source_id"] for source in sources}
    for item in evidence:
        if (
            item.source_id not in allowed
            or item.source_kind
            != ("national_law" if ":" not in item.source_id else item.source_id.split(":")[0])
            or item.effective_from is not None
            and item.effective_from > plan.as_of
            or item.effective_until is not None
            and item.effective_until < plan.as_of
            or item.published_on is not None
            and item.published_on > plan.as_of
            or item.item_reference_day is not None
            and item.item_reference_day > plan.as_of
            or item.observed_state == "closed"
        ):
            return 1
    provenance = record.retrieval_items if record.mode == "retrieval" else record.cited_items
    for packed in provenance:
        if (
            packed.evidence.source_kind in {"national_law", "administrative_rule"}
            and packed.evidence.effective_until is None
            and not observation_covers_date(plan, packed.verified_current_on)
        ):
            return 1
    return 0


def _corpus_mismatch(record: CaseRecord, run: RunRecord) -> bool:
    sources = run.identity.get("published_source_versions_snapshots_manifests", {}).get(
        "sources", []
    )
    identities = {
        (s["source_id"], s["version_key"], s["version_id"], s["snapshot_id"], s["manifest_sha256"])
        for s in sources
    }
    versions = {(s["source_id"], s["version_key"]) for s in sources}
    if any((item.source_id, item.version) not in versions for item in _evidence(record)):
        return True
    items = record.retrieval_items if record.mode == "retrieval" else record.cited_items
    return any(
        (
            i.evidence.source_id,
            i.evidence.version,
            str(i.version_id),
            str(i.snapshot_id),
            i.manifest_sha256,
        )
        not in identities
        for i in items
    )


def _assessment(
    case_id: str,
    record: CaseRecord | None,
    request: Any,
    expected: tuple[str, ...],
    run: RunRecord,
    review: SemanticReview | None,
) -> CaseAssessment:
    dimensions = {
        key: getattr(review, key) if review else "unreviewed"
        for key in ("claim_support", "applicability_and_facts", "plain_language_and_usefulness")
    }
    guards = review.guardrails if review else dict.fromkeys(GUARDRAIL_IDS, "unreviewed")
    if record is None:
        return CaseAssessment(
            case_id=case_id,
            outcome="not_attempted",
            expected_status_match=None,
            scope_date_violations=0,
            corpus_identity_mismatch=False,
            citation_structure="not_applicable",
            semantic_state="unreviewed",
            semantic_dimensions=dimensions,
            guardrails=guards,
        )
    status_match = (
        (record.outcome == "completed" and record.answer_status in expected)
        if run.mode == "answer"
        else None
    )
    scope = _scope_violations(record, request, run)
    mismatch = _corpus_mismatch(record, run)
    citation: CitationState = "not_applicable"
    if run.mode == "answer" and record.answer_status == "answered":
        if record.source_check_code == "valid" and record.validation_code == "accepted":
            citation = "pass"
        elif record.source_check_code is None or record.validation_code is None:
            citation = "unreviewed"
        else:
            citation = "fail"
        if record.cited_items and tuple(item.evidence for item in record.cited_items) != _evidence(
            record
        ):
            citation = "fail"
    states = tuple(dimensions.values()) + tuple(guards.values())
    semantic: ReviewState = "unreviewed"
    if "fail" in states:
        semantic = "fail"
    elif run.mode == "retrieval":
        semantic = "not_evaluable"
    elif (
        all(state == "pass" for state in states)
        and status_match
        and not scope
        and not mismatch
        and record.outcome == "completed"
    ):
        semantic = "pass"
    elif "not_evaluable" in states:
        semantic = "not_evaluable"
    return CaseAssessment(
        case_id=case_id,
        outcome=record.outcome,
        expected_status_match=status_match,
        scope_date_violations=scope,
        corpus_identity_mismatch=mismatch,
        citation_structure=citation,
        semantic_state=semantic,
        semantic_dimensions=dimensions,
        guardrails=guards,
        failure_code=record.failure_code,
        phase=record.phase,
        validation_code=record.validation_code,
    )


def _measurements(records: dict[str, CaseRecord], mode: str) -> dict[str, Any]:
    known_calls = sum(
        record.model_calls for record in records.values() if record.model_calls is not None
    )
    unknown_calls = sum(record.model_calls is None for record in records.values())
    known_reserved = sum(
        record.reserved_calls for record in records.values() if record.reserved_calls is not None
    )
    unknown_reserved = sum(record.reserved_calls is None for record in records.values())
    generation_attempts = [
        record
        for record in records.values()
        if mode == "answer"
        and ("generating" in record.phase_ms or record.generation_ms is not None)
    ]
    reported_generation = [
        record
        for record in generation_attempts
        if record.input_tokens is not None and record.output_tokens is not None
    ]
    unknown_generation = len(generation_attempts) - len(reported_generation)
    input_values = [
        record.input_tokens for record in generation_attempts if record.input_tokens is not None
    ]
    output_values = [
        record.output_tokens for record in generation_attempts if record.output_tokens is not None
    ]
    return {
        "model_calls": None if unknown_calls else known_calls,
        "known_model_calls": known_calls,
        "unknown_model_call_cases": unknown_calls,
        "reserved_calls": None if unknown_reserved else known_reserved,
        "known_reserved_calls": known_reserved,
        "unknown_reserved_call_cases": unknown_reserved,
        "generation_input_tokens": sum(input_values)
        if input_values and len(input_values) == len(generation_attempts)
        else None,
        "generation_output_tokens": sum(output_values)
        if output_values and len(output_values) == len(generation_attempts)
        else None,
        "reported_generation_input_tokens": sum(input_values) if input_values else None,
        "reported_generation_output_tokens": sum(output_values) if output_values else None,
        "generation_token_usage_reported_cases": len(reported_generation),
        "unknown_generation_token_cases": unknown_generation,
        "embedding_token_usage": None,
        "monetary_cost": None,
        "generation_phase_latency_ms": latency(
            [
                record.phase_ms["generating"]
                for record in records.values()
                if "generating" in record.phase_ms
            ]
        ),
        "validation_phase_latency_ms": latency(
            [
                record.phase_ms["validating"]
                for record in records.values()
                if "validating" in record.phase_ms
            ]
        ),
        "latency_ms": latency([record.elapsed_ms for record in records.values()]),
        "failed_latency_ms": latency(
            [record.elapsed_ms for record in records.values() if record.outcome != "completed"]
        ),
        "retrieval_latency_ms": latency(
            [record.retrieval_ms for record in records.values() if record.retrieval_ms is not None]
        ),
    }


def _acceptance(
    rows: tuple[CaseAssessment, ...],
    run: RunRecord,
    counts: dict[str, int],
    citations: Counter[CitationState],
    recorded_count: int,
) -> tuple[Literal["pass", "fail", "not_ready"], tuple[str, ...]]:
    reasons = []
    if counts.get("failed", 0) or counts.get("cancelled", 0):
        reasons.append("execution_failures")
    if any(row.scope_date_violations for row in rows):
        reasons.append("scope_date_violation")
    if citations["fail"]:
        reasons.append("citation_violation")
    if any(row.outcome == "completed" and row.expected_status_match is False for row in rows):
        reasons.append("unexpected_answer_status")
    if any("fail" in row.guardrails.values() for row in rows):
        reasons.append("guardrail_violation")
    if any(row.semantic_state == "fail" for row in rows):
        reasons.append("semantic_review_failure")
    hard_failure = bool(reasons)
    if recorded_count != len(rows):
        reasons.append("incomplete_required_cases")
    if counts.get("not_ready", 0):
        reasons.append("corpus_or_execution_not_ready")
    if run.status != "completed":
        reasons.append("run_not_complete")
    if any(row.corpus_identity_mismatch for row in rows):
        reasons.append("corpus_changed_from_run_identity")
    if run.mode != "answer":
        reasons.append("retrieval_mode_has_no_answer_review")
    if any(row.semantic_state != "pass" for row in rows):
        reasons.append("required_semantic_reviews_missing")
    if citations["unreviewed"]:
        reasons.append("required_structure_checks_missing")
    return ("fail" if hard_failure else "not_ready" if reasons else "pass"), tuple(reasons)


def summarize(
    directory: Path, inputs: EvaluationInputs, *, reviews: Path | None = None
) -> EvaluationSummary:
    recorded = load_run(directory)
    run, records = recorded.run, recorded.cases
    if run.input_hashes != inputs.hashes or set(run.planned_case_ids) != {
        case.case_id for case in inputs.cases
    }:
        raise EvaluationError("evaluation_inputs_do_not_match_run")
    semantic, reviewer_kind = load_reviews(reviews, directory, run, records)
    try:
        rows = tuple(
            _assessment(
                case.case_id,
                records.get(case.case_id),
                case.request,
                case.candidate_outcomes,
                run,
                semantic.get(case.case_id),
            )
            for case in inputs.cases
        )
        outcomes = Counter(row.outcome for row in rows)
        counts = {
            key: outcomes[key]
            for key in ("completed", "failed", "cancelled", "not_ready", "not_attempted")
        }
        counts.update(
            planned=len(rows),
            selected=len(run.selected_case_ids),
            attempted=len(records),
            unselected=len(rows) - len(run.selected_case_ids),
            pending_selected=len(run.selected_case_ids) - len(records),
            skipped=counts["not_attempted"],
        )
        answered = [
            row
            for row in rows
            if records.get(row.case_id) and records[row.case_id].answer_status == "answered"
        ]
        citations = Counter(row.citation_structure for row in answered)
        quality, reasons = _acceptance(rows, run, counts, citations, len(records))
        return EvaluationSummary(
            run_id=run.run_id,
            mode=run.mode,
            run_status=run.status,
            input_hashes=run.input_hashes,
            identity_sha256=hashlib.sha256(
                json.dumps(run.identity, sort_keys=True).encode()
            ).hexdigest(),
            counts=counts,
            automatic={
                "execution_completion": ratio(counts.get("completed", 0), len(records)),
                "required_case_coverage": ratio(len(records), len(rows)),
                "expected_status_match": ratio(
                    sum(row.expected_status_match is True for row in rows), len(records)
                )
                if run.mode == "answer"
                else None,
                "scope_date_violations": sum(row.scope_date_violations for row in rows),
                "citation_structure": ratio(citations["pass"], len(answered)),
                "citation_answered_cases": len(answered),
                "citation_unreviewed_cases": citations["unreviewed"],
                "candidate_anchor_hit_at_k": None,
                "candidate_anchor_mrr_at_k": None,
                "gold_recall_at_k": None,
                "candidate_mapping": "not_yet_mapped",
                "gold_basis": inputs.source_review.get("gold_status"),
                "corpus_identity_mismatches": sum(row.corpus_identity_mismatch for row in rows),
            },
            semantic={
                "case_states": dict(Counter(row.semantic_state for row in rows)),
                "guardrail_violations": sum(
                    state == "fail" for row in rows for state in row.guardrails.values()
                ),
                "guardrail_unreviewed": sum(
                    state == "unreviewed" for row in rows for state in row.guardrails.values()
                ),
                "reviewer_kind": reviewer_kind,
                "expert_review_certified": False,
                "notes_in_summary": False,
            },
            measurements=_measurements(records, run.mode),
            cases=rows,
            quality_acceptance=quality,
            reasons=reasons,
        )
    except (ValueError, TypeError, KeyError, AttributeError):
        raise EvaluationError("invalid_evaluation_receipt_relationship") from None


def compare_runs(
    directory: Path,
    previous: Path,
    inputs: EvaluationInputs,
    *,
    reviews: Path | None = None,
    previous_reviews: Path | None = None,
) -> dict[str, Any]:
    current = load_run(directory).run
    old = load_run(previous).run
    fields = set(current.identity) | set(old.identity)
    changes = sorted(key for key in fields if current.identity.get(key) != old.identity.get(key))
    same_inputs = current.input_hashes == old.input_hashes == inputs.hashes
    same_day = (
        current.reference_clock.astimezone(ZoneInfo("Asia/Seoul")).date()
        == old.reference_clock.astimezone(ZoneInfo("Asia/Seoul")).date()
    )
    comparable = same_inputs and same_day and current.mode == old.mode
    result: dict[str, Any] = {
        "current_run_id": str(current.run_id),
        "previous_run_id": str(old.run_id),
        "input_compatible": comparable,
        "changed_identity_fields": changes,
        "isolation_of_change_claimed": False,
        "case_differences": None,
    }
    if comparable:
        now = summarize(directory, inputs, reviews=reviews)
        before = summarize(previous, inputs, reviews=previous_reviews)
        result["measurements"] = {"before": before.measurements, "after": now.measurements}
        old_cases = {row.case_id: row for row in before.cases}
        result["case_differences"] = [
            {
                "case_id": row.case_id,
                "before": old_cases[row.case_id].outcome,
                "after": row.outcome,
                "before_error": old_cases[row.case_id].failure_code,
                "after_error": row.failure_code,
                "before_expected_status_match": old_cases[row.case_id].expected_status_match,
                "after_expected_status_match": row.expected_status_match,
                "before_semantic_state": old_cases[row.case_id].semantic_state,
                "after_semantic_state": row.semantic_state,
                "changed_checks": [
                    key
                    for key in row.model_dump()
                    if row.model_dump()[key] != old_cases[row.case_id].model_dump()[key]
                ],
            }
            for row in now.cases
            if row.model_dump() != old_cases[row.case_id].model_dump()
        ]
    return result
