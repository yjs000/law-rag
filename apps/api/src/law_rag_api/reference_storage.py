"""Atomically retain canonical raw documents and append collection observations.

No network, embedding, publication, or inferred applicability is performed here.
Reparse before writing so a constructed dataclass cannot fabricate source metadata.
"""

import json
from dataclasses import asdict, dataclass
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


def _canonical(document: ReferenceDocument) -> ReferenceDocument:
    if isinstance(document, AdministrativeRule):
        return parse_administrative_rule(
            document.raw_source,
            expected_rule_id=document.rule_id,
            expected_version_id=document.version_id,
            collected_at=document.collected_at,
        )
    if isinstance(document, AgencyDocument):
        if document.source_key.startswith("agency_guidance:knrec:housing_faq:"):
            return parse_knrec_page(
                document.raw_source,
                kind="housing_faq",
                page=int(document.source_key.rsplit(":", 1)[1]),
                collected_at=document.collected_at,
            )
        if document.source_key == "agency_notice:knrec:6323":
            return parse_knrec_page(
                document.raw_source, kind="housing_notice", collected_at=document.collected_at
            )
    raise ReferenceStorageError("unsupported_reference_document")


def store_reference_document(engine: Engine, document: ReferenceDocument) -> StoredReference:
    try:
        canonical = _canonical(document)
        if document != canonical:
            raise ReferenceStorageError("reference_document_mismatch")
        metadata = asdict(canonical)
        metadata.pop("raw_source")
        metadata.pop("collected_at")
        metadata = json.loads(json.dumps(metadata, default=str))
        metadata["schema_version"] = 1
        metadata.setdefault("effective_from", None)
        metadata["effective_until"] = None
        metadata["source_url"] = canonical.source_url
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
