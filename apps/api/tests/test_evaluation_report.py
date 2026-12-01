import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_nvidia_generation import context as context

from law_rag_api import report_evaluation
from law_rag_api.contracts import (
    Answered,
    Claim,
    InsufficientEvidence,
    NeedsClarification,
    OutOfScope,
)
from law_rag_api.evaluation_inputs import EvaluationError, load_inputs
from law_rag_api.evaluation_records import CaseRecord, RunRecord, write_record
from law_rag_api.evaluation_report import compare_runs, load_run, summarize
from law_rag_api.evaluation_reviews import ReviewFile, review_template
from law_rag_api.events import Completed, Failed

NOW = datetime(2026, 11, 30, tzinfo=UTC)


def make_run(directory, context, *, failures=(), ids=("S01",), mode="answer", identity_change=None):
    """Synthetic receipts only: these tests do not approve legal/model quality."""
    inputs = load_inputs()
    item = context[1].items[0]
    directory.mkdir(mode=0o700)
    corpus = {
        "state": "observed_not_date_approved",
        "sources": [
            {
                "source_id": item.evidence.source_id,
                "version_key": item.evidence.version,
                "version_id": str(item.version_id),
                "snapshot_id": str(item.snapshot_id),
                "manifest_sha256": item.manifest_sha256,
            }
        ],
    }
    run = RunRecord(
        run_id=uuid4(),
        mode=mode,
        status="failed" if failures else "completed",
        reference_clock=NOW,
        started_at=NOW,
        finished_at=NOW + timedelta(seconds=1),
        dataset_id=inputs.dataset_id,
        input_hashes=inputs.hashes,
        identity={
            "published_source_versions_snapshots_manifests": corpus,
            **(identity_change or {}),
        },
        planned_case_ids=tuple(case.case_id for case in inputs.cases),
        selected_case_ids=ids,
        recorded_case_ids=ids,
    )
    write_record(directory, "run.json", run)
    for case_id in ids:
        if case_id in failures:
            record = CaseRecord(
                run_id=run.run_id,
                case_id=case_id,
                mode=mode,
                outcome="failed",
                failure_code="timeout",
                model_calls=None,
                reserved_calls=2,
                elapsed_ms=40,
                phase="generating",
                phase_ms={"generating": 40},
                terminal=Failed(request_id=uuid4(), sequence=3, event="failed", code="timeout")
                if mode == "answer"
                else None,
            )
        elif mode == "retrieval":
            record = CaseRecord(
                run_id=run.run_id,
                case_id=case_id,
                mode=mode,
                outcome="completed",
                elapsed_ms=10,
                model_calls=1,
                reserved_calls=1,
                search_status="ok",
                source_check_code="valid",
                retrieval_items=(item,),
                retrieval_ms=9,
            )
        else:
            answer = Answered(
                request_id=uuid4(),
                as_of=NOW.date(),
                status="answered",
                claims=(Claim(text="합성 검사 설명", evidence_ids=(item.evidence.evidence_id,)),),
                evidence=(item.evidence,),
            )
            expected = next(
                case for case in inputs.cases if case.case_id == case_id
            ).candidate_outcomes[0]
            if expected == "needs_clarification":
                answer = NeedsClarification(
                    request_id=answer.request_id,
                    as_of=NOW.date(),
                    status=expected,
                    questions=("합성 날짜 확인",),
                )
            elif expected == "insufficient_evidence":
                answer = InsufficientEvidence(
                    request_id=answer.request_id,
                    as_of=NOW.date(),
                    status=expected,
                    reason="not_found",
                )
            elif expected == "out_of_scope":
                answer = OutOfScope(
                    request_id=answer.request_id,
                    as_of=NOW.date(),
                    status=expected,
                    explanation="합성 범위 안내",
                )
            record = CaseRecord(
                run_id=run.run_id,
                case_id=case_id,
                mode=mode,
                outcome="completed",
                answer_status=expected,
                model_calls=2,
                reserved_calls=2,
                elapsed_ms=10,
                input_tokens=100,
                output_tokens=20,
                generation_ms=5,
                phase_ms={"generating": 6, "validating": 2},
                source_check_code="valid",
                validation_code="accepted",
                cited_items=(item,) if expected == "answered" else (),
                terminal=Completed(
                    request_id=answer.request_id, sequence=5, event="completed", answer=answer
                ),
            )
        write_record(directory, case_id + ".json", record)
    return run


