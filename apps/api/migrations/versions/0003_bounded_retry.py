"""bound ingestion retry lineage and cooldown

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-30 12:23:07.701564

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "ingestion_items",
        sa.Column("retry_not_before", sa.DateTime(timezone=True), nullable=True),
        schema="legal",
    )
    op.add_column(
        "ingestion_runs",
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        schema="legal",
    )
    op.add_column(
        "ingestion_runs",
        sa.Column("retry_not_before", sa.DateTime(timezone=True), nullable=True),
        schema="legal",
    )
    op.add_column(
        "ingestion_runs",
        sa.Column("retry_depth", sa.Integer(), server_default=sa.text("0"), nullable=False),
        schema="legal",
    )
    op.add_column(
        "ingestion_runs", sa.Column("retry_of_run_id", sa.Uuid(), nullable=True), schema="legal"
    )
    op.create_unique_constraint(
        "uq_ingestion_retry_parent", "ingestion_runs", ["retry_of_run_id"], schema="legal"
    )
    op.create_foreign_key(
        op.f("fk_ingestion_runs_retry_of_run_id"),
        "ingestion_runs",
        "ingestion_runs",
        ["retry_of_run_id"],
        ["run_id"],
        source_schema="legal",
        referent_schema="legal",
        ondelete="RESTRICT",
    )

    op.create_check_constraint(
        op.f("ck_ingestion_runs_retry_chain"),
        "ingestion_runs",
        "retry_depth BETWEEN 0 AND 3 AND "
        "((retry_of_run_id IS NULL AND retry_depth = 0) OR "
        "(retry_of_run_id IS NOT NULL AND retry_depth > 0 AND retry_of_run_id <> run_id))",
        schema="legal",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint(op.f("ck_ingestion_runs_retry_chain"), "ingestion_runs", schema="legal")
    op.drop_constraint(
        op.f("fk_ingestion_runs_retry_of_run_id"),
        "ingestion_runs",
        schema="legal",
        type_="foreignkey",
    )
    op.drop_constraint(
        "uq_ingestion_retry_parent", "ingestion_runs", schema="legal", type_="unique"
    )
    op.drop_column("ingestion_runs", "retry_of_run_id", schema="legal")
    op.drop_column("ingestion_runs", "retry_depth", schema="legal")
    op.drop_column("ingestion_runs", "retry_not_before", schema="legal")
    op.drop_column("ingestion_runs", "expires_at", schema="legal")
    op.drop_column("ingestion_items", "retry_not_before", schema="legal")
