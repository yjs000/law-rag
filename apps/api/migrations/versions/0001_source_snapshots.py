"""create law sources versions and snapshots

Revision ID: 0001
Revises:
Create Date: 2026-11-30 11:49:05.249528

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "law_sources",
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "source_id ~ '^[0-9]{1,20}$'", name=op.f("ck_law_sources_source_identifier")
        ),
        sa.PrimaryKeyConstraint("source_id", name=op.f("pk_law_sources")),
        schema="legal",
    )
    op.create_table(
        "law_versions",
        sa.Column(
            "version_id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("source_id", sa.Text(), nullable=False),
        sa.Column("master_id", sa.Text(), nullable=False),
        sa.Column("version_key", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("source_url", sa.Text(), nullable=False),
        sa.Column("promulgated_on", sa.Date(), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("effective_until", sa.Date(), nullable=True),
        sa.CheckConstraint(
            "btrim(version_key) <> '' AND btrim(title) <> ''",
            name=op.f("ck_law_versions_required_text"),
        ),
        sa.CheckConstraint(
            "master_id ~ '^[0-9]{1,20}$'", name=op.f("ck_law_versions_master_identifier")
        ),
        sa.CheckConstraint(
            "source_url ~ '^https://www[.]law[.]go[.]kr/' "
            "AND source_url !~* '([?&])(oc|key|token)='",
            name=op.f("ck_law_versions_public_source_url"),
        ),
        sa.CheckConstraint(
            "effective_until IS NULL OR effective_until >= effective_from",
            name=op.f("ck_law_versions_date_range"),
        ),
        sa.ForeignKeyConstraint(
            ["source_id"],
            ["legal.law_sources.source_id"],
            name=op.f("fk_law_versions_source_id"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("version_id", name=op.f("pk_law_versions")),
        sa.UniqueConstraint(
            "source_id", "master_id", "effective_from", name="uq_law_version_reference"
        ),
        schema="legal",
    )
    op.create_table(
        "law_snapshots",
        sa.Column(
            "snapshot_id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("source_format", sa.Text(), nullable=False),
        sa.Column("raw_source", sa.LargeBinary(), nullable=False),
        sa.Column("raw_sha256", sa.LargeBinary(), nullable=False),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "source_format IN ('JSON', 'XML')", name=op.f("ck_law_snapshots_source_format")
        ),
        sa.CheckConstraint(
            "octet_length(raw_source) BETWEEN 1 AND 8388608",
            name=op.f("ck_law_snapshots_source_size"),
        ),
        sa.CheckConstraint(
            "raw_sha256 = sha256(raw_source)", name=op.f("ck_law_snapshots_source_hash")
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["legal.law_versions.version_id"],
            name=op.f("fk_law_snapshots_version_id"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("snapshot_id", name=op.f("pk_law_snapshots")),
        sa.UniqueConstraint(
            "version_id", "source_format", "raw_sha256", name="uq_law_snapshot_content"
        ),
        schema="legal",
    )
    op.execute("REVOKE ALL ON SCHEMA legal FROM PUBLIC")
    for table in ("law_sources", "law_versions", "law_snapshots"):
        op.execute(f"ALTER TABLE legal.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE legal.{table} FROM PUBLIC")
    op.execute("""
        DO $$
        DECLARE role_name text;
        BEGIN
          FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = role_name) THEN
              EXECUTE format('REVOKE ALL ON SCHEMA legal FROM %I', role_name);
              EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA legal FROM %I', role_name);
            END IF;
          END LOOP;
        END $$
    """)

    op.execute("""
        CREATE FUNCTION legal.reject_snapshot_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          RAISE EXCEPTION 'law snapshots are append-only';
        END $$
    """)
    op.execute("""
        CREATE TRIGGER law_snapshot_append_only
        BEFORE UPDATE OR DELETE ON legal.law_snapshots
        FOR EACH ROW EXECUTE FUNCTION legal.reject_snapshot_mutation()
    """)
    op.execute("REVOKE ALL ON FUNCTION legal.reject_snapshot_mutation() FROM PUBLIC")


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table("law_snapshots", schema="legal")
    op.execute("DROP FUNCTION IF EXISTS legal.reject_snapshot_mutation()")
    op.drop_table("law_versions", schema="legal")
    op.drop_table("law_sources", schema="legal")
