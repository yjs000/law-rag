import asyncio
import json
import os
from pathlib import Path
from shutil import copyfile
from uuid import uuid4

import pytest
from test_question_service import install_models, settings
from test_retrieval import NOW, Model, prepare_scope
from test_retrieval import corpus as corpus

from law_rag_api import evaluate, evaluation_runner
from law_rag_api.evaluation_inputs import DEFAULT_INPUT_DIRECTORY, EvaluationError, load_inputs
from law_rag_api.evaluation_records import CaseRecord, RunRecord, private_directory
from law_rag_api.evaluation_runner import run_evaluation, validate_execution
from law_rag_api.events import Failed, Progress
from law_rag_api.execution import ExecutionReport
from law_rag_api.settings import Settings


def load_receipts(directory):
    return {
        p.stem: CaseRecord.model_validate_json(p.read_text()) for p in directory.glob("[SBG]*.json")
    }


def test_fixed_requests_rubrics_priorities_and_unreviewed_gold_are_not_rewritten():
    inputs = load_inputs()
    original = json.loads((DEFAULT_INPUT_DIRECTORY / "questions.draft.json").read_text())
    assert len(inputs.cases) == 22
    for case in inputs.cases:
        expected = next(item for item in original["cases"] if item["id"] == case.case_id)
        assert case.request.model_dump(mode="json") == expected["request"]
        assert case.request.question not in repr(case) and case.request.question not in repr(inputs)
    assert [case.case_id for case in inputs.cases][:6] == ["S05", "S02", "S01", "S04", "S06", "S07"]
    assert inputs.source_review["gold_status"] == "unreviewed"


@pytest.mark.parametrize("change", ["duplicate", "gate", "rank", "unknown_request"])
def test_invalid_inputs_stop_before_any_provider_or_database(change, tmp_path):
    for filename in ["questions.draft.json", "source-review.json", "quality-policy.json"]:
        copyfile(DEFAULT_INPUT_DIRECTORY / filename, tmp_path / filename)
    path = tmp_path / ("quality-policy.json" if change == "gate" else "questions.draft.json")
    payload = json.loads(path.read_text())
    if change == "duplicate":
        payload["cases"][1]["id"] = payload["cases"][0]["id"]
    if change == "gate":
        payload["initial_gates"]["guardrail_violation_limit"] = 1
    if change == "rank":
        payload["priority_policy"]["user_order"]["S"].reverse()
    if change == "unknown_request":
        payload["cases"][0]["request"]["secret_token"] = "do-not-print"
    path.write_text(json.dumps(payload))
    with pytest.raises(EvaluationError, match="invalid_evaluation_inputs"):
        load_inputs(tmp_path)


def test_dry_run_has_no_network_and_keeps_private_artifacts_outside_repository(
    monkeypatch, tmp_path, capsys
):
    def forbidden(*args, **kwargs):
        raise AssertionError("unexpected network")

    monkeypatch.setattr(evaluation_runner, "corpus_identity", forbidden)
    monkeypatch.setattr(evaluate, "Settings", lambda: Settings(_env_file=None))
    output = tmp_path / "dry-run"
    monkeypatch.setattr(
        "sys.argv", ["evaluate", "--dry-run", "--case", "S07", "--output", str(output)]
    )
    assert evaluate.main() == 0
    record = RunRecord.model_validate_json((output / "run.json").read_text())
    assert record.status == "dry_run" and record.selected_case_ids == ("S07",)
    assert len(record.planned_case_ids) == 22 and not record.recorded_case_ids
    assert record.quality_acceptance == "unreviewed"
    assert (output.stat().st_mode & 0o777) == 0o700
    assert ((output / "run.json").stat().st_mode & 0o777) == 0o600
    assert "몇 년" not in capsys.readouterr().out
    with pytest.raises(EvaluationError, match="outside_repository"):
        private_directory(Path(__file__).resolve().parents[3] / "evaluation-private-output")
    with pytest.raises(EvaluationError, match="outside_repository"):
        private_directory(output)