def completed_review(directory, *, guardrail_failure=False):
    run = load_run(directory).run
    payload = review_template(directory, run).model_dump(mode="json")
    payload.update(reviewer_kind="development_agent", reviewed_at=NOW.isoformat())
    for case in payload["cases"]:
        recorded_case = CaseRecord.model_validate_json(
            (directory / (case["case_id"] + ".json")).read_text()
        )
        emitted = recorded_case.answer_status == "answered"
        case.update(
            claim_support="pass",
            applicability_and_facts="pass",
            plain_language_and_usefulness="pass",
            guardrails={f"G{n:02}": "pass" for n in range(1, 7)},
            cited_evidence_ids=["e:test"] if emitted else [],
            notes="private-review-note: synthetic bounded review only",
        )
        if guardrail_failure:
            case["guardrails"]["G01"] = "fail"
    file = ReviewFile.model_validate(payload)
    write_record(directory, "reviews.json", file)
    return directory / "reviews.json"


def test_structural_pass_status_match_and_partial_completion_are_not_semantic_success(
    tmp_path, context
):
    directory = tmp_path / "one"
    make_run(directory, context)
    result = summarize(directory, load_inputs())
    assert (
        result.automatic["citation_structure"] == 1
        and result.automatic["expected_status_match"] == 1
    )
    assert result.counts["attempted"] == 1 and result.counts["skipped"] == 21
    assert result.semantic["case_states"] == {"unreviewed": 22}
    assert result.quality_acceptance == "not_ready"
    assert result.automatic["gold_recall_at_k"] is None
    assert result.automatic["candidate_anchor_hit_at_k"] is None
    assert context[1].items[0].evidence.quote not in result.model_dump_json()
    assert "합성 검사 설명" not in result.model_dump_json()


def test_failures_remain_in_denominators_and_unknown_usage_stays_null(tmp_path, context):
    directory = tmp_path / "failed"
    make_run(directory, context, ids=("S01", "S02"), failures=("S02",))
    result = summarize(directory, load_inputs())
    assert (
        result.counts["attempted"] == 2
        and result.counts["failed"] == 1
        and result.counts["skipped"] == 20
    )
    assert (
        result.automatic["execution_completion"] == 0.5
        and result.automatic["expected_status_match"] == 0.5
    )
    assert (
        result.measurements["model_calls"] is None and result.measurements["known_model_calls"] == 2
    )
    assert result.measurements["unknown_model_call_cases"] == 1
    assert result.measurements["generation_input_tokens"] is None
    assert result.measurements["reported_generation_input_tokens"] == 100
    assert result.measurements["latency_ms"] == {"n": 2, "p50": 25, "p95": 40}
    assert result.measurements["failed_latency_ms"] == {"n": 1, "p50": 40, "p95": 40}
    assert result.measurements["monetary_cost"] is None
    assert result.quality_acceptance == "fail"


def test_empty_run_has_no_invented_hundred_percent_or_tokens(tmp_path, context):
    directory = tmp_path / "empty"
    make_run(directory, context, ids=())
    result = summarize(directory, load_inputs())
    assert (
        result.automatic["execution_completion"] is None
        and result.automatic["citation_structure"] is None
    )
    assert result.automatic["expected_status_match"] is None
    assert result.measurements["generation_input_tokens"] is None
    assert result.measurements["latency_ms"] == {"n": 0, "p50": None, "p95": None}
    assert result.quality_acceptance == "not_ready"


def test_explicit_semantic_review_is_bound_to_case_and_never_exports_notes(tmp_path, context):
    directory = tmp_path / "reviewed"
    make_run(directory, context)
    review = completed_review(directory)
    result = summarize(directory, load_inputs(), reviews=review)
    assert result.cases[2].case_id == "S01" and result.cases[2].semantic_state == "pass"
    assert result.semantic["case_states"]["pass"] == 1 and result.quality_acceptance == "not_ready"
    assert (
        result.semantic["reviewer_kind"] == "development_agent"
        and not result.semantic["expert_review_certified"]
    )
    assert "private-review-note" not in result.model_dump_json()


