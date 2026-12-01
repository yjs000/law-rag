"""Verify citation identity and exact spans against persisted official raw sources.

This is structural verification, not a legal entailment or interpretation judge.
"""

import asyncio
import hashlib
import math
from typing import Literal
from uuid import UUID

from pydantic import Field, SecretStr, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .answering import AnswerDraft
from .contracts import Contract
from .database import create_async_database_engine
from .evidence_pack import EvidencePack, PackedEvidence, evidence_from_hit
from .law_chunks import ChunkResult, chunk_law
from .law_documents import LawParseError, parse_law_json
from .law_loading import parse_law_xml
from .reference_chunks import ReferenceChunks, chunk_reference
from .reference_evidence import verify_reference_provenance
from .reference_storage import parse_retained_reference, reference_metadata
from .retrieval import SearchHit, resolve_published_sources
from .search_policy import SearchConditions


class CitationError(Exception):
    pass


class CitationCheck(Contract):
    code: Literal[
        "valid", "missing_citation", "unknown_evidence", "invalid_provenance", "source_changed"
    ]
    evidence: tuple[PackedEvidence, ...] = Field(default=(), repr=False)
    kind: Literal["structural"] = "structural"


def _validate_timeout(seconds: float) -> None:
    if type(seconds) not in {int, float} or not math.isfinite(seconds) or not 0 < seconds <= 30:
        raise CitationError("invalid_citation_limits")


async def verify_citations(
    conditions: SearchConditions,
    pack: EvidencePack,
    draft: AnswerDraft,
    *,
    database_url: SecretStr,
    timeout_seconds: float = 10,
) -> CitationCheck:
    _validate_timeout(timeout_seconds)
    if pack.status != "ready" or pack.as_of != conditions.as_of or not 1 <= len(pack.items) <= 30:
        return CitationCheck(code="invalid_provenance")
    if draft.status != "answered":
        return CitationCheck(code="valid")  # No legal claims to publish.
    if not draft.claims or any(not claim.evidence_ids for claim in draft.claims):
        return CitationCheck(code="missing_citation")
    if any(len(set(claim.evidence_ids)) != len(claim.evidence_ids) for claim in draft.claims):
        return CitationCheck(code="invalid_provenance")
    cited = {identifier for claim in draft.claims for identifier in claim.evidence_ids}
    return await verify_evidence(
        conditions, pack, cited, database_url=database_url, timeout_seconds=timeout_seconds
    )


