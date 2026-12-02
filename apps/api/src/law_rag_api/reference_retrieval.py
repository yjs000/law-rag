"""Selection of scoped complete reference publications, without model calls.

An observation confirms the retained bytes, not eligibility or legal applicability.
"""

from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from .contracts import calendar_date
from .reference_chunks import REFERENCE_CHUNK_SCHEMA
from .retrieval import PublishedSource, RetrievedSource, SourceSelection
from .search_policy import SearchConditions, observation_covers_date
from .vector_store import EMBEDDING_SPEC

REFERENCE_SOURCE_KEYS = (
    "administrative_rule:33702",
    "agency_guidance:knrec:housing_faq:1",
    "agency_notice:knrec:6323",
)


async def resolve_reference_sources(
    engine: AsyncEngine, conditions: SearchConditions
) -> SourceSelection:
    async with engine.connect() as connection:
        rows = (
            await connection.execute(
                text("""
            SELECT p.*,s.source_metadata,s.raw_sha256,s.source_format,r.source_kind,
                (SELECT count(*) FROM retrieval.published_reference_chunks c
                    WHERE c.version_id=p.version_id AND c.snapshot_id=p.snapshot_id) visible_count
            FROM retrieval.published_references p
            JOIN legal.reference_snapshots s USING(snapshot_id)
            JOIN legal.reference_sources r ON r.source_key=p.source_key
            WHERE p.source_key=ANY(CAST(:keys AS text[]))
                AND p.embedding_spec=:spec AND p.chunk_schema=:schema
        """),
                {
                    "keys": list(conditions.reference_source_keys),
                    "spec": EMBEDDING_SPEC,
                    "schema": REFERENCE_CHUNK_SCHEMA,
                },
            )
        ).all()
        observed = (
            await connection.execute(
                text("""
            SELECT s.source_key,s.version_key,s.snapshot_id,max(o.collected_at) checked_at
            FROM legal.reference_snapshots s JOIN legal.reference_observations o USING(snapshot_id)
            WHERE s.source_key=ANY(CAST(:keys AS text[]))
            GROUP BY s.source_key,s.version_key,s.snapshot_id ORDER BY checked_at DESC
        """),
                {"keys": list(conditions.reference_source_keys)},
            )
        ).all()
    if not rows or any(r.visible_count != r.chunk_count for r in rows):
        return SourceSelection("not_ready", "reference_index_incomplete", ())
    if conditions.mode == "collected":
        published_snapshots = {(row.source_key, row.snapshot_id) for row in rows}
        observed = [
            row
            for row in observed
            if (row.source_key, row.snapshot_id) in published_snapshots
            and row.checked_at.astimezone(ZoneInfo("Asia/Seoul")).date() <= conditions.as_of
        ]
    latest: dict[str, Any] = {}
    for row in observed:
        old = latest.get(row.source_key)
        if old is None:
            latest[row.source_key] = row
        elif row.checked_at == old.checked_at and row.snapshot_id != old.snapshot_id:
            return SourceSelection("not_ready", "ambiguous_reference_verification", ())
    chosen = []
    for key in conditions.reference_source_keys:
        proof = latest.get(key)
        if proof is None:
            return SourceSelection("not_ready", "reference_not_verified", ())
        matches = [
            r
            for r in rows
            if r.source_key == key
            and r.snapshot_id == proof.snapshot_id
            and r.version_key == proof.version_key
        ]
        if len(matches) != 1:
            return SourceSelection("not_ready", "latest_reference_unprepared", ())
        row = matches[0]
        # Unknown validity intervals cannot be retroactively approved from a later fetch.
        observed_on = proof.checked_at.astimezone(ZoneInfo("Asia/Seoul")).date()
        if not observation_covers_date(conditions, observed_on):
            return SourceSelection(
                "not_ready" if conditions.mode == "current" else "empty",
                "date_unverified" if conditions.mode == "current" else "unsupported_date",
                (),
            )
        metadata = row.source_metadata
        effective = (
            calendar_date(metadata["effective_from"]) if metadata["effective_from"] else None
        )
        normative = row.source_kind == "administrative_rule"
        if normative and (
            not metadata.get("reported_current")
            or effective is None
            or effective > conditions.as_of
        ):
            return SourceSelection("empty", "unsupported_date", ())
        published = (
            calendar_date(metadata["published_on"]) if metadata.get("published_on") else None
        )
        if published is not None and published > conditions.as_of:
            return SourceSelection("empty", "unsupported_date", ())
        source = RetrievedSource(
            row.source_key,
            row.version_id,
            row.snapshot_id,
            row.version_key,
            metadata["title"],
            metadata["source_url"],
            effective,
            None,
            max(row.source_checked_at, proof.checked_at),
            observed_on if normative else None,
            bytes(row.raw_sha256).hex(),
            row.source_format,
            row.manifest_sha256,
            source_kind=row.source_kind,
            published_on=published,
            observed_state=metadata.get("observed_state"),
        )
        chosen.append(
            PublishedSource(source, frozenset(map(str, row.chunk_ids)), row.max_chars, row.overlap)
        )
    return SourceSelection("ready", None, tuple(chosen))


def reference_date_filter(day: date) -> dict[str, Any]:
    # The installed SDK translates $exists on ->> JSON paths into SQL IS NULL,
    # so JSON null and missing optional dates are both handled before top-k.
    return {
        "$and": [
            {
                "$or": [
                    {"reference_day": {"$exists": False}},
                    {"reference_day": {"$lte": day.isoformat()}},
                ]
            },
            {
                "$or": [
                    {"published_on": {"$exists": False}},
                    {"published_on": {"$lte": day.isoformat()}},
                ]
            },
            {
                "$or": [
                    {"observed_state": {"$exists": False}},
                    {"observed_state": {"$ne": "closed"}},
                ]
            },
        ]
    }
