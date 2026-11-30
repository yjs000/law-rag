"""Question and evidence contracts; HTTP publication and semantic checks are separate.

Never log model dumps, request bodies, quotes, or raw ValidationError.errors().
hide_input_in_errors protects exception text, not structured error payloads.
"""

import re
from datetime import date
from typing import Annotated, Literal, Self
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    model_validator,
)


def nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("text must not be blank")
    return value


Text = Annotated[str, Field(min_length=1, max_length=4000), AfterValidator(nonblank)]
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")]


def calendar_date(value: object) -> date:
    # A timestamp/datetime must not silently become a different legal reference day.
    if type(value) is date:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError("date must be an explicit YYYY-MM-DD calendar date")


CalendarDate = Annotated[date, BeforeValidator(calendar_date)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class QuestionRequest(Contract):
    # Reject overlong input rather than silently truncating the user's question.
    question: Text = Field(repr=False)
    as_of: CalendarDate | None = None
    event_date: CalendarDate | None = None
    purpose: Literal["self_consumption", "generation_business"] | None = None
    region: Text | None = Field(default=None, repr=False)


class CitationLocation(Contract):
    article: Text
    start: int = Field(ge=0, strict=True)
    end: int = Field(gt=0, strict=True)

    @model_validator(mode="after")
    def ordered_span(self) -> Self:
        if self.end <= self.start:
            raise ValueError("citation end must be after start")
        return self


class Evidence(Contract):
    evidence_id: Identifier
    source_id: Identifier
    version: Identifier
    title: Text
    source_url: str = Field(max_length=2000, repr=False)
    effective_from: CalendarDate
    effective_until: CalendarDate | None = None
    location: CitationLocation
    quote: Text = Field(repr=False)

    @model_validator(mode="after")
    def validate_provenance_shape(self) -> Self:
        url = urlsplit(self.source_url)
        # Publish document links, never authenticated API URLs (including OC).
        if (
            url.scheme not in {"http", "https"}
            or url.hostname not in {"law.go.kr", "www.law.go.kr"}
            or url.username
            or url.password
            or url.port not in {None, 80, 443}
            or any(
                key.lower() not in {"lsid", "lsiseq", "efyd", "ancyd", "ancno", "jo", "lsi_seq"}
                for key, _ in parse_qsl(url.query, keep_blank_values=True)
            )
        ):
            raise ValueError("citation requires an official public document URL")
        # Offsets are Unicode code points, zero-based, end-exclusive in stored source text.
        if self.location.end - self.location.start != len(self.quote):
            raise ValueError("quote length must match citation span")
        if self.effective_until is not None and self.effective_until < self.effective_from:
            raise ValueError("invalid effective date range")
        return self


class Claim(Contract):
    text: Text = Field(repr=False)
    evidence_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=20)


class AnswerContext(Contract):
    request_id: UUID
    as_of: CalendarDate


class Answered(AnswerContext):
    status: Literal["answered"]
    claims: tuple[Claim, ...] = Field(min_length=1, max_length=30, repr=False)
    evidence: tuple[Evidence, ...] = Field(min_length=1, max_length=30, repr=False)

    @model_validator(mode="after")
    def resolve_citations(self) -> Self:
        ids = {item.evidence_id for item in self.evidence}
        if len(ids) != len(self.evidence):
            raise ValueError("evidence IDs must be unique")
        cited = {item for claim in self.claims for item in claim.evidence_ids}
        if cited != ids:
            raise ValueError("every citation must resolve and every evidence must be cited")
        if any(
            item.effective_from > self.as_of
            or (item.effective_until is not None and item.effective_until < self.as_of)
            for item in self.evidence
        ):
            raise ValueError("evidence must cover the answer date")
        return self


class NeedsClarification(AnswerContext):
    status: Literal["needs_clarification"]
    questions: tuple[Text, ...] = Field(min_length=1, max_length=5, repr=False)


class InsufficientEvidence(AnswerContext):
    status: Literal["insufficient_evidence"]
    reason: Literal["not_found", "conflicting_sources", "unsupported_date"]


class OutOfScope(AnswerContext):
    status: Literal["out_of_scope"]
    explanation: Text = Field(repr=False)


Answer = Annotated[
    Answered | NeedsClarification | InsufficientEvidence | OutOfScope,
    Field(discriminator="status"),
]
answer_adapter: TypeAdapter[Answer] = TypeAdapter(
    Answer, config=ConfigDict(hide_input_in_errors=True)
)