async def verify_evidence(
    conditions: SearchConditions,
    pack: EvidencePack,
    cited: set[str],
    *,
    database_url: SecretStr,
    timeout_seconds: float = 10,
) -> CitationCheck:
    """Shared raw-source check for generated citations and read-only source lookup."""
    _validate_timeout(timeout_seconds)
    if pack.status != "ready" or pack.as_of != conditions.as_of or not 1 <= len(pack.items) <= 30:
        return CitationCheck(code="invalid_provenance")
    if not cited:
        return CitationCheck(code="missing_citation")
    available = {item.evidence.evidence_id: item for item in pack.items}
    if len(available) != len(pack.items):
        return CitationCheck(code="invalid_provenance")
    if not cited <= available.keys():
        return CitationCheck(code="unknown_evidence")
    selected_items = tuple(item for item in pack.items if item.evidence.evidence_id in cited)
    try:
        engine = create_async_database_engine(database_url)
    except (SQLAlchemyError, ValueError):
        raise CitationError("citation_store_unavailable") from None
    try:
        async with asyncio.timeout(timeout_seconds):
            selection = await resolve_published_sources(engine, conditions)
            if selection.status != "ready":
                raise CitationError("citation_sources_not_ready")
            by_snapshot = {item.source.snapshot_id: item for item in selection.sources}
            if any(item.snapshot_id not in by_snapshot for item in selected_items):
                return CitationCheck(code="source_changed")
            snapshot_ids = sorted({item.snapshot_id for item in selected_items})
            async with engine.connect() as connection:
                rows = (
                    await connection.execute(
                        text("""
                    SELECT s.snapshot_id,s.version_id,s.raw_source,s.source_format,s.collected_at,
                           v.master_id,v.promulgated_on,NULL::jsonb source_metadata,
                           NULL::text source_key,NULL::text version_key
                    FROM legal.law_snapshots s JOIN legal.law_versions v USING(version_id)
                    WHERE s.snapshot_id=ANY(CAST(:ids AS uuid[]))
                    UNION ALL
                    SELECT s.snapshot_id,p.version_id,s.raw_source,s.source_format,
                           s.first_collected_at,NULL::text,NULL::date,s.source_metadata,
                           s.source_key,s.version_key
                    FROM legal.reference_snapshots s
                    JOIN retrieval.published_references p ON p.snapshot_id=s.snapshot_id
                    WHERE s.snapshot_id=ANY(CAST(:ids AS uuid[]))
                """),
                        {"ids": snapshot_ids},
                    )
                ).all()
            if len(rows) != len(snapshot_ids):
                return CitationCheck(code="invalid_provenance")
            # Parse/normalize after returning the DB connection, without model calls.
            originals = {}
            for row in rows:
                selected = by_snapshot[row.snapshot_id]
                source = selected.source
                if (
                    row.version_id != source.version_id
                    or row.source_format != source.source_format
                    or hashlib.sha256(row.raw_source).hexdigest() != source.raw_sha256
                ):
                    return CitationCheck(code="invalid_provenance")
                chunks: ChunkResult | ReferenceChunks
                if source.source_kind == "national_law":
                    parser = parse_law_json if row.source_format == "JSON" else parse_law_xml
                    document = parser(row.raw_source, collected_at=row.collected_at)
                    if (
                        document.law_id != source.source_id
                        or document.version_key != source.version_key
                        or document.title != source.title
                        or document.effective_from != source.effective_from
                        or document.promulgated_on != row.promulgated_on
                    ):
                        return CitationCheck(code="invalid_provenance")
                    chunks = chunk_law(
                        document,
                        version_id=source.version_id,
                        snapshot_id=source.snapshot_id,
                        master_id=row.master_id,
                        max_chars=selected.max_chars,
                        overlap=selected.overlap,
                    )
                else:
                    reference = parse_retained_reference(
                        row.source_key, row.version_key, row.raw_source, row.collected_at
                    )
                    if (
                        reference_metadata(reference) != row.source_metadata
                        or reference.source_key != source.source_id
                        or reference.title != source.title
                        or reference.source_url != source.source_url
                        or reference.source_kind != source.source_kind
                    ):
                        return CitationCheck(code="invalid_provenance")
                    chunks = chunk_reference(
                        reference,
                        snapshot_id=source.snapshot_id,
                        max_chars=selected.max_chars,
                        overlap=selected.overlap,
                    )
                    for item in selected_items:
                        if (
                            item.snapshot_id == source.snapshot_id
                            and not verify_reference_provenance(reference, item)
                        ):
                            return CitationCheck(code="invalid_provenance")
                ids = {item.id for item in chunks.documents}
                if ids != selected.chunk_ids:
                    return CitationCheck(code="invalid_provenance")
                digest = hashlib.sha256("\n".join(sorted(selected.chunk_ids)).encode()).hexdigest()
                if digest != source.manifest_sha256:
                    return CitationCheck(code="invalid_provenance")
                originals.update({item.id: item for item in chunks.documents})
            verified: list[PackedEvidence] = []
            for item in selected_items:
                selected = by_snapshot[item.snapshot_id]
                identifier = item.evidence.evidence_id.removeprefix("e:")
                if (
                    not item.evidence.evidence_id.startswith("e:")
                    or str(UUID(identifier)) != identifier
                    or identifier not in selected.chunk_ids
                    or identifier not in originals
                    or item.source_checked_at.tzinfo is None
                    or item.source_checked_at > selected.source.source_checked_at
                ):
                    return CitationCheck(code="invalid_provenance")
                canonical = evidence_from_hit(
                    SearchHit(
                        originals[identifier], selected.source, item.rank, item.cosine_distance
                    ),
                    conditions,
                )
                # A later successful identical-source check may advance this stamp.
                if (
                    canonical.model_copy(update={"source_checked_at": item.source_checked_at})
                    != item
                ):
                    return CitationCheck(code="invalid_provenance")
                verified.append(canonical)
            fresh = await resolve_published_sources(engine, conditions)
            if fresh.status != "ready" or {item.identity for item in fresh.sources} != {
                item.identity for item in selection.sources
            }:
                return CitationCheck(code="source_changed")
            return CitationCheck(code="valid", evidence=tuple(verified))
    except TimeoutError:
        raise CitationError("citation_timeout") from None
    except SQLAlchemyError:
        raise CitationError("citation_store_unavailable") from None
    except (LawParseError, ValidationError, ValueError, KeyError, TypeError):
        return CitationCheck(code="invalid_provenance")
    finally:
        try:
            await engine.dispose()
        except SQLAlchemyError:
            raise CitationError("citation_close_failed") from None
