"""Separate reference vectors and complete immutable-source manifests.

Revision ID: 0010
Revises: 0009
"""

from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SET LOCAL search_path=pg_catalog,public,extensions")
    op.create_unique_constraint(
        "uq_reference_snapshot_identity",
        "reference_snapshots",
        ["snapshot_id", "source_key", "version_key"],
        schema="legal",
    )
    op.execute("""
        CREATE TABLE retrieval.reference_chunks (
            langchain_id uuid PRIMARY KEY,
            content text NOT NULL CHECK (length(content) BETWEEN 1 AND 4000 AND btrim(content)<>''),
            embedding vector(4096) NOT NULL,
            langchain_metadata jsonb NOT NULL CHECK (jsonb_typeof(langchain_metadata)='object'),
            embedding_spec text NOT NULL CHECK (
                embedding_spec='nvidia/nemotron-3.5-embed-8b|4096|passage-query|v1'
            ),
            version_id uuid NOT NULL,
            snapshot_id uuid NOT NULL
                REFERENCES legal.reference_snapshots(snapshot_id) ON DELETE RESTRICT
        )
    """)
    op.execute(
        "CREATE INDEX reference_chunks_snapshot_id ON retrieval.reference_chunks(snapshot_id)"
    )
    op.execute("""
        CREATE TRIGGER preserve_reference_chunk
        BEFORE UPDATE OR DELETE ON retrieval.reference_chunks
        FOR EACH ROW EXECUTE FUNCTION retrieval.preserve_chunk()
    """)
    op.execute("""
        CREATE TABLE retrieval.published_references (
            version_id uuid PRIMARY KEY,
            source_key text NOT NULL,
            version_key text NOT NULL,
            snapshot_id uuid NOT NULL,
            embedding_spec text NOT NULL CHECK (
                embedding_spec='nvidia/nemotron-3.5-embed-8b|4096|passage-query|v1'
            ),
            chunk_schema text NOT NULL CHECK (length(chunk_schema) BETWEEN 1 AND 128),
            max_chars integer NOT NULL CHECK (max_chars BETWEEN 32 AND 4000),
            overlap integer NOT NULL CHECK (overlap>=0 AND overlap<max_chars/2),
            chunk_ids uuid[] NOT NULL CHECK (array_position(chunk_ids,NULL) IS NULL),
            chunk_count integer NOT NULL CHECK (
                chunk_count BETWEEN 1 AND 20000 AND cardinality(chunk_ids)=chunk_count
            ),
            manifest_sha256 text NOT NULL CHECK (manifest_sha256 ~ '^[a-f0-9]{64}$'),
            source_checked_at timestamptz NOT NULL,
            unprocessed jsonb NOT NULL CHECK (jsonb_typeof(unprocessed)='object'),
            published_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            FOREIGN KEY(snapshot_id,source_key,version_key)
                REFERENCES legal.reference_snapshots(snapshot_id,source_key,version_key)
                ON DELETE RESTRICT
        )
    """)
    for table in ("reference_chunks", "published_references"):
        op.execute(f"ALTER TABLE retrieval.{table} ENABLE ROW LEVEL SECURITY")
    op.execute("""
        CREATE VIEW retrieval.published_reference_chunks WITH (security_invoker=true) AS
        WITH complete AS MATERIALIZED (
            SELECT p.* FROM retrieval.published_references p WHERE (
                SELECT count(*) FROM retrieval.reference_chunks c WHERE c.version_id=p.version_id
                    AND c.snapshot_id=p.snapshot_id AND c.embedding_spec=p.embedding_spec
                    AND c.langchain_id=ANY(p.chunk_ids)
            )=p.chunk_count
        )
        SELECT c.*,p.source_checked_at,p.published_at
        FROM complete p JOIN retrieval.reference_chunks c ON c.version_id=p.version_id
            AND c.snapshot_id=p.snapshot_id AND c.embedding_spec=p.embedding_spec
            AND c.langchain_id=ANY(p.chunk_ids)
    """)
    op.execute(
        "REVOKE ALL ON retrieval.reference_chunks,retrieval.published_references,"
        "retrieval.published_reference_chunks FROM PUBLIC"
    )
    op.execute("""
        DO $$ DECLARE role_name text; BEGIN
            FOREACH role_name IN ARRAY ARRAY['anon','authenticated'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN
                    EXECUTE format('REVOKE ALL ON retrieval.reference_chunks,'
                        'retrieval.published_references,retrieval.published_reference_chunks'
                        ' FROM %I',role_name);
                END IF;
            END LOOP;
        END $$
    """)


def downgrade() -> None:
    op.execute("DROP VIEW retrieval.published_reference_chunks")
    op.execute("DROP TABLE retrieval.published_references")
    op.execute("DROP TABLE retrieval.reference_chunks")
    op.drop_constraint(
        "uq_reference_snapshot_identity", "reference_snapshots", schema="legal", type_="unique"
    )
