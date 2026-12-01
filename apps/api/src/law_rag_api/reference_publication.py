"""Model-free complete manifests for separately retained reference materials.

Index availability does not approve current applicability or agency eligibility.
"""

import json
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import TypedDict
from uuid import UUID

from langchain_core.documents import Document
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from .administrative_rules import AdministrativeRule
from .publication import PublicationError, chunk_manifest, verify_indexed_rows
from .reference_chunks import REFERENCE_CHUNK_SCHEMA, chunk_reference, reference_version_id
from .reference_storage import parse_retained_reference, reference_metadata
from .vector_store import EMBEDDING_SPEC


class ReferenceUnprocessed(TypedDict):
    skipped_ranges: list[dict[str, object]]
    source_paths: list[list[str | int]]
    unreviewed: list[str]


@dataclass(frozen=True)
class ReferenceIndexSnapshot:
    version_id: UUID
    snapshot_id: UUID
    source_key: str
    version_key: str
    documents: tuple[Document, ...] = field(repr=False)
    unprocessed: ReferenceUnprocessed


@dataclass(frozen=True)
class ReferencePublication:
    source_key: str
    version_id: UUID
    snapshot_id: UUID
    chunk_count: int
    source_checked_at: datetime


def reference_snapshot_documents(
    engine: Engine, snapshot_id: UUID, *, max_chars: int = 1600, overlap: int = 160
) -> ReferenceIndexSnapshot:
    try:
        with engine.connect() as connection:
            row = connection.execute(
                text("""
                SELECT s.*,r.source_kind FROM legal.reference_snapshots s
                JOIN legal.reference_sources r USING(source_key) WHERE s.snapshot_id=:id
            """),
                {"id": snapshot_id},
            ).one_or_none()
        if row is None:
            raise PublicationError("reference_snapshot_not_found")
        document = parse_retained_reference(
            row.source_key, row.version_key, row.raw_source, row.first_collected_at
        )
        if (
            reference_metadata(document) != row.source_metadata
            or document.source_kind != row.source_kind
            or document.source_format != row.source_format
            or bytes.fromhex(document.raw_sha256) != bytes(row.raw_sha256)
        ):
            raise PublicationError("reference_snapshot_metadata_mismatch")
        chunks = chunk_reference(
            document, snapshot_id=snapshot_id, max_chars=max_chars, overlap=overlap
        )
        if not chunks.documents:
            raise PublicationError("reference_snapshot_has_no_chunks")
        unprocessed: ReferenceUnprocessed = {
            "skipped_ranges": [asdict(item) for item in chunks.skipped],
            "source_paths": [list(path) for path in document.unprocessed_paths]
            if isinstance(document, AdministrativeRule)
            else [],
            "unreviewed": list(document.unreviewed)
            if not isinstance(document, AdministrativeRule)
            else ["applicability_interval"],
        }
        return ReferenceIndexSnapshot(
            reference_version_id(document.source_key, row.version_key),
            snapshot_id,
            document.source_key,
            row.version_key,
            chunks.documents,
            unprocessed,
        )
    except (SQLAlchemyError, ValueError, UnicodeError):
        raise PublicationError("invalid_reference_index_snapshot") from None


def publish_reference_snapshot(
    engine: Engine, snapshot_id: UUID, *, max_chars: int = 1600, overlap: int = 160
) -> ReferencePublication:
    expected = reference_snapshot_documents(
        engine, snapshot_id, max_chars=max_chars, overlap=overlap
    )
    documents, identifiers, digest = chunk_manifest(expected.documents)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL statement_timeout='10s'")
            connection.exec_driver_sql("SET LOCAL lock_timeout='5s'")
            connection.exec_driver_sql("SET LOCAL search_path=pg_catalog,public,extensions")
            connection.execute(
                text(
                    "SELECT source_key FROM legal.reference_sources "
                    "WHERE source_key=:key FOR UPDATE"
                ),
                {"key": expected.source_key},
            ).one()
            checks = connection.execute(
                text("""
                SELECT s.snapshot_id,max(o.collected_at) AS checked_at
                FROM legal.reference_snapshots s
                JOIN legal.reference_observations o USING(snapshot_id)
                WHERE s.source_key=:key AND s.version_key=:version
                GROUP BY s.snapshot_id ORDER BY checked_at DESC LIMIT 2
            """),
                {"key": expected.source_key, "version": expected.version_key},
            ).all()
            if not checks:
                raise PublicationError("reference_snapshot_not_verified")
            if len(checks) > 1 and checks[0].checked_at == checks[1].checked_at:
                raise PublicationError("ambiguous_reference_snapshot")
            if checks[0].snapshot_id != snapshot_id:
                raise PublicationError("stale_reference_snapshot")
            rows = connection.execute(
                text("""
                SELECT langchain_id,content,langchain_metadata,embedding_spec,version_id,snapshot_id
                FROM retrieval.reference_chunks WHERE snapshot_id=:id AND embedding_spec=:spec
                    AND langchain_id=ANY(CAST(:ids AS uuid[])) AND vector_norm(embedding)>0
            """),
                {"id": snapshot_id, "spec": EMBEDDING_SPEC, "ids": [UUID(i) for i in identifiers]},
            ).all()
            verify_indexed_rows(documents, rows)
            old = connection.execute(
                text(
                    "SELECT source_key,version_key FROM retrieval.published_references "
                    "WHERE version_id=:id"
                ),
                {"id": expected.version_id},
            ).one_or_none()
            if old and (old.source_key, old.version_key) != (
                expected.source_key,
                expected.version_key,
            ):
                raise PublicationError("reference_version_conflict")
            connection.execute(
                text("""
                INSERT INTO retrieval.published_references(
                    version_id,source_key,version_key,snapshot_id,embedding_spec,chunk_schema,
                    max_chars,overlap,chunk_ids,chunk_count,manifest_sha256,source_checked_at,unprocessed
                ) VALUES(:vid,:key,:version,:sid,:spec,:schema,:size,:overlap,CAST(:ids AS uuid[]),
                    :count,:digest,:checked,CAST(:unprocessed AS jsonb))
                ON CONFLICT(version_id) DO UPDATE SET snapshot_id=excluded.snapshot_id,
                    embedding_spec=excluded.embedding_spec,chunk_schema=excluded.chunk_schema,
                    max_chars=excluded.max_chars,overlap=excluded.overlap,chunk_ids=excluded.chunk_ids,
                    chunk_count=excluded.chunk_count,manifest_sha256=excluded.manifest_sha256,
                    source_checked_at=excluded.source_checked_at,unprocessed=excluded.unprocessed,
                    published_at=clock_timestamp()
            """),
                {
                    "vid": expected.version_id,
                    "key": expected.source_key,
                    "version": expected.version_key,
                    "sid": snapshot_id,
                    "spec": EMBEDDING_SPEC,
                    "schema": REFERENCE_CHUNK_SCHEMA,
                    "size": max_chars,
                    "overlap": overlap,
                    "ids": [UUID(i) for i in identifiers],
                    "count": len(identifiers),
                    "digest": digest,
                    "checked": checks[0].checked_at,
                    "unprocessed": json.dumps(expected.unprocessed, ensure_ascii=False),
                },
            )
            return ReferencePublication(
                expected.source_key,
                expected.version_id,
                snapshot_id,
                len(identifiers),
                checks[0].checked_at,
            )
    except SQLAlchemyError:
        raise PublicationError("reference_publication_failed") from None
