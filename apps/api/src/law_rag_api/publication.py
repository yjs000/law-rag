"""Publish an exact complete snapshot in a short, model-free database transaction."""

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

from langchain_core.documents import Document
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from .law_chunks import CHUNK_SCHEMA, chunk_law
from .law_documents import LawParseError, parse_law_json
from .law_loading import parse_law_xml
from .vector_store import EMBEDDING_SPEC


class PublicationError(Exception):
    pass


@dataclass(frozen=True)
class SnapshotDocuments:
    version_id: UUID
    snapshot_id: UUID
    documents: tuple[Document, ...] = field(repr=False)
    unprocessed_sections: int = 0
    excluded_units: int = 0


@dataclass(frozen=True)
class Publication:
    version_id: UUID
    snapshot_id: UUID
    chunk_count: int
    source_checked_at: datetime
    current_checked_at: datetime | None


def chunk_manifest(documents: Sequence[Document]) -> tuple[dict[str, Document], list[str], str]:
    by_id = {document.id: document for document in documents if document.id is not None}
    if not documents or len(by_id) != len(documents):
        raise PublicationError("invalid_chunk_manifest")
    identifiers = sorted(by_id)
    return by_id, identifiers, hashlib.sha256("\n".join(identifiers).encode()).hexdigest()


def verify_indexed_rows(documents: dict[str, Document], rows: Sequence[Any]) -> None:
    if len(rows) != len(documents):
        raise PublicationError("incomplete_index_snapshot")
    seen: set[str] = set()
    for row in rows:
        identifier = str(row.langchain_id)
        if identifier not in documents or identifier in seen:
            raise PublicationError("indexed_snapshot_conflict")
        seen.add(identifier)
        original = documents[identifier]
        metadata = row.langchain_metadata | {
            "embedding_spec": row.embedding_spec,
            "version_id": str(row.version_id),
            "snapshot_id": str(row.snapshot_id),
        }
        if row.content != original.page_content or metadata != original.metadata | {
            "embedding_spec": EMBEDDING_SPEC
        }:
            raise PublicationError("indexed_snapshot_conflict")


def snapshot_documents(
    engine: Engine, snapshot_id: UUID, *, max_chars: int = 1600, overlap: int = 160
) -> SnapshotDocuments:
    try:
        with engine.connect() as connection:
            row = connection.execute(
                text("""
                SELECT s.version_id,s.snapshot_id,s.source_format,s.raw_source,s.collected_at,
                    v.source_id,v.version_key,v.title,v.promulgated_on,v.effective_from,v.master_id
                FROM legal.law_snapshots s JOIN legal.law_versions v USING(version_id)
                WHERE s.snapshot_id=:id
            """),
                {"id": snapshot_id},
            ).one_or_none()
        if row is None:
            raise PublicationError("snapshot_not_found")
        parser = parse_law_json if row.source_format == "JSON" else parse_law_xml
        document = parser(row.raw_source, collected_at=row.collected_at)
        if (
            document.law_id != row.source_id
            or document.version_key != row.version_key
            or document.title != row.title
            or document.effective_from != row.effective_from
            or document.promulgated_on != row.promulgated_on
        ):
            raise PublicationError("snapshot_metadata_mismatch")
        chunks = chunk_law(
            document,
            version_id=row.version_id,
            snapshot_id=snapshot_id,
            master_id=row.master_id,
            max_chars=max_chars,
            overlap=overlap,
        )
        if not chunks.documents:
            raise PublicationError("snapshot_has_no_chunks")
        return SnapshotDocuments(
            row.version_id,
            snapshot_id,
            chunks.documents,
            len(chunks.unprocessed),
            sum(item.reason == "inline_image_not_supported" for item in chunks.skipped),
        )
    except (SQLAlchemyError, LawParseError, ValueError):
        raise PublicationError("invalid_index_snapshot") from None


