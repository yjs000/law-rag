"""Keep the first vector and provenance for a stable chunk identifier.

Revision ID: 0006
Revises: 0005
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE FUNCTION retrieval.preserve_chunk() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, public, extensions AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'indexed chunks cannot be deleted';
            END IF;
            IF NEW IS DISTINCT FROM OLD THEN
                RAISE EXCEPTION 'immutable chunk conflict';
            END IF;
            RETURN NULL;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER preserve_chunk BEFORE UPDATE OR DELETE ON retrieval.chunks
        FOR EACH ROW EXECUTE FUNCTION retrieval.preserve_chunk()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER preserve_chunk ON retrieval.chunks")
    op.execute("DROP FUNCTION retrieval.preserve_chunk()")
