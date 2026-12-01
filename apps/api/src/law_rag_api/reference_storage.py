"""Atomically retain canonical raw documents and append collection observations.

No network, embedding, publication, or inferred applicability is performed here.
Reparse before writing so a constructed dataclass cannot fabricate source metadata.
"""

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from .administrative_rules import (
    AdministrativeRule,
    AdministrativeRuleError,
    parse_administrative_rule,
)
from .agency_documents import AgencyDocument, AgencyDocumentError, parse_knrec_page
from .reference_models import ReferenceObservation, ReferenceSnapshot, ReferenceSource

type ReferenceDocument = AdministrativeRule | AgencyDocument


class ReferenceStorageError(ValueError):
    pass


@dataclass(frozen=True)
class StoredReference:
    snapshot_id: UUID
    source_key: str
    created: bool
    observation_created: bool


def parse_retained_reference(
    source_key: str, version_key: str, raw_source: bytes, collected_at: datetime
) -> ReferenceDocument:
    """One canonical parser for storage, indexing, and raw provenance checks."""
    document: ReferenceDocument
    if source_key.startswith("administrative_rule:"):
        document = parse_administrative_rule(
            raw_source,
            expected_rule_id=source_key.split(":", 1)[1],
            expected_version_id=version_key,
            collected_at=collected_at,
        )
    elif source_key.startswith("agency_guidance:knrec:housing_faq:"):
        document = parse_knrec_page(
            raw_source,
            kind="housing_faq",
            page=int(source_key.rsplit(":", 1)[1]),
            collected_at=collected_at,
        )
    elif source_key == "agency_notice:knrec:6323":
        document = parse_knrec_page(raw_source, kind="housing_notice", collected_at=collected_at)
    else:
        raise ReferenceStorageError("unsupported_reference_document")
    actual_version = (
        document.version_id if isinstance(document, AdministrativeRule) else document.version_key
    )
    if document.source_key != source_key or actual_version != version_key:
        raise ReferenceStorageError("reference_document_mismatch")
    return document


def reference_metadata(document: ReferenceDocument) -> dict[str, object]:
    metadata: dict[str, object] = json.loads(
        json.dumps(
            {k: v for k, v in asdict(document).items() if k not in {"raw_source", "collected_at"}},
            default=str,
        )
    )
    metadata["schema_version"] = 1
    metadata.setdefault("effective_from", None)
    metadata["effective_until"] = None
    metadata["source_url"] = document.source_url
    return metadata


def store_reference_document(engine: Engine, document: ReferenceDocument) -> StoredReference:
    try:
        if not isinstance(document, (AdministrativeRule, AgencyDocument)):
            raise ReferenceStorageError("invalid_reference_document")
        version = (
            document.version_id
            if isinstance(document, AdministrativeRule)
            else document.version_key
        )
        canonical = parse_retained_reference(
            document.source_key, version, document.raw_source, document.collected_at
        )
        if document != canonical:
            raise ReferenceStorageError("reference_document_mismatch")
        metadata = reference_metadata(canonical)
        source_key = canonical.source_key
        kind, external_id = source_key.split(":", 1)
        version = (
            canonical.version_id
            if isinstance(canonical, AdministrativeRule)
            else canonical.version_key
        )
        digest = bytes.fromhex(canonical.raw_sha256)
    except (AdministrativeRuleError, AgencyDocumentError, ValueError, TypeError):
        raise ReferenceStorageError("invalid_reference_document") from None
    try:
        with engine.begin() as connection:
            # Local settings survive transaction pooling without changing other callers.
            connection.exec_driver_sql("SET LOCAL statement_timeout = '10s'")
            connection.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
            connection.execute(
                insert(ReferenceSource)
                .values(source_key=source_key, source_kind=kind, external_id=external_id)
                .on_conflict_do_nothing(index_elements=["source_key"])
            )
            connection.execute(
                select(ReferenceSource.source_key)
                .where(ReferenceSource.source_key == source_key)
                .with_for_update()
            ).one()
            identifier = connection.scalar(
                insert(ReferenceSnapshot)
                .values(
                    source_key=source_key,
                    version_key=version,
                    source_format=canonical.source_format,
                    raw_source=canonical.raw_source,
                    raw_sha256=digest,
                    source_metadata=metadata,
                    first_collected_at=canonical.collected_at,
                )
                .on_conflict_do_nothing(constraint="uq_reference_snapshot_content")
                .returning(ReferenceSnapshot.snapshot_id)
            )
            created = identifier is not None
            if identifier is None:
                row = connection.execute(
                    select(
                        ReferenceSnapshot.snapshot_id,
                        ReferenceSnapshot.source_metadata,
                        ReferenceSnapshot.source_format,
                    ).where(
                        ReferenceSnapshot.source_key == source_key,
                        ReferenceSnapshot.version_key == version,
                        ReferenceSnapshot.raw_sha256 == digest,
                    )
                ).one()
                if row.source_metadata != metadata or row.source_format != canonical.source_format:
                    raise ReferenceStorageError("reference_metadata_conflict")
                identifier = row.snapshot_id
            observation = connection.scalar(
                insert(ReferenceObservation)
                .values(snapshot_id=identifier, collected_at=canonical.collected_at)
                .on_conflict_do_nothing()
                .returning(ReferenceObservation.snapshot_id)
            )
        return StoredReference(identifier, source_key, created, observation is not None)
    except SQLAlchemyError:
        raise ReferenceStorageError("reference_storage_unavailable") from None