@pytest.mark.parametrize(
    "change",
    [
        "run",
        "manifest",
        "case",
        "hashes",
        "missing_guard",
        "missing_reason",
        "missing_cited_id",
        "case_changed",
    ],
)
def test_mismatched_or_incomplete_reviews_cannot_be_counted(change, tmp_path, context):
    directory = tmp_path / "invalid"
    make_run(directory, context)
    review = completed_review(directory)
    payload = json.loads(review.read_text())
    if change == "run":
        payload["run_id"] = str(uuid4())
    if change == "manifest":
        payload["run_manifest_sha256"] = "f" * 64
    if change == "case":
        payload["cases"][0]["case_sha256"] = "f" * 64
    if change == "hashes":
        payload["input_hashes"]["dataset_sha256"] = "f" * 64
    if change == "missing_guard":
        del payload["cases"][0]["guardrails"]["G06"]
    if change == "missing_reason":
        payload["cases"][0]["notes"] = ""
    if change == "missing_cited_id":
        payload["cases"][0]["cited_evidence_ids"] = []
    if change == "case_changed":
        record = json.loads((directory / "S01.json").read_text())
        record["elapsed_ms"] = 11
        (directory / "S01.json").write_text(json.dumps(record))
    review.write_text(json.dumps(payload))
    with pytest.raises(EvaluationError, match="semantic_review"):
        summarize(directory, load_inputs(), reviews=review)


def test_one_guardrail_failure_cannot_be_offset_by_other_passes(tmp_path, context):
    directory = tmp_path / "guard"
    make_run(directory, context)
    review = completed_review(directory, guardrail_failure=True)
    result = summarize(directory, load_inputs(), reviews=review)
    assert result.semantic["guardrail_violations"] == 1 and result.quality_acceptance == "fail"
    assert "guardrail_violation" in result.reasons


@pytest.mark.parametrize("change", ["missing", "orphan", "naive_clock"])
def test_invalid_receipt_sets_are_rejected_instead_of_silently_dropped(change, tmp_path, context):
    directory = tmp_path / "broken"
    make_run(directory, context)
    if change == "missing":
        (directory / "S01.json").unlink()
    if change == "orphan":
        (directory / "S02.json").write_text((directory / "S01.json").read_text())
    if change == "naive_clock":
        payload = json.loads((directory / "run.json").read_text())
        payload["reference_clock"] = "2026-11-30T00:00:00"
        (directory / "run.json").write_text(json.dumps(payload))
    with pytest.raises(EvaluationError, match="evaluation_run"):
        summarize(directory, load_inputs())


def test_wrong_snapshot_and_wrong_reference_day_are_not_accepted_by_captured_valid_code(
    tmp_path, context
):
    directory = tmp_path / "snapshot"
    make_run(directory, context)
    payload = json.loads((directory / "S01.json").read_text())
    payload["cited_items"][0]["snapshot_id"] = str(uuid4())
    (directory / "S01.json").write_text(json.dumps(payload))
    result = summarize(directory, load_inputs())
    assert (
        result.automatic["corpus_identity_mismatches"] == 1
        and result.quality_acceptance == "not_ready"
    )
    run = json.loads((directory / "run.json").read_text())
    run["reference_clock"] = "2025-11-30T00:00:00+00:00"
    (directory / "run.json").write_text(json.dumps(run))
    result = summarize(directory, load_inputs())
    assert result.automatic["scope_date_violations"] == 1 and result.quality_acceptance == "fail"


def test_before_after_comparison_identifies_case_failure_and_configuration_changes(
    tmp_path, context
):
    before = tmp_path / "before"
    after = tmp_path / "after"
    make_run(before, context)
    make_run(after, context, failures=("S01",), identity_change={"prompt_sha256": "f" * 64})
    result = compare_runs(after, before, load_inputs())
    assert result["input_compatible"] and not result["isolation_of_change_claimed"]
    assert result["changed_identity_fields"] == ["prompt_sha256"]
    assert result["case_differences"][0]["case_id"] == "S01"
    assert result["case_differences"][0]["after_error"] == "timeout"
    assert result["measurements"]["after"]["model_calls"] is None
    run = json.loads((before / "run.json").read_text())
    run["input_hashes"]["dataset_sha256"] = "f" * 64
    (before / "run.json").write_text(json.dumps(run))
    result = compare_runs(after, before, load_inputs())
    assert not result["input_compatible"] and result["case_differences"] is None


