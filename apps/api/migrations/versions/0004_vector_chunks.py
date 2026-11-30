"""Private PGVectorStore-compatible chunks; exact 4096-dimensional search.

Revision ID: 0004
Revises: 0003
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Do not move an extension already installed by Supabase or another application.
    op.execute("CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public")
    op.execute("CREATE SCHEMA IF NOT EXISTS retrieval")
    op.execute("SET LOCAL search_path = pg_catalog, public, extensions")
    op.create_unique_constraint(
        "uq_snapshot_version_reference",
        "law_snapshots",
        ["snapshot_id", "version_id"],
        schema="legal",
    )
    op.execute("""
        CREATE TABLE retrieval.chunks (
            langchain_id uuid PRIMARY KEY,
            content text NOT NULL CHECK (
                length(content) BETWEEN 1 AND 4000 AND btrim(content) <> ''
            ),
            embedding vector(4096) NOT NULL,
            langchain_metadata jsonb NOT NULL CHECK (jsonb_typeof(langchain_metadata) = 'object'),
            embedding_spec text NOT NULL CHECK (
                embedding_spec = 'nvidia/nemotron-3.5-embed-8b|4096|passage-query|v1'
            ),
            version_id uuid NOT NULL,
            snapshot_id uuid NOT NULL,
            FOREIGN KEY (snapshot_id, version_id)
                REFERENCES legal.law_snapshots (snapshot_id, version_id) ON DELETE RESTRICT
        )
    """)
    op.execute("CREATE INDEX chunks_snapshot_id ON retrieval.chunks (snapshot_id)")
    op.execute("ALTER TABLE retrieval.chunks ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON retrieval.chunks FROM PUBLIC")
    op.execute("REVOKE ALL ON SCHEMA retrieval FROM PUBLIC")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'anon') THEN
                REVOKE ALL ON retrieval.chunks FROM anon;
                REVOKE ALL ON SCHEMA retrieval FROM anon;
            END IF;
            IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'authenticated') THEN
                REVOKE ALL ON retrieval.chunks FROM authenticated;
                REVOKE ALL ON SCHEMA retrieval FROM authenticated;
            END IF;
        END $$
    """)


def downgrade() -> None:
    op.execute("DROP TABLE retrieval.chunks")
    op.drop_constraint(
        "uq_snapshot_version_reference", "law_snapshots", schema="legal", type_="unique"
    )
    # The shared extension/schema may serve unrelated objects. Leave them in place.
