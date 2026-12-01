"""Bounded fixed evaluation inputs; source review is never promoted to gold."""

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError

from .contracts import Contract, QuestionRequest

DEFAULT_INPUT_DIRECTORY = Path(__file__).resolve().parents[2] / "evaluation"


class EvaluationError(ValueError):
    pass


class EvaluationCase(Contract):
    case_id: str
    request: QuestionRequest = Field(repr=False)
    candidate_outcomes: tuple[
        Literal["answered", "needs_clarification", "insufficient_evidence", "out_of_scope"], ...
    ]
    review_status: str


@dataclass(frozen=True)
class EvaluationInputs:
    dataset_id: str
    cases: tuple[EvaluationCase, ...] = field(repr=False)
    source_review: dict[str, Any] = field(repr=False)
    policy: dict[str, Any] = field(repr=False)
    hashes: dict[str, str]


def load_inputs(directory: Path = DEFAULT_INPUT_DIRECTORY) -> EvaluationInputs:
    try:
        values, hashes = {}, {}
        for name, filename in (
            ("dataset", "questions.draft.json"),
            ("source_review", "source-review.json"),
            ("policy", "quality-policy.json"),
        ):
            path = directory / filename
            if not 1 <= path.stat().st_size <= 2 * 1024 * 1024:
                raise ValueError
            raw = path.read_bytes()
            values[name] = json.loads(raw)
            hashes[name + "_sha256"] = hashlib.sha256(raw).hexdigest()
        dataset, review, policy = values["dataset"], values["source_review"], values["policy"]
        cases = tuple(
            EvaluationCase(
                case_id=item["id"],
                request=item["request"],
                candidate_outcomes=item["candidate_outcomes"],
                review_status=item["review_status"],
            )
            for item in dataset["cases"]
        )
        identifiers = {item.case_id for item in cases}
        proof_ids = {item["proof_id"] for item in review["proofs"]}
        if (
            any(value["schema_version"] != 1 for value in values.values())
            or len(cases) != 22
            or len(identifiers) != len(cases)
            or any(re.fullmatch(r"[SBG][0-9]{2}", item.case_id) is None for item in cases)
            or any(
                not item.candidate_outcomes
                or len(set(item.candidate_outcomes)) != len(item.candidate_outcomes)
                for item in cases
            )
            or set(policy["required_case_ids"]) != identifiers
            or len(policy["required_case_ids"]) != len(cases)
            or {item["case_id"] for item in review["case_reviews"]} != identifiers
            or len(review["case_reviews"]) != len(cases)
            or len(proof_ids) != len(review["proofs"])
            or any(not set(item["proof_ids"]) <= proof_ids for item in review["case_reviews"])
            or policy["dataset_id"] != dataset["dataset_id"]
            or policy["k"] != 6
            or policy["priority_policy_reference"] != "questions.draft.json#/priority_policy"
            or policy["guardrail_policy_reference"] != "questions.draft.json#/guardrail_policy"
            or dataset["priority_policy"]["group_order"] != [["S", "G"], ["B"]]
            or dataset["priority_policy"]["user_order"]["S"]
            != ["S05", "S02", "S01", "S04", "S06", "S07"]
            or dataset["priority_policy"]["user_order"]["B"] != ["B05", "B02"]
            or not dataset["guardrail_policy"]["mandatory"]
            or not dataset["guardrail_policy"]["applies_to_all_user_questions"]
            or any(
                policy["initial_gates"][key] != 0
                for key in (
                    "scope_date_violation_limit",
                    "citation_violation_limit",
                    "guardrail_violation_limit",
                )
            )
            or policy["initial_gates"]["all_required_case_semantic_reviews"] != "pass"
            or policy["initial_gates"]["allow_weighted_global_accuracy"] is not False
        ):
            raise ValueError
        # Run order is deterministic, not a numerical weighting of S over G.
        # Keep unranked cases in input order and do not infer their relative value.
        ranks = dataset["priority_policy"]["user_order"]
        indices = {item.case_id: index for index, item in enumerate(cases)}
        ordered = tuple(
            sorted(
                cases,
                key=lambda item: (
                    item.case_id.startswith("B"),
                    ranks.get(item.case_id[0], []).index(item.case_id)
                    if item.case_id in ranks.get(item.case_id[0], [])
                    else len(cases) + indices[item.case_id],
                ),
            )
        )
        return EvaluationInputs(dataset["dataset_id"], ordered, review, policy, hashes)
    except (OSError, ValueError, TypeError, KeyError, ValidationError):
        raise EvaluationError("invalid_evaluation_inputs") from None
