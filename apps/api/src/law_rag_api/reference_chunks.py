"""Typed reference Documents with reversible JSON/HTML positions, no invented articles."""

import json
import re
from dataclasses import dataclass, field
from uuid import NAMESPACE_URL, UUID, uuid5

from langchain_core.documents import Document

from .administrative_rules import AdministrativeRule
from .agency_documents import project_html_fragment
from .law_chunks import ChunkingError, text_ranges
from .reference_storage import ReferenceDocument, parse_retained_reference

REFERENCE_CHUNK_SCHEMA = "reference-units-v1"


@dataclass(frozen=True)
class ReferenceSkip:
    section_index: int
    reason: str
    location: dict[str, object]


@dataclass(frozen=True)
class ReferenceChunks:
    documents: tuple[Document, ...] = field(repr=False)
    skipped: tuple[ReferenceSkip, ...]


def reference_version_id(source_key: str, version_key: str) -> UUID:
    # An internal index identity; the provider's own version stays in version_key.
    return uuid5(NAMESPACE_URL, json.dumps(["reference-index-version-v1", source_key, version_key]))


def chunk_reference(
    document: ReferenceDocument,
    *,
    snapshot_id: UUID,
    max_chars: int = 1600,
    overlap: int = 160,
    max_chunks: int = 20000,
) -> ReferenceChunks:
    if (
        not isinstance(snapshot_id, UUID)
        or type(max_chars) is not int
        or not 32 <= max_chars <= 4000
        or type(overlap) is not int
        or not 0 <= overlap < max_chars // 2
        or type(max_chunks) is not int
        or not 1 <= max_chunks <= 20000
    ):
        raise ChunkingError("invalid_reference_chunk_configuration")
    version = (
        document.version_id if isinstance(document, AdministrativeRule) else document.version_key
    )
    canonical = parse_retained_reference(
        document.source_key, version, document.raw_source, document.collected_at
    )
    if canonical != document:
        raise ChunkingError("reference_document_mismatch")
    version_id = reference_version_id(document.source_key, version)
    documents: list[Document] = []
    skipped: list[ReferenceSkip] = []
    windows = 0
    for index in range(len(document.sections)):
        location: dict[str, object]
        article: str | None = None
        reference_day: str | None = None
        if isinstance(document, AdministrativeRule):
            rule_section = document.sections[index]
            location = {"kind": "json_field", "source_path": list(rule_section.source_path)}
            article = rule_section.article_number
            text = rule_section.text
            if not rule_section.indexable:
                skipped.append(ReferenceSkip(index, "non_article_or_unsupported_image", location))
                continue
            if len(re.findall(r"(?m)^\s*제[0-9]+조(?:의[0-9]+)?(?=[\s(])", text)) > 1:
                skipped.append(ReferenceSkip(index, "multiple_articles_in_one_field", location))
                continue
            section_title = article or document.title
        else:
            agency_section = document.sections[index]
            location = {
                "kind": "html_projection",
                "html_start": agency_section.html_start,
                "html_end": agency_section.html_end,
                "text_projection": document.text_projection,
            }
            text, unsupported = project_html_fragment(
                document.raw_source.decode("utf-8")[
                    agency_section.html_start : agency_section.html_end
                ]
            )
            if text != agency_section.text:
                raise ChunkingError("reference_projection_mismatch")
            if unsupported:
                skipped.append(ReferenceSkip(index, "table_or_media_unprocessed", location))
                continue
            section_title = agency_section.title
            reference_day = (
                agency_section.reference_day.isoformat() if agency_section.reference_day else None
            )
        for start, end in text_ranges(text, max_chars, overlap):
            windows += 1
            if windows > max_chunks:
                raise ChunkingError("reference_chunk_budget_exceeded")
            content = text[start:end]
            if not content.strip():
                skipped.append(
                    ReferenceSkip(
                        index,
                        "empty_or_whitespace",
                        location | {"source_start": start, "source_end": end},
                    )
                )
                continue
            identity = [
                REFERENCE_CHUNK_SCHEMA,
                document.source_key,
                version,
                str(snapshot_id),
                document.raw_sha256,
                index,
                location,
                start,
                end,
                max_chars,
                overlap,
            ]
            metadata = {
                "chunk_schema": REFERENCE_CHUNK_SCHEMA,
                "source_key": document.source_key,
                "source_kind": document.source_kind,
                "version_key": version,
                "version_id": str(version_id),
                "snapshot_id": str(snapshot_id),
                "raw_sha256": document.raw_sha256,
                "source_format": document.source_format,
                "title": document.title,
                "source_url": document.source_url,
                "section_index": index,
                "section_title": section_title,
                "article_number": article,
                "reference_day": reference_day,
                "effective_from": document.effective_from.isoformat()
                if isinstance(document, AdministrativeRule)
                else None,
                "effective_until": None,
                "reported_current": document.reported_current
                if isinstance(document, AdministrativeRule)
                else None,
                "published_on": document.published_on.isoformat()
                if not isinstance(document, AdministrativeRule) and document.published_on
                else None,
                "observed_state": document.observed_state
                if not isinstance(document, AdministrativeRule)
                else None,
                "unreviewed": list(document.unreviewed)
                if not isinstance(document, AdministrativeRule)
                else ["applicability_interval", "unprocessed_source_sections"],
                "location": location | {"source_start": start, "source_end": end},
            }
            documents.append(
                Document(
                    id=str(
                        uuid5(
                            NAMESPACE_URL, json.dumps(identity, ensure_ascii=False, sort_keys=True)
                        )
                    ),
                    page_content=content,
                    metadata=metadata,
                )
            )
    return ReferenceChunks(tuple(documents), tuple(skipped))
