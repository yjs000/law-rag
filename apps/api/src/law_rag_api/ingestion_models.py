"""Ingestion audit records, distinct from source publication and agent conversations."""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from .source_models import SourceBase


class IngestionRun(SourceBase):
    __tablename__ = "ingestion_runs"
    __table_args__ = (
        UniqueConstraint("retry_of_run_id", name="uq_ingestion_retry_parent"),
        CheckConstraint(
            "retry_depth BETWEEN 0 AND 3 AND "
            "((retry_of_run_id IS NULL AND retry_depth = 0) OR "
            "(retry_of_run_id IS NOT NULL AND retry_depth > 0 AND retry_of_run_id <> run_id))",
            name="retry_chain",
        ),
        CheckConstraint(
            "char_length(query) BETWEEN 1 AND 200 AND btrim(query) <> ''", name="query"
        ),
        CheckConstraint(
            "status IN ('listing','running','succeeded','partial','failed')", name="status"
        ),
        CheckConstraint("expected_count IS NULL OR expected_count >= 0", name="expected_count"),
        CheckConstraint(
            "(status IN ('listing','running') AND finished_at IS NULL) OR "
            "(status IN ('succeeded','partial','failed') AND finished_at IS NOT NULL)",
            name="terminal_time",
        ),
        CheckConstraint("finished_at IS NULL OR finished_at >= started_at", name="time_order"),
    )

    run_id: Mapped[UUID] = mapped_column(primary_key=True, server_default=text("gen_random_uuid()"))
    query: Mapped[str] = mapped_column(Text)
    history: Mapped[bool]
    status: Mapped[str] = mapped_column(Text, server_default=text("'listing'"))
    expected_count: Mapped[int | None]
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_stage: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_not_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retry_depth: Mapped[int] = mapped_column(server_default=text("0"))
    retry_of_run_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("legal.ingestion_runs.run_id", ondelete="RESTRICT")
    )


class IngestionItem(SourceBase):
    __tablename__ = "ingestion_items"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "source_id", "master_id", "effective_on", name="uq_ingestion_target"
        ),
        CheckConstraint(
            "source_id ~ '^[0-9]{1,20}$' AND master_id ~ '^[0-9]{1,20}$'", name="identifiers"
        ),
        CheckConstraint("status IN ('pending','running','succeeded','failed')", name="status"),
        CheckConstraint(
            "attempted_format IS NULL OR attempted_format IN ('JSON','XML')", name="format"
        ),
        CheckConstraint(
            "(status IN ('pending','running') AND finished_at IS NULL AND snapshot_id IS NULL "
            "AND error_stage IS NULL AND error_code IS NULL) OR "
            "(status = 'succeeded' AND finished_at IS NOT NULL AND snapshot_id IS NOT NULL "
            "AND attempted_format IS NOT NULL AND error_stage IS NULL AND error_code IS NULL) OR "
            "(status = 'failed' AND finished_at IS NOT NULL AND snapshot_id IS NULL "
            "AND error_stage IS NOT NULL AND error_code IS NOT NULL)",
            name="result",
        ),
    )

    item_id: Mapped[UUID] = mapped_column(
        primary_key=True, server_default=text("gen_random_uuid()")
    )
    run_id: Mapped[UUID] = mapped_column(
        ForeignKey("legal.ingestion_runs.run_id", ondelete="RESTRICT")
    )
    source_id: Mapped[str] = mapped_column(Text)
    master_id: Mapped[str] = mapped_column(Text)
    effective_on: Mapped[date]
    promulgated_on: Mapped[date]
    status: Mapped[str] = mapped_column(Text, server_default=text("'pending'"))
    attempted_format: Mapped[str | None] = mapped_column(Text)
    fallback_reason: Mapped[str | None] = mapped_column(Text)
    snapshot_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("legal.law_snapshots.snapshot_id", ondelete="RESTRICT")
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_stage: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    retry_not_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
