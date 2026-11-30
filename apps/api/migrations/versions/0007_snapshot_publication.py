"""Pin complete, verified chunk manifests for query-facing retrieval.

Revision ID: 0007
Revises: 0006
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE retrieval.published_snapshots (
            version_id uuid PRIMARY KEY REFERENCES legal.law_versions(version_id),
            snapshot_id uuid NOT NULL,
            embedding_spec text NOT NULL CHECK (
                embedding_spec='nvidia/nemotron-3.5-embed-8b|4096|passage-query|v1'
            ),
            chunk_schema text NOT NULL CHECK (length(chunk_schema) BETWEEN 1 AND 128),
            max_chars integer NOT NULL CHECK (max_chars BETWEEN 32 AND 4000),
            overlap integer NOT NULL CHECK (overlap >= 0 AND overlap < max_chars/2),
            chunk_ids uuid[] NOT NULL CHECK (array_position(chunk_ids,NULL) IS NULL),
            chunk_count integer NOT NULL CHECK (
                chunk_count BETWEEN 1 AND 20000 AND cardinality(chunk_ids)=chunk_count
            ),
            manifest_sha256 text NOT NULL CHECK (manifest_sha256 ~ '^[a-f0-9]{64}$'),
            source_checked_at timestamptz NOT NULL,
            current_checked_at timestamptz,
            published_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            FOREIGN KEY (snapshot_id,version_id)
                REFERENCES legal.law_snapshots(snapshot_id,version_id) ON DELETE RESTRICT
        )
    """)
    op.execute("ALTER TABLE retrieval.published_snapshots ENABLE ROW LEVEL SECURITY")
    op.execute("""
        CREATE VIEW retrieval.published_chunks WITH (security_invoker=true) AS
        WITH complete AS MATERIALIZED (
            SELECT p.* FROM retrieval.published_snapshots p
            JOIN legal.law_versions v ON v.version_id=p.version_id
            WHERE v.search_state='ready' AND (
                SELECT count(*) FROM retrieval.chunks c
                WHERE c.version_id=p.version_id AND c.snapshot_id=p.snapshot_id
                    AND c.embedding_spec=p.embedding_spec AND c.langchain_id=ANY(p.chunk_ids)
            )=p.chunk_count
        )
        SELECT c.*,p.source_checked_at,p.current_checked_at,p.published_at
        FROM complete p JOIN retrieval.chunks c
            ON c.version_id=p.version_id AND c.snapshot_id=p.snapshot_id
                AND c.embedding_spec=p.embedding_spec AND c.langchain_id=ANY(p.chunk_ids)
    """)
    op.execute("REVOKE ALL ON retrieval.published_snapshots,retrieval.published_chunks FROM PUBLIC")
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT FROM pg_roles WHERE rolname='anon') THEN
                REVOKE ALL ON retrieval.published_snapshots,retrieval.published_chunks FROM anon;
            END IF;
            IF EXISTS (SELECT FROM pg_roles WHERE rolname='authenticated') THEN
                REVOKE ALL ON retrieval.published_snapshots,retrieval.published_chunks
                    FROM authenticated;
            END IF;
        END $$
    """)


def downgrade() -> None:
    op.execute("DROP VIEW retrieval.published_chunks")
    op.execute("DROP TABLE retrieval.published_snapshots")
