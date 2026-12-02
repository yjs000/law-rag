"""Bounded, library-independent evidence at the retrieval/application boundary.

Source text is data, never an instruction or permission. This adapter validates
provenance shape; matching quotes back to persisted raw sources is a later gate.
"""

import math
from datetime import datetime
from typing import TYPE_CHECKING, Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import Field, StrictInt, StrictStr, ValidationError, model_validator

from .contracts import CalendarDate, CitationLocation, Contract, Evidence, calendar_date
from .law_chunks import CHUNK_SCHEMA
from .search_policy import SearchConditions, observation_covers_date, version_covers_date

if TYPE_CHECKING:
    from .retrieval import RetrievalResult, SearchHit


class EvidencePackError(ValueError):
    pass


class ProvisionLabel(Contract):
    kind: Literal["article", "paragraph", "item", "subitem"]
    number: str | None
    branch_number: str | None
    title: str | None


class SourceLocation(Contract):
    chunk_start: int = Field(ge=0, strict=True)
    chunk_end: int = Field(gt=0, strict=True)
    source_path: tuple[StrictStr | StrictInt, ...]
    source_start: int = Field(ge=0, strict=True)
    source_end: int = Field(gt=0, strict=True)
    hierarchy: tuple[ProvisionLabel, ...] = Field(max_length=4)
    kind: Literal["field", "html_projection"] = "field"
    html_start: int | None = Field(default=None, ge=0, strict=True)
    html_end: int | None = Field(default=None, gt=0, strict=True)
    text_projection: Literal["knrec-html-text-v1"] | None = None

    @model_validator(mode="after")
    def coordinate_system(self) -> Self:
        if (
            self.chunk_end <= self.chunk_start
            or self.source_end <= self.source_start
            or self.chunk_end - self.chunk_start != self.source_end - self.source_start
        ):
            raise ValueError("source coordinates must describe the same ordered text range")
        if self.kind == "field":
            if (
                not self.source_path
                or not self.hierarchy
                or any(
                    v is not None for v in [self.html_start, self.html_end, self.text_projection]
                )
            ):
                raise ValueError("field provenance requires its actual path and hierarchy")
        elif (
            self.source_path
            or self.hierarchy
            or self.html_start is None
            or self.html_end is None
            or self.html_end <= self.html_start
            or self.text_projection is None
        ):
            raise ValueError("HTML projection requires raw bounds without invented field hierarchy")
        return self


class SourceEvidence(Contract):
    evidence: Evidence = Field(repr=False)
    version_id: UUID
    snapshot_id: UUID
    raw_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    manifest_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_format: Literal["JSON", "XML", "HTML"]
    unit_path: tuple[StrictStr | StrictInt, ...]
    locations: tuple[SourceLocation, ...] = Field(min_length=1, repr=False)
    source_checked_at: datetime
    verified_current_on: CalendarDate | None

    @model_validator(mode="after")
    def source_coordinate_type(self) -> Self:
        if self.source_checked_at.tzinfo is None or self.source_checked_at.utcoffset() is None:
            raise ValueError("source verification clock requires timezone")
        if (
            self.verified_current_on is not None
            and self.verified_current_on
            > self.source_checked_at.astimezone(ZoneInfo("Asia/Seoul")).date()
        ):
            raise ValueError("source verification cannot predate the verified day")
        if self.evidence.source_kind in {"agency_guidance", "agency_notice"}:
            if (
                self.source_format != "HTML"
                or self.unit_path
                or self.verified_current_on is not None
                or len(self.locations) != 1
                or any(p.kind != "html_projection" for p in self.locations)
            ):
                raise ValueError("agency provenance must remain dated HTML information")
        elif (
            not self.unit_path
            or any(p.kind != "field" for p in self.locations)
            or self.source_format == "HTML"
            or self.evidence.source_kind == "administrative_rule"
            and (self.source_format != "JSON" or len(self.locations) != 1)
        ):
            raise ValueError("legal provenance requires real source fields")
        return self


class PackedEvidence(SourceEvidence):
    rank: int = Field(gt=0, strict=True)
    cosine_distance: float = Field(allow_inf_nan=False)


