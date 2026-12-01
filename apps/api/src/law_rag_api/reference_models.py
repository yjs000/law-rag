"""Private append-only administrative and agency sources; national law tables stay intact."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    LargeBinary,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .source_models import SourceBase


class ReferenceSource(SourceBase):
    __tablename__ = "reference_sources"
    __table_args__ = (
        UniqueConstraint("source_kind", "external_id", name="uq_reference_source_identity"),
        CheckConstraint(
            "source_kind IN ('administrative_rule', 'agency_guidance', 'agency_notice')",
            name="source_kind",
        ),
        CheckConstraint("external_id ~ '^[a-zA-Z0-9:_-]{1,120}$'", name="external_identifier"),
        CheckConstraint("source_key = source_kind || ':' || external_id", name="source_namespace"),
    )

    source_key: Mapped[str] = mapped_column(Text, primary_key=True)
    source_kind: Mapped[str] = mapped_column(Text)
    external_id: Mapped[str] = mapped_column(Text)


class ReferenceSnapshot(SourceBase):
    __tablename__ = "reference_snapshots"
    __table_args__ = (
        UniqueConstraint(
            "snapshot_id", "source_key", "version_key", name="uq_reference_snapshot_identity"
        ),
        UniqueConstraint(
            "source_key", "version_key", "raw_sha256", name="uq_reference_snapshot_content"
        ),
        CheckConstraint("length(version_key) BETWEEN 1 AND 256", name="version_key"),
        CheckConstraint("source_format IN ('JSON', 'HTML')", name="source_format"),
        CheckConstraint("octet_length(raw_source) BETWEEN 1 AND 8388608", name="source_size"),
        CheckConstraint("raw_sha256 = sha256(raw_source)", name="source_hash"),
        CheckConstraint("jsonb_typeof(source_metadata) = 'object'", name="metadata_object"),
    )

    snapshot_id: Mapped[UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()")
    )
    source_key: Mapped[str] = mapped_column(
        ForeignKey("legal.reference_sources.source_key", ondelete="RESTRICT")
    )
    version_key: Mapped[str] = mapped_column(Text)
    source_format: Mapped[str] = mapped_column(Text)
    raw_source: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    raw_sha256: Mapped[bytes] = mapped_column(LargeBinary)
    source_metadata: Mapped[dict[str, Any]] = mapped_column(JSONB, deferred=True)
    first_collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ReferenceObservation(SourceBase):
    __tablename__ = "reference_observations"

    snapshot_id: Mapped[UUID] = mapped_column(
        ForeignKey("legal.reference_snapshots.snapshot_id", ondelete="RESTRICT"), primary_key=True
    )
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