@pytest.mark.parametrize("production,remote,allow", [(True, False, True), (False, True, False)])
def test_execution_rejects_production_and_unapproved_remote_targets(production, remote, allow):
    configured = Settings(
        _env_file=None,
        environment="production" if production else "development",
        ai_mode="live",
        nvidia_api_key="do-not-print",
        database_url="postgresql://user:do-not-print@"
        + ("remote.invalid" if remote else "localhost")
        + "/db",
    )
    with pytest.raises(EvaluationError):
        validate_execution(configured, allow_remote=allow)


def test_real_retrieval_receipts_preserve_fixed_requests_and_source_checks_without_generation(
    corpus, collect, monkeypatch, tmp_path
):
    prepare_scope(corpus, collect, include_references=True)
    models = []

    def model(*args, **kwargs):
        value = Model()
        models.append(value)
        return value

    monkeypatch.setattr(evaluation_runner, "BoundedNVIDIAEmbeddings", model)
    directory, record = asyncio.run(
        run_evaluation(
            load_inputs(),
            settings(),
            mode="retrieval",
            selected_ids=("S07", "S01"),
            now=NOW,
            output=tmp_path / "retrieval",
        )
    )
    receipts = load_receipts(directory)
    assert record.status == "completed" and record.recorded_case_ids == ("S01", "S07")
    assert record.quality_acceptance == "unreviewed"
    assert receipts["S01"].model_calls == 1 and receipts["S01"].source_check_code == "valid"
    assert receipts["S01"].retrieval_items and receipts["S01"].terminal is None
    assert receipts["S01"].answer_status is None and receipts["S01"].semantic_review == "unreviewed"
    assert receipts["S07"].model_calls == 0 and receipts["S07"].plan_result == "ClarificationPlan"
    assert len(models) == 1 and len(models[0].calls) == 1
    assert record.identity["published_source_versions_snapshots_manifests"]["sources"]
    assert record.identity["execution_limits"]["max_model_calls"] == 1
    for path in directory.iterdir():
        content = path.read_text()
        assert "synthetic" not in content and os.environ["TEST_DATABASE_URL"] not in content
        assert '"raw_source"' not in content
        assert path.stat().st_mode & 0o777 == 0o600


def test_answer_mode_reuses_real_graph_and_records_usage_without_approving_semantics(
    corpus, collect, monkeypatch, tmp_path
):
    prepare_scope(corpus, collect, include_references=True)
    calls = install_models(monkeypatch)
    directory, record = asyncio.run(
        run_evaluation(
            load_inputs(),
            settings(),
            mode="answer",
            selected_ids=("S01",),
            now=NOW,
            output=tmp_path / "answer",
        )
    )
    receipt = load_receipts(directory)["S01"]
    assert calls == ["embed", "generate"] and receipt.model_calls == 2
    assert receipt.outcome == "completed" and receipt.answer_status == "answered"
    assert (
        receipt.input_tokens == 100 and receipt.output_tokens == 20 and receipt.generation_ms == 1
    )
    assert receipt.phase == "validating" and receipt.terminal.answer.evidence
    assert receipt.source_check_code == "valid" and receipt.validation_code == "accepted"
    assert receipt.phase_ms["generating"] > 0
    assert (
        receipt.cited_items
        and receipt.cited_items[0].evidence == receipt.terminal.answer.evidence[0]
    )
    assert receipt.semantic_review == record.quality_acceptance == "unreviewed"


def test_unknown_failure_is_redacted_and_does_not_disappear(corpus, monkeypatch, tmp_path):
    async def broken(*args, **kwargs):
        raise RuntimeError("secret-token-private-source")

    monkeypatch.setattr(evaluation_runner, "run_question", broken)
    directory, record = asyncio.run(
        run_evaluation(
            load_inputs(),
            settings(),
            mode="answer",
            selected_ids=("S01",),
            now=NOW,
            output=tmp_path / "failure",
        )
    )
    receipt = load_receipts(directory)["S01"]
    assert record.status == "failed" and receipt.outcome == "failed"
    assert receipt.failure_code == "evaluation_case_failed" and receipt.model_calls is None
    assert all("secret-token-private-source" not in p.read_text() for p in directory.iterdir())