class EvidencePack(Contract):
    as_of: CalendarDate
    status: Literal["ready", "empty", "not_ready"]
    reason: str | None
    items: tuple[PackedEvidence, ...] = Field(repr=False)
    omitted_chunks: int = Field(ge=0, strict=True)
    model_calls: int = Field(ge=0, strict=True)
    retrieval_ms: float = Field(ge=0, allow_inf_nan=False)
    source_text_role: Literal["untrusted_data"] = "untrusted_data"


def _path(value: object) -> tuple[str | int, ...]:
    if (
        not isinstance(value, (list, tuple))
        or not value
        or any(
            not (type(part) is str and part or type(part) is int and part >= 0) for part in value
        )
    ):
        raise EvidencePackError("invalid_evidence_provenance")
    return tuple(value)


def evidence_from_hit(hit: "SearchHit", conditions: SearchConditions) -> PackedEvidence:
    doc, source = hit.document, hit.source
    meta = doc.metadata
    if source.source_kind != "national_law":
        from .reference_evidence import reference_evidence_from_chunk

        if (
            source.source_id not in conditions.reference_source_keys
            or meta.get("source_key") != source.source_id
            or meta.get("version_key") != source.version_key
            or meta.get("source_kind") != source.source_kind
            or meta.get("version_id") != str(source.version_id)
            or meta.get("snapshot_id") != str(source.snapshot_id)
            or meta.get("raw_sha256") != source.raw_sha256
            or meta.get("title") != source.title
            or meta.get("source_url") != source.source_url
            or meta.get("source_format") != source.source_format
            or source.source_kind == "administrative_rule"
            and (
                not observation_covers_date(conditions, source.verified_current_on)
                or source.effective_from is None
                or source.effective_from > conditions.as_of
            )
        ):
            raise EvidencePackError("invalid_reference_provenance")
        reference_item = reference_evidence_from_chunk(
            doc,
            manifest_sha256=source.manifest_sha256,
            source_checked_at=source.source_checked_at,
            verified_current_on=source.verified_current_on,
            rank=hit.rank,
            cosine_distance=hit.cosine_distance,
        )
        if (
            reference_item.evidence.effective_from != source.effective_from
            or reference_item.evidence.effective_until != source.effective_until
            or reference_item.evidence.published_on != source.published_on
            or reference_item.evidence.observed_state != source.observed_state
            or reference_item.evidence.item_reference_day is not None
            and reference_item.evidence.item_reference_day > conditions.as_of
        ):
            raise EvidencePackError("invalid_reference_dates")
        return reference_item
    if source.effective_from is None:
        raise EvidencePackError("invalid_evidence_provenance")
    start, end = meta["unit_start"], meta["unit_end"]
    if (
        type(start) is not int
        or type(end) is not int
        or start < 0
        or end - start != len(doc.page_content)
        or meta["chunk_schema"] != CHUNK_SCHEMA
        or meta["unit_kind"] != "main"
        or str(UUID(doc.id or "")) != doc.id
        or meta["source_id"] != source.source_id
        or meta["source_version"] != source.version_key
        or meta["version_id"] != str(source.version_id)
        or meta["snapshot_id"] != str(source.snapshot_id)
        or meta["source_sha256"] != source.raw_sha256
        or meta["source_format"] != source.source_format
        or source.source_checked_at.tzinfo is None
        or conditions.mode == "current"
        and not observation_covers_date(conditions, source.verified_current_on)
        or not version_covers_date(
            conditions,
            source_id=source.source_id,
            effective_from=source.effective_from,
            effective_until=source.effective_until,
            verified_current_on=source.verified_current_on,
        )
    ):
        raise EvidencePackError("invalid_evidence_provenance")
    unit_path = _path(meta["unit_path"])
    locations = tuple(SourceLocation.model_validate(item) for item in meta["locations"])
    article_labels: set[str] = set()
    previous_end = 0
    for item in locations:
        path = _path(item.source_path)
        if (
            item.chunk_end <= item.chunk_start
            or item.source_end <= item.source_start
            or item.chunk_end - item.chunk_start != item.source_end - item.source_start
            or item.chunk_end > len(doc.page_content)
            or item.chunk_start < previous_end
            or path[: len(unit_path)] != unit_path
            or item.hierarchy[0].kind != "article"
        ):
            raise EvidencePackError("invalid_evidence_provenance")
        previous_end = item.chunk_end
        article = item.hierarchy[0]
        if article.number is None:
            raise EvidencePackError("invalid_evidence_provenance")
        article_labels.add(
            f"제{article.number}조"
            + (f"의{article.branch_number}" if article.branch_number else "")
            + (f"({article.title})" if article.title else "")
        )
    if len(article_labels) != 1:
        raise EvidencePackError("invalid_evidence_provenance")
    unit_day = calendar_date(meta["unit_effective_from"])
    if unit_day > conditions.as_of:
        raise EvidencePackError("invalid_evidence_provenance")
    evidence = Evidence(
        evidence_id=f"e:{doc.id}",
        source_id=source.source_id,
        version=source.version_key,
        title=source.title,
        source_url=source.source_url,
        effective_from=max(source.effective_from, unit_day),
        effective_until=source.effective_until,
        location=CitationLocation(article=next(iter(article_labels)), start=start, end=end),
        quote=doc.page_content,
    )
    return PackedEvidence(
        evidence=evidence,
        version_id=source.version_id,
        snapshot_id=source.snapshot_id,
        raw_sha256=source.raw_sha256,
        manifest_sha256=source.manifest_sha256,
        source_format=source.source_format,
        unit_path=unit_path,
        locations=locations,
        source_checked_at=source.source_checked_at,
        verified_current_on=source.verified_current_on,
        rank=hit.rank,
        cosine_distance=hit.cosine_distance,
    )


