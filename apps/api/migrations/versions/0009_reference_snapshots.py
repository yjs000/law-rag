"""Private immutable administrative and agency snapshots, with collection observations.

Revision ID: 0009
Revises: 0008
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "reference_sources",
        sa.Column("source_key", sa.Text(), primary_key=True),
        sa.Column("source_kind", sa.Text(), nullable=False),
        sa.Column("external_id", sa.Text(), nullable=False),
        sa.UniqueConstraint("source_kind", "external_id", name="uq_reference_source_identity"),
        sa.CheckConstraint(
            "source_kind IN ('administrative_rule', 'agency_guidance', 'agency_notice')",
            name=op.f("ck_reference_sources_source_kind"),
        ),
        sa.CheckConstraint(
            "external_id ~ '^[a-zA-Z0-9:_-]{1,120}$'",
            name=op.f("ck_reference_sources_external_identifier"),
        ),
        sa.CheckConstraint(
            "source_key = source_kind || ':' || external_id",
            name=op.f("ck_reference_sources_source_namespace"),
        ),
        schema="legal",
    )
    op.create_table(
        "reference_snapshots",
        sa.Column(
            "snapshot_id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")
        ),
        sa.Column(
            "source_key",
            sa.Text(),
            sa.ForeignKey("legal.reference_sources.source_key", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("version_key", sa.Text(), nullable=False),
        sa.Column("source_format", sa.Text(), nullable=False),
        sa.Column("raw_source", sa.LargeBinary(), nullable=False),
        sa.Column("raw_sha256", sa.LargeBinary(), nullable=False),
        sa.Column("source_metadata", postgresql.JSONB(), nullable=False),
        sa.Column("first_collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "source_key", "version_key", "raw_sha256", name="uq_reference_snapshot_content"
        ),
        sa.CheckConstraint(
            "length(version_key) BETWEEN 1 AND 256", name=op.f("ck_reference_snapshots_version_key")
        ),
        sa.CheckConstraint(
            "source_format IN ('JSON', 'HTML')", name=op.f("ck_reference_snapshots_source_format")
        ),
        sa.CheckConstraint(
            "octet_length(raw_source) BETWEEN 1 AND 8388608",
            name=op.f("ck_reference_snapshots_source_size"),
        ),
        sa.CheckConstraint(
            "raw_sha256 = sha256(raw_source)", name=op.f("ck_reference_snapshots_source_hash")
        ),
        sa.CheckConstraint(
            "jsonb_typeof(source_metadata) = 'object'",
            name=op.f("ck_reference_snapshots_metadata_object"),
        ),
        schema="legal",
    )
    op.create_table(
        "reference_observations",
        sa.Column(
            "snapshot_id",
            sa.Uuid(),
            sa.ForeignKey("legal.reference_snapshots.snapshot_id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("collected_at", sa.DateTime(timezone=True), primary_key=True),
        schema="legal",
    )
    for table in ("reference_sources", "reference_snapshots", "reference_observations"):
        op.execute(f"ALTER TABLE legal.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE legal.{table} FROM PUBLIC")
        op.execute(f"""
            DO $$ DECLARE role_name text; BEGIN
                FOREACH role_name IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN
                        EXECUTE format('REVOKE ALL ON TABLE legal.{table} FROM %I', role_name);
                    END IF;
                END LOOP;
            END $$
        """)
    for table in ("reference_snapshots", "reference_observations"):
        op.execute(f"""
            CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON legal.{table}
            FOR EACH ROW EXECUTE FUNCTION legal.reject_snapshot_mutation()
        """)


def downgrade() -> None:
    op.drop_table("reference_observations", schema="legal")
    op.drop_table("reference_snapshots", schema="legal")
    op.drop_table("reference_sources", schema="legal")
