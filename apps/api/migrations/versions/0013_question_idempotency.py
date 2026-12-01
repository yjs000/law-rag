"""Bind recorded submissions to an immutable conversation-scoped client key.

Revision ID: 0013
Revises: 0012
"""

from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""ALTER TABLE chat.runs
        ADD COLUMN client_key uuid,
        ADD COLUMN input_fingerprint text,
        ADD CONSTRAINT run_key_pair CHECK (
            (client_key IS NULL AND input_fingerprint IS NULL) OR
            (client_key IS NOT NULL AND input_fingerprint IS NOT NULL
                AND input_fingerprint ~ '^[0-9a-f]{64}$')),
        ADD CONSTRAINT run_conversation_key UNIQUE (conversation_id,client_key)""")
    op.execute("""CREATE FUNCTION chat.preserve_run_key() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF NEW.client_key IS DISTINCT FROM OLD.client_key OR
                NEW.input_fingerprint IS DISTINCT FROM OLD.input_fingerprint THEN
                RAISE EXCEPTION 'run key is immutable' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END $$""")
    op.execute("""CREATE TRIGGER preserve_run_key BEFORE UPDATE ON chat.runs
        FOR EACH ROW EXECUTE FUNCTION chat.preserve_run_key()""")
    op.execute("REVOKE ALL ON FUNCTION chat.preserve_run_key() FROM PUBLIC")


def downgrade() -> None:
    op.execute("DROP TRIGGER preserve_run_key ON chat.runs")
    op.execute("DROP FUNCTION chat.preserve_run_key()")
    op.execute("""ALTER TABLE chat.runs DROP CONSTRAINT run_conversation_key,
        DROP CONSTRAINT run_key_pair, DROP COLUMN client_key, DROP COLUMN input_fingerprint""")