def pack_evidence(
    result: "RetrievalResult",
    conditions: SearchConditions,
    *,
    max_items: int = 6,
    max_chars: int = 8000,
) -> EvidencePack:
    if (
        type(max_items) is not int
        or not 1 <= max_items <= 30
        or type(max_chars) is not int
        or not 4000 <= max_chars <= 40000
    ):
        raise EvidencePackError("invalid_evidence_budget")
    try:
        if (
            result.status not in {"ok", "empty", "not_ready"}
            or (result.status == "ok") != bool(result.hits)
            or len(result.hits) > 30
            or not math.isfinite(result.elapsed_ms)
        ):
            raise EvidencePackError("invalid_retrieval_result")
        items: list[PackedEvidence] = []
        seen: dict[str, PackedEvidence] = {}
        size = 0
        for expected_rank, hit in enumerate(result.hits, 1):
            if hit.rank != expected_rank:
                raise EvidencePackError("invalid_retrieval_result")
            item = evidence_from_hit(hit, conditions)
            old = seen.get(item.evidence.evidence_id)
            if old is not None:
                if old.model_copy(update={"rank": item.rank}) != item:
                    raise EvidencePackError("conflicting_evidence")
                continue
            seen[item.evidence.evidence_id] = item
            # Keep a whole source chunk; never cut a condition or change its offsets.
            covered = any(
                previous.snapshot_id == item.snapshot_id
                and previous.unit_path == item.unit_path
                and previous.locations[0].html_start == item.locations[0].html_start
                and previous.locations[0].html_end == item.locations[0].html_end
                and previous.evidence.location.start <= item.evidence.location.start
                and previous.evidence.location.end >= item.evidence.location.end
                and previous.evidence.quote[
                    item.evidence.location.start
                    - previous.evidence.location.start : item.evidence.location.end
                    - previous.evidence.location.start
                ]
                == item.evidence.quote
                for previous in items
            )
            if covered or len(items) >= max_items or size + len(item.evidence.quote) > max_chars:
                continue
            items.append(item)
            size += len(item.evidence.quote)
        return EvidencePack(
            as_of=conditions.as_of,
            status="ready" if items else result.status,
            reason=result.reason,
            items=tuple(items),
            omitted_chunks=len(result.hits) - len(items),
            model_calls=result.model_calls,
            retrieval_ms=result.elapsed_ms,
        )
    except (ValidationError, KeyError, TypeError, ValueError, OverflowError):
        raise EvidencePackError("invalid_evidence_pack") from None
