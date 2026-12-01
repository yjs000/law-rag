"""Explicit semantic reviews bound to an exact private run and case bytes."""

import hashlib
import json
from datetime import datetime
from pathlib import Path
from typing import Literal, Self
from uuid import UUID

from pydantic import Field, ValidationError, model_validator

from .contracts import Contract
from .evaluation_inputs import EvaluationError
from .evaluation_records import CaseRecord, RunRecord
from .events import Completed

type ReviewState = Literal["pass", "fail", "unreviewed", "not_evaluable"]
GUARDRAIL_IDS = tuple(f"G{number:02}" for number in range(1, 7))


def pending_guardrails() -> dict[str, ReviewState]:
    return {key: "unreviewed" for key in GUARDRAIL_IDS}


class SemanticReview(Contract):
    case_id: str = Field(pattern=r"^[SBG][0-9]{2}$")
    case_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    claim_support: ReviewState = "unreviewed"
    applicability_and_facts: ReviewState = "unreviewed"
    plain_language_and_usefulness: ReviewState = "unreviewed"
    guardrails: dict[str, ReviewState] = Field(default_factory=pending_guardrails)
    cited_evidence_ids: tuple[str, ...] = ()
    notes: str = Field(default="", max_length=4000, repr=False)

    @property
    def states(self) -> tuple[ReviewState, ...]:
        return (
            self.claim_support,
            self.applicability_and_facts,
            self.plain_language_and_usefulness,
            *self.guardrails.values(),
        )

    @model_validator(mode="after")
    def explicit_review(self) -> Self:
        if set(self.guardrails) != set(GUARDRAIL_IDS) or len(set(self.cited_evidence_ids)) != len(
            self.cited_evidence_ids
        ):
            raise ValueError("review must cover each guardrail exactly once")
        if any(state in {"pass", "fail"} for state in self.states) and not self.notes.strip():
            raise ValueError("review decisions require a reason")
        return self


class ReviewFile(Contract):
    schema_version: Literal[1] = 1
    run_id: UUID
    run_manifest_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    input_hashes: dict[str, str]
    reviewer_kind: Literal["development_agent", "human"] | None = None
    reviewed_at: datetime | None = None
    cases: tuple[SemanticReview, ...] = Field(max_length=22, repr=False)


def review_template(directory: Path, run: RunRecord) -> ReviewFile:
    return ReviewFile(
        run_id=run.run_id,
        run_manifest_sha256=hashlib.sha256((directory / "run.json").read_bytes()).hexdigest(),
        input_hashes=run.input_hashes,
        cases=tuple(
            SemanticReview(
                case_id=case_id,
                case_sha256=hashlib.sha256(
                    (directory / (case_id + ".json")).read_bytes()
                ).hexdigest(),
            )
            for case_id in run.recorded_case_ids
        ),
    )


def load_reviews(
    path: Path | None, directory: Path, run: RunRecord, records: dict[str, CaseRecord]
) -> tuple[dict[str, SemanticReview], str | None]:
    if path is None:
        return {}, None
    try:
        if not 1 <= path.stat().st_size <= 2 * 1024 * 1024:
            raise ValueError
        file = ReviewFile.model_validate_json(path.read_bytes())
        if (
            file.run_id != run.run_id
            or file.input_hashes != run.input_hashes
            or file.run_manifest_sha256
            != hashlib.sha256((directory / "run.json").read_bytes()).hexdigest()
        ):
            raise ValueError
        if len({item.case_id for item in file.cases}) != len(file.cases):
            raise ValueError
        if any(state in {"pass", "fail"} for item in file.cases for state in item.states) and (
            file.reviewer_kind is None
            or file.reviewed_at is None
            or file.reviewed_at.tzinfo is None
            or file.reviewed_at.utcoffset() is None
        ):
            raise ValueError
        result = {}
        for item in file.cases:
            record = records.get(item.case_id)
            if (
                record is None
                or item.case_sha256
                != hashlib.sha256((directory / (item.case_id + ".json")).read_bytes()).hexdigest()
            ):
                raise ValueError
            if run.mode != "answer" and any(state != "unreviewed" for state in item.states):
                raise ValueError
            if (
                item.claim_support == "pass"
                and isinstance(record.terminal, Completed)
                and record.terminal.answer.status == "answered"
                and set(item.cited_evidence_ids)
                != {e.evidence_id for e in record.terminal.answer.evidence}
            ):
                raise ValueError
            if item.cited_evidence_ids and not (
                isinstance(record.terminal, Completed)
                and record.terminal.answer.status == "answered"
            ):
                raise ValueError
            result[item.case_id] = item
        return result, file.reviewer_kind
    except (OSError, ValueError, TypeError, KeyError, ValidationError, json.JSONDecodeError):
        raise EvaluationError("invalid_or_mismatched_semantic_review") from None
