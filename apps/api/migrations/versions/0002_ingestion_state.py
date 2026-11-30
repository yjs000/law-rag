"""track ingestion runs and items

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-30 11:56:11.464375

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "ingestion_runs",
        sa.Column("run_id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("query", sa.Text(), nullable=False),
        sa.Column("history", sa.Boolean(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'listing'"), nullable=False),
        sa.Column("expected_count", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_stage", sa.Text(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "(status IN ('listing','running') AND finished_at IS NULL) OR "
            "(status IN ('succeeded','partial','failed') AND finished_at IS NOT NULL)",
            name=op.f("ck_ingestion_runs_terminal_time"),
        ),
        sa.CheckConstraint(
            "char_length(query) BETWEEN 1 AND 200 AND btrim(query) <> ''",
            name=op.f("ck_ingestion_runs_query"),
        ),
        sa.CheckConstraint(
            "status IN ('listing','running','succeeded','partial','failed')",
            name=op.f("ck_ingestion_runs_status"),
        ),
        sa.CheckConstraint(
            "expected_count IS NULL OR expected_count >= 0",
            name=op.f("ck_ingestion_runs_expected_count"),
        ),
        sa.CheckConstraint(
            "finished_at IS NULL OR finished_at >= started_at",
            name=op.f("ck_ingestion_runs_time_order"),
        ),
        sa.PrimaryKeyConstraint("run_id", name=op.f("pk_ingestion_runs")),
        schema="legal",
    )
    op.create_table(
        "ingestion_items",
        sa.Column(
            "item_id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("master_id", sa.Text(), nullable=False),
        sa.Column("effective_on", sa.Date(), nullable=False),
        sa.Column("promulgated_on", sa.Date(), nullable=False),
        sa.Column("status", sa.Text(), server_default=sa.text("'pending'"), nullable=False),
        sa.Column("attempted_format", sa.Text(), nullable=True),
        sa.Column("fallback_reason", sa.Text(), nullable=True),
        sa.Column("snapshot_id", sa.Uuid(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_stage", sa.Text(), nullable=True),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "(status IN ('pending','running') AND finished_at IS NULL AND snapshot_id IS NULL "
            "AND error_stage IS NULL AND error_code IS NULL) OR "
            "(status = 'succeeded' AND finished_at IS NOT NULL AND snapshot_id IS NOT NULL "
            "AND attempted_format IS NOT NULL AND error_stage IS NULL AND error_code IS NULL) OR "
            "(status = 'failed' AND finished_at IS NOT NULL AND snapshot_id IS NULL "
            "AND error_stage IS NOT NULL AND error_code IS NOT NULL)",
            name=op.f("ck_ingestion_items_result"),
        ),
        sa.CheckConstraint(
            "attempted_format IS NULL OR attempted_format IN ('JSON','XML')",
            name=op.f("ck_ingestion_items_format"),
        ),
        sa.CheckConstraint(
            "source_id ~ '^[0-9]{1,20}$' AND master_id ~ '^[0-9]{1,20}$'",
            name=op.f("ck_ingestion_items_identifiers"),
        ),
        sa.CheckConstraint(
            "status IN ('pending','running','succeeded','failed')",
            name=op.f("ck_ingestion_items_status"),
        ),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["legal.ingestion_runs.run_id"],
            name=op.f("fk_ingestion_items_run_id"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["legal.law_snapshots.snapshot_id"],
            name=op.f("fk_ingestion_items_snapshot_id"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("item_id", name=op.f("pk_ingestion_items")),
        sa.UniqueConstraint(
            "run_id", "source_id", "master_id", "effective_on", name="uq_ingestion_target"
        ),
        schema="legal",
    )
    op.add_column(
        "law_versions",
        sa.Column(
            "search_state", sa.Text(), server_default=sa.text("'not_indexed'"), nullable=False
        ),
        schema="legal",
    )

    op.create_check_constraint(
        op.f("ck_law_versions_search_state"),
        "law_versions",
        "search_state IN ('not_indexed', 'ready', 'unavailable')",
        schema="legal",
    )
    for table in ("ingestion_runs", "ingestion_items"):
        op.execute(f"ALTER TABLE legal.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE legal.{table} FROM PUBLIC")
    op.execute("""
        CREATE FUNCTION legal.protect_ingestion_history() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE' OR OLD.status IN ('succeeded','partial','failed') THEN
            RAISE EXCEPTION 'finalized ingestion history is immutable';
          END IF;
          RETURN NEW;
        END $$
    """)
    for table in ("ingestion_runs", "ingestion_items"):
        op.execute(f"""
            CREATE TRIGGER protect_ingestion_history
            BEFORE UPDATE OR DELETE ON legal.{table}
            FOR EACH ROW EXECUTE FUNCTION legal.protect_ingestion_history()
        """)
    op.execute("REVOKE ALL ON FUNCTION legal.protect_ingestion_history() FROM PUBLIC")


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f("ck_law_versions_search_state"), "law_versions", schema="legal")
    op.drop_column("law_versions", "search_state", schema="legal")
    op.drop_table("ingestion_items", schema="legal")
    op.drop_table("ingestion_runs", schema="legal")
    op.execute("DROP FUNCTION legal.protect_ingestion_history()")
