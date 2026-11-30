"""PostgreSQL source-of-truth tables; vector-store tables are owned separately."""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    LargeBinary,
    MetaData,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class SourceBase(DeclarativeBase):
    metadata = MetaData(
        schema="legal",
        naming_convention={
            "pk": "pk_%(table_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
        },
    )


class LawSource(SourceBase):
    __tablename__ = "law_sources"
    __table_args__ = (CheckConstraint("source_id ~ '^[0-9]{1,20}$'", name="source_identifier"),)

    source_id: Mapped[str] = mapped_column(Text, primary_key=True)


class LawVersion(SourceBase):
    __tablename__ = "law_versions"
    __table_args__ = (
        UniqueConstraint(
            "source_id", "master_id", "effective_from", name="uq_law_version_reference"
        ),
        CheckConstraint("master_id ~ '^[0-9]{1,20}$'", name="master_identifier"),
        CheckConstraint("btrim(version_key) <> '' AND btrim(title) <> ''", name="required_text"),
        CheckConstraint(
            "effective_until IS NULL OR effective_until >= effective_from", name="date_range"
        ),
        CheckConstraint(
            "search_state IN ('not_indexed', 'ready', 'unavailable')", name="search_state"
        ),
        CheckConstraint(
            "source_url ~ '^https://www[.]law[.]go[.]kr/' "
            "AND source_url !~* '([?&])(oc|key|token)='",
            name="public_source_url",
        ),
    )

    version_id: Mapped[UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()")
    )
    source_id: Mapped[str] = mapped_column(
        ForeignKey("legal.law_sources.source_id", ondelete="RESTRICT")
    )
    master_id: Mapped[str] = mapped_column(Text)
    version_key: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str] = mapped_column(Text)
    promulgated_on: Mapped[date]
    effective_from: Mapped[date]
    effective_until: Mapped[date | None]
    search_state: Mapped[str] = mapped_column(Text, server_default=text("'not_indexed'"))


class LawSnapshot(SourceBase):
    __tablename__ = "law_snapshots"
    __table_args__ = (
        UniqueConstraint("snapshot_id", "version_id", name="uq_snapshot_version_reference"),
        UniqueConstraint(
            "version_id", "source_format", "raw_sha256", name="uq_law_snapshot_content"
        ),
        CheckConstraint("source_format IN ('JSON', 'XML')", name="source_format"),
        CheckConstraint("octet_length(raw_source) BETWEEN 1 AND 8388608", name="source_size"),
        CheckConstraint("raw_sha256 = sha256(raw_source)", name="source_hash"),
    )

    snapshot_id: Mapped[UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()")
    )
    version_id: Mapped[UUID] = mapped_column(
        ForeignKey("legal.law_versions.version_id", ondelete="RESTRICT")
    )
    source_format: Mapped[str] = mapped_column(Text)
    raw_source: Mapped[bytes] = mapped_column(LargeBinary, deferred=True)
    raw_sha256: Mapped[bytes] = mapped_column(LargeBinary)
    collected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