def publish_snapshot(
    engine: Engine, snapshot_id: UUID, *, max_chars: int = 1600, overlap: int = 160
) -> Publication:
    expected = snapshot_documents(engine, snapshot_id, max_chars=max_chars, overlap=overlap)
    documents, identifiers, digest = chunk_manifest(expected.documents)
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("SET LOCAL statement_timeout='10s'")
            connection.exec_driver_sql("SET LOCAL search_path=pg_catalog,public,extensions")
            connection.execute(
                text("""
                SELECT version_id FROM legal.law_versions WHERE version_id=:id FOR UPDATE
            """),
                {"id": expected.version_id},
            ).one()
            checks = connection.execute(
                text("""
                SELECT s.snapshot_id,max(i.finished_at) AS checked_at,
                    max(i.finished_at) FILTER (WHERE NOT r.history) AS current_checked_at
                FROM legal.law_snapshots s
                JOIN legal.law_versions v USING(version_id)
                JOIN legal.ingestion_items i ON i.snapshot_id=s.snapshot_id
                JOIN legal.ingestion_runs r ON r.run_id=i.run_id
                WHERE s.version_id=:id AND i.status='succeeded'
                    AND i.source_id=v.source_id AND i.master_id=v.master_id
                    AND i.effective_on=v.effective_from AND i.promulgated_on=v.promulgated_on
                GROUP BY s.snapshot_id ORDER BY checked_at DESC
            """),
                {"id": expected.version_id},
            ).all()
            if not checks:
                raise PublicationError("snapshot_not_verified")
            if len(checks) > 1 and checks[0].checked_at == checks[1].checked_at:
                raise PublicationError("ambiguous_source_snapshot")
            latest = checks[0]
            if latest.snapshot_id != snapshot_id:
                raise PublicationError("stale_source_snapshot")
            rows = connection.execute(
                text("""
                SELECT langchain_id,content,langchain_metadata,embedding_spec,version_id,snapshot_id
                FROM retrieval.chunks WHERE snapshot_id=:id AND embedding_spec=:spec
                    AND langchain_id=ANY(CAST(:ids AS uuid[])) AND vector_norm(embedding)>0
            """),
                {
                    "id": snapshot_id,
                    "spec": EMBEDDING_SPEC,
                    "ids": [UUID(identifier) for identifier in identifiers],
                },
            ).all()
            verify_indexed_rows(documents, rows)
            connection.execute(
                text("""
                INSERT INTO retrieval.published_snapshots(
                    version_id,snapshot_id,embedding_spec,chunk_schema,max_chars,overlap,
                    chunk_ids,chunk_count,manifest_sha256,source_checked_at,current_checked_at
                ) VALUES(:vid,:sid,:spec,:schema,:size,:overlap,CAST(:ids AS uuid[]),:count,
                    :digest,:checked,:current_checked)
                ON CONFLICT(version_id) DO UPDATE SET
                    snapshot_id=excluded.snapshot_id,embedding_spec=excluded.embedding_spec,
                    chunk_schema=excluded.chunk_schema,max_chars=excluded.max_chars,
                    overlap=excluded.overlap,chunk_ids=excluded.chunk_ids,
                    chunk_count=excluded.chunk_count,manifest_sha256=excluded.manifest_sha256,
                    source_checked_at=excluded.source_checked_at,
                    current_checked_at=excluded.current_checked_at,published_at=clock_timestamp()
            """),
                {
                    "vid": expected.version_id,
                    "sid": snapshot_id,
                    "spec": EMBEDDING_SPEC,
                    "schema": CHUNK_SCHEMA,
                    "size": max_chars,
                    "overlap": overlap,
                    "ids": [UUID(identifier) for identifier in identifiers],
                    "count": len(identifiers),
                    "digest": digest,
                    "checked": latest.checked_at,
                    "current_checked": latest.current_checked_at,
                },
            )
            connection.execute(
                text("""
                UPDATE legal.law_versions SET search_state='ready' WHERE version_id=:id
            """),
                {"id": expected.version_id},
            )
            return Publication(
                expected.version_id,
                snapshot_id,
                len(identifiers),
                latest.checked_at,
                latest.current_checked_at,
            )
    except SQLAlchemyError:
        raise PublicationError("snapshot_publication_failed") from None