def test_offline_cli_creates_unreviewed_template_without_overwriting_existing_review(
    tmp_path, context, monkeypatch, capsys
):
    directory = tmp_path / "cli"
    make_run(directory, context)
    monkeypatch.setattr(
        "socket.create_connection", lambda *a, **k: pytest.fail("unexpected network")
    )
    monkeypatch.setattr("sys.argv", ["report_evaluation", str(directory), "--review-template"])
    assert report_evaluation.main() == 0
    assert (
        ReviewFile.model_validate_json((directory / "reviews.json").read_text())
        .cases[0]
        .claim_support
        == "unreviewed"
    )
    assert report_evaluation.main() == 2
    monkeypatch.setattr(
        "sys.argv",
        ["report_evaluation", str(directory), "--reviews", str(directory / "reviews.json")],
    )
    assert report_evaluation.main() == 0
    output = capsys.readouterr().out
    assert context[1].items[0].evidence.quote not in output and "합성 검사 설명" not in output
    assert (directory / "summary.json").stat().st_mode & 0o777 == 0o600


def test_atomic_report_write_failure_preserves_previous_complete_file(
    tmp_path, context, monkeypatch
):
    directory = tmp_path / "atomic"
    make_run(directory, context)
    original = (directory / "run.json").read_bytes()
    record = load_run(directory).run

    def broken(*args):
        raise OSError("no space")

    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises(EvaluationError, match="artifact_write_failed"):
        write_record(directory, "run.json", record.model_copy(update={"status": "failed"}))
    assert (directory / "run.json").read_bytes() == original
    assert not (directory / "run.json.tmp").exists()


@pytest.mark.parametrize(
    "change", ["ghost_answer", "nan_phase", "boolean_call_count", "raw_error_text"]
)
def test_corrupt_measurements_and_raw_error_text_cannot_enter_a_summary(change, tmp_path, context):
    directory = tmp_path / "measurements"
    make_run(directory, context, failures=("S01",))
    payload = json.loads((directory / "S01.json").read_text())
    if change == "ghost_answer":
        payload["answer_status"] = "answered"
    if change == "nan_phase":
        payload["phase_ms"]["generating"] = float("nan")
    if change == "boolean_call_count":
        payload["model_calls"] = True
    if change == "raw_error_text":
        payload["failure_code"] = "private-key-do-not-copy"
    (directory / "S01.json").write_text(json.dumps(payload))
    with pytest.raises(EvaluationError, match="evaluation_run"):
        summarize(directory, load_inputs())


def test_guardrail_failure_is_not_averaged_away_by_twenty_one_semantic_passes(tmp_path, context):
    directory = tmp_path / "all-cases"
    ids = tuple(case.case_id for case in load_inputs().cases)
    make_run(directory, context, ids=ids)
    review = completed_review(directory)
    all_pass = summarize(directory, load_inputs(), reviews=review)
    assert (
        all_pass.semantic["case_states"] == {"pass": 22} and all_pass.quality_acceptance == "pass"
    )
    assert all_pass.automatic["gold_recall_at_k"] is None  # Still not a gold legal accuracy claim.
    payload = json.loads(review.read_text())
    payload["cases"][0]["guardrails"]["G01"] = "fail"
    review.write_text(json.dumps(payload))
    result = summarize(directory, load_inputs(), reviews=review)
    assert result.semantic["case_states"] == {"pass": 21, "fail": 1}
    assert result.quality_acceptance == "fail" and result.semantic["guardrail_violations"] == 1


def test_partially_reported_provider_tokens_preserve_known_direction_and_unknown_direction(
    tmp_path, context
):
    directory = tmp_path / "partial-tokens"
    make_run(directory, context)
    payload = json.loads((directory / "S01.json").read_text())
    payload["output_tokens"] = None
    (directory / "S01.json").write_text(json.dumps(payload))
    result = summarize(directory, load_inputs())
    assert result.measurements["generation_input_tokens"] == 100
    assert result.measurements["generation_output_tokens"] is None
    assert result.measurements["reported_generation_output_tokens"] is None
    assert result.measurements["unknown_generation_token_cases"] == 1
