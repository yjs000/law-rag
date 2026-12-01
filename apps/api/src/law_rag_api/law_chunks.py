"""Bounded, article-aware LangChain Documents with reversible citation metadata."""

import json
import re
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass, field
from uuid import NAMESPACE_URL, UUID, uuid5

from langchain_core.documents import Document

from .law_documents import LawDocument
from .law_normalization import SourcePath, TextUnit, UnprocessedSection, normalize_law

CHUNK_SCHEMA = "law-units-v3"


class ChunkingError(ValueError):
    pass


@dataclass(frozen=True)
class SkippedText:
    unit_path: SourcePath
    start: int
    end: int
    reason: str = "empty_or_whitespace"


@dataclass(frozen=True)
class ChunkResult:
    documents: tuple[Document, ...] = field(repr=False)
    skipped: tuple[SkippedText, ...]
    unprocessed: tuple[UnprocessedSection, ...]


def _ranges(unit: TextUnit, size: int, overlap: int) -> Iterator[tuple[int, int]]:
    yield from text_ranges(unit.text, size, overlap, boundaries=[span.end for span in unit.spans])


def text_ranges(
    text: str, size: int, overlap: int, *, boundaries: Sequence[int] = ()
) -> Iterator[tuple[int, int]]:
    """Split a validated source field without inserting or dropping characters."""
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            # Prefer a complete source field, then a line boundary; never cross units.
            boundary = max(
                (boundary for boundary in boundaries if start + size // 2 <= boundary <= end),
                default=-1,
            )
            if boundary < 0:
                newline = text.rfind("\n", start + size // 2, end)
                boundary = newline + 1 if newline >= 0 else end
            end = boundary
        yield start, end
        if end == len(text):
            break
        start = end - overlap


def _locations(unit: TextUnit, start: int, end: int) -> list[dict[str, object]]:
    locations: list[dict[str, object]] = []
    for span in unit.spans:
        left, right = max(start, span.start), min(end, span.end)
        if right <= left:
            continue
        locations.append(
            {
                "chunk_start": left - start,
                "chunk_end": right - start,
                "source_path": list(span.source_path),
                "source_start": left - span.start,
                "source_end": right - span.start,
                "hierarchy": [asdict(label) for label in span.hierarchy],
            }
        )
    return locations


def chunk_law(
    document: LawDocument,
    *,
    version_id: UUID,
    snapshot_id: UUID,
    master_id: str,
    max_chars: int = 1600,
    overlap: int = 160,
    max_chunks: int = 20000,
) -> ChunkResult:
    if (
        type(max_chars) is not int
        or not 32 <= max_chars <= 4000
        or type(overlap) is not int
        or not 0 <= overlap < max_chars // 2
        or type(max_chunks) is not int
        or not 1 <= max_chunks <= 20000
        or not isinstance(master_id, str)
        or re.fullmatch(r"[0-9]{1,20}", master_id) is None
        or not isinstance(version_id, UUID)
        or not isinstance(snapshot_id, UUID)
    ):
        raise ChunkingError("invalid_chunk_configuration")
    normalized = normalize_law(document)
    documents: list[Document] = []
    skipped: list[SkippedText] = []
    for unit in normalized.units:
        if len(documents) + len(skipped) >= max_chunks:
            raise ChunkingError("chunk_budget_exceeded")
        if unit.has_unsupported_image:
            skipped.append(
                SkippedText(
                    unit.source_path,
                    0,
                    len(unit.text),
                    reason="inline_image_not_supported",
                )
            )
            continue
        if not unit.text.strip():
            skipped.append(SkippedText(unit.source_path, 0, len(unit.text)))
            continue
        for start, end in _ranges(unit, max_chars, overlap):
            if len(documents) + len(skipped) >= max_chunks:
                raise ChunkingError("chunk_budget_exceeded")
            content = unit.text[start:end]
            if not content.strip():
                skipped.append(SkippedText(unit.source_path, start, end))
                continue
            identity = json.dumps(
                [
                    CHUNK_SCHEMA,
                    master_id,
                    str(version_id),
                    str(snapshot_id),
                    normalized.source_sha256,
                    list(unit.source_path),
                    start,
                    end,
                    max_chars,
                    overlap,
                ],
                ensure_ascii=False,
                separators=(",", ":"),
            )
            metadata = {
                "chunk_schema": CHUNK_SCHEMA,
                "source_id": document.law_id,
                "master_id": master_id,
                "version_id": str(version_id),
                "snapshot_id": str(snapshot_id),
                "source_version": document.version_key,
                "source_sha256": normalized.source_sha256,
                "source_format": normalized.source_format,
                "source_url": (
                    f"https://www.law.go.kr/법령?lsiSeq={master_id}"
                    f"&efYd={document.effective_from:%Y%m%d}"
                ),
                "title": document.title,
                "collected_at": document.collected_at.isoformat(),
                "effective_from": document.effective_from.isoformat(),
                "unit_effective_from": (
                    unit.effective_from.isoformat() if unit.effective_from else None
                ),
                "unit_promulgated_on": (
                    unit.promulgated_on.isoformat() if unit.promulgated_on else None
                ),
                "unit_kind": unit.kind,
                "unit_path": list(unit.source_path),
                "unit_start": start,
                "unit_end": end,
                "locations": _locations(unit, start, end),
                "unprocessed": [
                    {"source_path": list(section.source_path), "reason": section.reason}
                    for section in normalized.unprocessed
                ],
            }
            documents.append(
                Document(
                    id=str(uuid5(NAMESPACE_URL, "law-rag:" + identity)),
                    page_content=content,
                    metadata=metadata,
                )
            )
    return ChunkResult(tuple(documents), tuple(skipped), normalized.unprocessed)