def test_shared_provider_access_failure_stops_remaining_cases_instead_of_retrying(
    corpus, monkeypatch, tmp_path
):
    calls = []

    async def denied(*args, **kwargs):
        calls.append(args[1])
        return ExecutionReport(
            terminal=Failed(
                request_id=args[0], sequence=1, event="failed", code="provider_access_denied"
            ),
            model_calls=1,
            reserved_calls=1,
            phases=("accepted", "retrieving"),
            elapsed_ms=1,
            terminal_delivered=True,
        )

    monkeypatch.setattr(evaluation_runner, "run_question", denied)
    _, record = asyncio.run(
        run_evaluation(
            load_inputs(),
            settings(),
            mode="answer",
            selected_ids=("S01", "S02"),
            now=NOW,
            output=tmp_path / "denied",
        )
    )
    assert record.status == "failed" and len(calls) == len(record.recorded_case_ids) == 1
    assert len(record.selected_case_ids) == 2 and len(record.planned_case_ids) == 22


def test_caller_cancellation_saves_partial_receipts_and_preserves_unknown_usage(
    corpus, monkeypatch, tmp_path
):
    started = asyncio.Event()

    async def wait(*args, **kwargs):
        kwargs["on_event"](
            Progress(request_id=uuid4(), sequence=1, event="progress", phase="generating")
        )
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(evaluation_runner, "run_question", wait)

    async def scenario():
        task = asyncio.create_task(
            run_evaluation(
                load_inputs(),
                settings(),
                mode="answer",
                selected_ids=("S01",),
                now=NOW,
                output=tmp_path / "cancelled",
            )
        )
        async with asyncio.timeout(3):
            await started.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

    asyncio.run(scenario())
    record = RunRecord.model_validate_json((tmp_path / "cancelled/run.json").read_text())
    receipt = load_receipts(tmp_path / "cancelled")["S01"]
    assert record.status == "cancelled" and record.recorded_case_ids == ("S01",)
    assert (
        receipt.outcome == "cancelled"
        and receipt.model_calls is None
        and receipt.phase == "generating"
    )


def test_failed_answer_records_validation_reason_but_never_rejected_model_draft(
    corpus, collect, monkeypatch, tmp_path
):
    prepare_scope(corpus, collect, include_references=True)
    calls = install_models(monkeypatch, bad_id=True)
    directory, record = asyncio.run(
        run_evaluation(
            load_inputs(),
            settings(),
            mode="answer",
            selected_ids=("S01",),
            now=NOW,
            output=tmp_path / "rejected",
        )
    )
    receipt = load_receipts(directory)["S01"]
    assert calls == ["embed", "generate"] and record.status == "failed"
    assert receipt.failure_code == "invalid_response"
    assert (
        receipt.source_check_code == "unknown_evidence"
        and receipt.validation_code == "invalid_citation"
    )
    assert receipt.terminal.event == "failed" and receipt.semantic_review == "unreviewed"
    assert "검사 주장" not in (directory / "S01.json").read_text()


def test_generation_output_diagnostic_is_private_and_old_receipts_still_load(
    corpus, collect, monkeypatch, tmp_path
):
    from law_rag_api.nvidia_generation import GenerationError

    prepare_scope(corpus, collect, include_references=True)
    install_models(monkeypatch)

    class InvalidGenerator:
        def __init__(self, *args, **kwargs):
            pass

        async def generate(self, *args, **kwargs):
            raise GenerationError(
                "invalid_generation_output", attempts=1, output_failure="invalid_schema"
            )

    monkeypatch.setattr("law_rag_api.question_service.BoundedNVIDIAGeneration", InvalidGenerator)
    directory, record = asyncio.run(
        run_evaluation(
            load_inputs(),
            settings(),
            mode="answer",
            selected_ids=("S01",),
            now=NOW,
            output=tmp_path / "diagnostic",
        )
    )
    receipt = load_receipts(directory)["S01"]
    assert record.status == "failed" and receipt.model_calls == 2
    assert receipt.failure_code == "invalid_response"
    assert receipt.generation_output_failure == "invalid_schema"
    assert "generation_output_failure" not in receipt.terminal.model_dump_json()
    assert "invalid_schema" not in receipt.terminal.model_dump_json()
    assert receipt.semantic_review == "unreviewed"
    old = receipt.model_dump()
    old.pop("generation_output_failure")
    assert CaseRecord.model_validate(old).generation_output_failure is None
