"""Unpublished drafts and verification decisions, independent of external SDKs."""

from dataclasses import dataclass, field
from typing import Literal, Self

from pydantic import Field, model_validator

from .contracts import Answer, Claim, Contract

type ClarificationField = Literal[
    "purpose",
    "region",
    "capacity",
    "installation_site",
    "ownership",
    "stage",
    "event_date",
    "land",
    "notice",
    "contract",
    "change",
    "distance",
    "reported_rule",
    "installation_form",
]

type RefusalReason = Literal[
    "outcome_guarantee",
    "remote_safety",
    "external_action",
    "unsupported_material",
    "unsupported_conclusion",
    "outside_solar",
]


class AnswerDraft(Contract):
    """Generated content is unverified until citation and answer gates accept it."""

    status: Literal["answered", "needs_clarification", "insufficient_evidence", "out_of_scope"]
    claims: tuple[Claim, ...] = Field(max_length=30, repr=False)
    questions: tuple[ClarificationField, ...] = Field(
        max_length=3,
        repr=False,
        description=(
            "Missing facts only. reported_rule: which procedure/threshold the user heard about; "
            "installation_form: height and support/fixing method, "
            "without assuming a ground installation."
        ),
    )
    reason: Literal["not_found"] | None
    explanation: RefusalReason | None = Field(repr=False)

    @model_validator(mode="after")
    def consistent_status(self) -> Self:
        if (
            (self.status == "answered") != bool(self.claims)
            or (self.status == "needs_clarification") != bool(self.questions)
            or (self.status == "insufficient_evidence") != (self.reason is not None)
            or (self.status == "out_of_scope") != (self.explanation is not None)
            or len(set(self.questions)) != len(self.questions)
        ):
            raise ValueError("draft fields must match its status")
        return self


@dataclass(frozen=True)
class GenerationResult:
    draft: AnswerDraft = field(repr=False)
    attempts: int
    elapsed_ms: float
    input_tokens: int | None
    output_tokens: int | None


type GenerationOutputFailure = Literal[
    "envelope",
    "truncated",
    "finish_rejected",
    "tool_call",
    "non_text",
    "empty",
    "oversized",
    "invalid_json",
    "invalid_schema",
    "unknown_evidence",
]


type ValidationCode = Literal[
    "accepted",
    "invalid_citation",
    "unsupported_claim",
    "unsupported_quantity",
    "source_exception_mismatch",
    "source_scope_mismatch",
    "source_role_mismatch",
    "source_quantity_kind_mismatch",
    "missing_guidance_date",
    "conflicting_guidance_date",
    "missing_source_condition",
    "unverified_agency_eligibility",
    "conflicting_evidence",
    "insufficient_evidence",
    "validation_not_configured",
]


class ValidationDecision(Contract):
    code: ValidationCode
    answer: Answer | None = Field(repr=False)

    @model_validator(mode="after")
    def matching_decision(self) -> Self:
        if (self.code == "accepted") != (self.answer is not None):
            raise ValueError("only an accepted decision may contain an answer")
        return self


class GraphError(Exception):
    pass
