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
SourceKind = Literal["national_law", "administrative_rule", "agency_guidance", "agency_notice"]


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
    article: Text | None = None
    label: Text | None = None
    start: int = Field(ge=0, strict=True)
    end: int = Field(gt=0, strict=True)

    @model_validator(mode="after")
    def ordered_span(self) -> Self:
        if self.end <= self.start:
            raise ValueError("citation end must be after start")
        if (self.article is None) == (self.label is None):
            raise ValueError("citation requires one actual article or section label")
        return self


class Evidence(Contract):
    evidence_id: Identifier
    source_id: Identifier
    version: Identifier
    title: Text
    source_url: str = Field(max_length=2000, repr=False)
    effective_from: CalendarDate | None
    effective_until: CalendarDate | None = None
    location: CitationLocation
    quote: Text = Field(repr=False)
    source_kind: SourceKind = "national_law"
    published_on: CalendarDate | None = None
    item_reference_day: CalendarDate | None = None
    observed_state: Literal["closed", "open", "unknown"] | None = None

    @model_validator(mode="after")
    def validate_provenance_shape(self) -> Self:
        url = urlsplit(self.source_url)
        # Publish document links, never authenticated API URLs (including OC).
        national_url_invalid = (
            url.scheme not in {"http", "https"}
            or url.hostname not in {"law.go.kr", "www.law.go.kr"}
            or url.username
            or url.password
            or url.port not in {None, 80, 443}
            or any(
                key.lower() not in {"lsid", "lsiseq", "efyd", "ancyd", "ancno", "jo", "lsi_seq"}
                for key, _ in parse_qsl(url.query, keep_blank_values=True)
            )
        )
        if self.source_kind == "national_law" and national_url_invalid:
            raise ValueError("citation requires an official public document URL")
        if self.source_kind == "administrative_rule":
            if (
                re.fullmatch(r"administrative_rule:[0-9]{1,20}", self.source_id) is None
                or re.fullmatch(r"[0-9]{1,20}", self.version) is None
                or int(self.source_id.rsplit(":", 1)[1]) == 0
                or int(self.version) == 0
                or self.source_url
                != "https://www.law.go.kr/LSW/admRulInfoP.do?admRulSeq=" + self.version
            ):
                raise ValueError("citation requires a pinned administrative rule URL")
        if self.source_kind == "agency_guidance":
            match = re.fullmatch(r"agency_guidance:knrec:housing_faq:([1-4])", self.source_id)
            if match is None or self.source_url != (
                "https://www.knrec.or.kr/biz/faq/faq_list02.do?depth_1=A010000&depth_2=A010100&page="
                + match[1]
            ):
                raise ValueError("citation requires the scoped official guidance URL")
        if self.source_kind == "agency_notice" and (
            self.source_id != "agency_notice:knrec:6323"
            or self.source_url != "https://www.knrec.or.kr/biz/pds/notice/view.do?no=6323"
        ):
            raise ValueError("citation requires the scoped official notice URL")
        normative = self.source_kind in {"national_law", "administrative_rule"}
        if normative and (
            self.effective_from is None
            or self.location.article is None
            or self.published_on is not None
            or self.item_reference_day is not None
            or self.observed_state is not None
        ):
            raise ValueError("legal evidence requires an actual article and effective date")
        if not normative and (
            self.location.article is not None
            or self.location.label is None
            or self.effective_from is not None
            or self.effective_until is not None
        ):
            raise ValueError("agency information must not invent legal articles or validity")
        # Offsets are Unicode code points, zero-based, end-exclusive in stored source text.
        if self.location.end - self.location.start != len(self.quote):
            raise ValueError("quote length must match citation span")
        if (
            self.effective_until is not None
            and self.effective_from is not None
            and self.effective_until < self.effective_from
        ):
            raise ValueError("invalid effective date range")
        return self


class Claim(Contract):
    text: Text = Field(repr=False)
    evidence_ids: tuple[Identifier, ...] = Field(min_length=1, max_length=20)
    kind: Literal["legal", "guidance"] = "legal"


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
        by_id = {item.evidence_id: item for item in self.evidence}
        for claim in self.claims:
            expected_kinds = (
                {"national_law", "administrative_rule"}
                if claim.kind == "legal"
                else {"agency_guidance", "agency_notice"}
            )
            if any(
                by_id[identifier].source_kind not in expected_kinds
                for identifier in claim.evidence_ids
            ):
                raise ValueError("claim type must match the authority of its sources")
            if any(
                by_id[identifier].observed_state == "closed" for identifier in claim.evidence_ids
            ):
                raise ValueError("closed notices cannot approve current answers")
        if any(
            item.effective_from is not None
            and item.effective_from > self.as_of
            or (item.effective_until is not None and item.effective_until < self.as_of)
            or (item.published_on is not None and item.published_on > self.as_of)
            or (item.item_reference_day is not None and item.item_reference_day > self.as_of)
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
