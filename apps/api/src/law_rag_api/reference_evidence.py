"""Reference evidence coordinates and raw reconstruction without IO/model calls.

These checks do not approve manifest membership, freshness, or legal entailment;
query/citation gates must check the selected publication and requested date too.
"""

import re
from datetime import date, datetime
from uuid import UUID

from langchain_core.documents import Document
from pydantic import ValidationError

from .administrative_rules import AdministrativeRule
from .agency_documents import project_html_fragment
from .contracts import CitationLocation, Evidence
from .evidence_pack import (
    EvidencePackError,
    PackedEvidence,
    ProvisionLabel,
    SourceEvidence,
    SourceLocation,
)
from .reference_chunks import REFERENCE_CHUNK_SCHEMA, reference_version_id
from .reference_storage import ReferenceDocument, parse_retained_reference


def _article_hierarchy(label: str) -> tuple[ProvisionLabel, ...]:
    match = re.fullmatch(r"제([0-9]+)조(?:의([0-9]+))?", label)
    if match is None:
        raise ValueError("actual reference article required")
    return (ProvisionLabel(kind="article", number=match[1], branch_number=match[2], title=None),)


def reference_evidence_from_chunk(
    chunk: Document,
    *,
    manifest_sha256: str,
    source_checked_at: datetime,
    verified_current_on: date | None = None,
    rank: int = 1,
    cosine_distance: float = 0,
) -> PackedEvidence:
    """Validate shape from an already selected chunk; raw matching is separate."""
    try:
        metadata = chunk.metadata
        location = metadata["location"]
        start, end = location["source_start"], location["source_end"]
        if (
            metadata["chunk_schema"] != REFERENCE_CHUNK_SCHEMA
            or metadata["source_kind"]
            not in {"administrative_rule", "agency_guidance", "agency_notice"}
            or type(start) is not int
            or type(end) is not int
            or start < 0
            or end - start != len(chunk.page_content)
            or str(UUID(chunk.id or "")) != chunk.id
            or metadata["version_id"]
            != str(reference_version_id(metadata["source_key"], metadata["version_key"]))
        ):
            raise ValueError("invalid reference chunk")
        normative = metadata["source_kind"] == "administrative_rule"
        if normative:
            if (
                location["kind"] != "json_field"
                or metadata["reference_day"] is not None
                or metadata["published_on"] is not None
                or metadata["observed_state"] is not None
            ):
                raise ValueError("invalid reference coordinates")
            path = tuple(location["source_path"])
            coordinates = SourceLocation(
                chunk_start=0,
                chunk_end=len(chunk.page_content),
                source_path=path,
                source_start=start,
                source_end=end,
                hierarchy=_article_hierarchy(metadata["article_number"]),
            )
            citation_location = CitationLocation(
                article=metadata["article_number"], start=start, end=end
            )
        else:
            if location["kind"] != "html_projection" or metadata["article_number"] is not None:
                raise ValueError("invalid reference coordinates")
            path = ()
            coordinates = SourceLocation(
                chunk_start=0,
                chunk_end=len(chunk.page_content),
                source_path=(),
                source_start=start,
                source_end=end,
                hierarchy=(),
                kind="html_projection",
                html_start=location["html_start"],
                html_end=location["html_end"],
                text_projection=location["text_projection"],
            )
            citation_location = CitationLocation(
                label=metadata["section_title"], start=start, end=end
            )
        evidence = Evidence(
            evidence_id="e:" + (chunk.id or ""),
            source_id=metadata["source_key"],
            version=metadata["version_key"],
            title=metadata["title"],
            source_url=metadata["source_url"],
            source_kind=metadata["source_kind"],
            effective_from=metadata["effective_from"],
            effective_until=metadata["effective_until"],
            location=citation_location,
            quote=chunk.page_content,
            published_on=metadata["published_on"],
            item_reference_day=metadata["reference_day"],
            observed_state=metadata["observed_state"],
        )
        return PackedEvidence(
            evidence=evidence,
            version_id=UUID(metadata["version_id"]),
            snapshot_id=UUID(metadata["snapshot_id"]),
            raw_sha256=metadata["raw_sha256"],
            manifest_sha256=manifest_sha256,
            source_format=metadata["source_format"],
            unit_path=path,
            locations=(coordinates,),
            source_checked_at=source_checked_at,
            verified_current_on=verified_current_on,
            rank=rank,
            cosine_distance=cosine_distance,
        )
    except (ValueError, TypeError, KeyError, ValidationError):
        raise EvidencePackError("invalid_reference_evidence") from None


def verify_reference_provenance(document: ReferenceDocument, item: SourceEvidence) -> bool:
    """Match raw metadata/coordinates, without claiming publication or applicability."""
    try:
        item = type(item).model_validate(item.model_dump())
        version = (
            document.version_id
            if isinstance(document, AdministrativeRule)
            else document.version_key
        )
        canonical = parse_retained_reference(
            document.source_key, version, document.raw_source, document.collected_at
        )
        evidence = item.evidence
        if (
            canonical != document
            or evidence.source_id != document.source_key
            or evidence.version != version
            or evidence.source_kind != document.source_kind
            or evidence.title != document.title
            or evidence.source_url != document.source_url
            or item.raw_sha256 != document.raw_sha256
            or item.source_format != document.source_format
            or item.version_id != reference_version_id(document.source_key, version)
            or item.source_checked_at < document.collected_at
            or len(item.locations) != 1
        ):
            return False
        location = item.locations[0]
        if isinstance(document, AdministrativeRule):
            section = next(
                (s for s in document.sections if s.source_path == location.source_path), None
            )
            if (
                section is None
                or not section.indexable
                or section.article_number is None
                or item.unit_path != section.source_path
                or evidence.location.article != section.article_number
                or location.hierarchy != _article_hierarchy(section.article_number)
                or evidence.effective_from != document.effective_from
                or evidence.effective_until is not None
                or item.verified_current_on is not None
                and (
                    not document.reported_current
                    or item.verified_current_on < document.effective_from
                )
            ):
                return False
            original = section.text
        else:
            selected = next(
                (
                    s
                    for s in document.sections
                    if (s.html_start, s.html_end) == (location.html_start, location.html_end)
                ),
                None,
            )
            if (
                selected is None
                or evidence.location.label != selected.title
                or evidence.item_reference_day != selected.reference_day
                or evidence.published_on != document.published_on
                or evidence.observed_state != document.observed_state
            ):
                return False
            original, unsupported = project_html_fragment(
                document.raw_source.decode("utf-8")[selected.html_start : selected.html_end]
            )
            if unsupported or original != selected.text:
                return False
        return (
            location.chunk_start == 0
            and location.chunk_end == len(evidence.quote)
            and evidence.location.start == location.source_start
            and evidence.location.end == location.source_end
            and 0 <= location.source_start < location.source_end <= len(original)
            and original[location.source_start : location.source_end] == evidence.quote
        )
    except (ValueError, TypeError, KeyError, ValidationError):
        return False
