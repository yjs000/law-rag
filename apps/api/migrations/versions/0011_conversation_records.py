"""Private anonymous ownership, original messages and execution records.

Revision ID: 0011
Revises: 0010
"""

from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA chat")
    op.execute("REVOKE ALL ON SCHEMA chat FROM PUBLIC")
    op.execute("""
        CREATE TABLE chat.owners (
            owner_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            credential_digest text NOT NULL UNIQUE
                CHECK (credential_digest ~ '^[0-9a-f]{64}$'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("""
        CREATE TABLE chat.conversations (
            conversation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            owner_id uuid NOT NULL REFERENCES chat.owners(owner_id) ON DELETE CASCADE,
            created_at timestamptz NOT NULL DEFAULT clock_timestamp()
        )
    """)
    op.execute("CREATE INDEX conversations_owner ON chat.conversations(owner_id, created_at)")
    op.execute("""
        CREATE TABLE chat.messages (
            message_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            conversation_id uuid NOT NULL
                REFERENCES chat.conversations(conversation_id) ON DELETE CASCADE,
            ordinal bigint NOT NULL CHECK (ordinal > 0),
            role text NOT NULL CHECK (role IN ('user','assistant')),
            payload jsonb NOT NULL CHECK (jsonb_typeof(payload)='object'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            UNIQUE (conversation_id, ordinal),
            UNIQUE (conversation_id, message_id, role)
        )
    """)
    op.execute("""
        CREATE TABLE chat.runs (
            request_id uuid PRIMARY KEY,
            conversation_id uuid NOT NULL
                REFERENCES chat.conversations(conversation_id) ON DELETE CASCADE,
            user_message_id uuid NOT NULL,
            user_message_role text NOT NULL DEFAULT 'user' CHECK (user_message_role='user'),
            state text NOT NULL CHECK (state IN ('running','completed','failed','cancelled')),
            started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            finished_at timestamptz,
            terminal_event jsonb,
            UNIQUE (conversation_id, user_message_id),
            FOREIGN KEY (conversation_id, user_message_id, user_message_role)
                REFERENCES chat.messages(conversation_id, message_id, role) ON DELETE CASCADE,
            CHECK ((
                (state='running' AND finished_at IS NULL AND terminal_event IS NULL)
                OR
                (state<>'running' AND finished_at IS NOT NULL AND finished_at >= started_at
                    AND jsonb_typeof(terminal_event)='object'
                    AND terminal_event->>'event'=state
                    AND terminal_event->>'request_id'=request_id::text)
            ) IS TRUE)
        )
    """)
    op.execute("CREATE INDEX runs_conversation ON chat.runs(conversation_id, started_at)")
    op.execute("""
        CREATE FUNCTION chat.preserve_original_message() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION 'original messages are immutable';
        END $$
    """)
    op.execute("""
        CREATE TRIGGER preserve_original_message BEFORE UPDATE ON chat.messages
        FOR EACH ROW EXECUTE FUNCTION chat.preserve_original_message()
    """)
    op.execute("""
        CREATE FUNCTION chat.preserve_run_identity() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            IF OLD.state <> 'running' OR
                (NEW.request_id,NEW.conversation_id,NEW.user_message_id,
                 NEW.user_message_role,NEW.started_at) IS DISTINCT FROM
                (OLD.request_id,OLD.conversation_id,OLD.user_message_id,
                 OLD.user_message_role,OLD.started_at) THEN
                RAISE EXCEPTION 'run identity and final result are immutable';
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER preserve_run_identity BEFORE UPDATE ON chat.runs
        FOR EACH ROW EXECUTE FUNCTION chat.preserve_run_identity()
    """)
    for table in ("owners", "conversations", "messages", "runs"):
        op.execute(f"ALTER TABLE chat.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON chat.{table} FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION chat.preserve_original_message() FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION chat.preserve_run_identity() FROM PUBLIC")
    op.execute("""
        DO $$ DECLARE role_name text; BEGIN
            FOREACH role_name IN ARRAY ARRAY['anon','authenticated'] LOOP
                IF EXISTS (SELECT FROM pg_roles WHERE rolname=role_name) THEN
                    EXECUTE format('REVOKE ALL ON SCHEMA chat FROM %I',role_name);
                    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA chat FROM %I',role_name);
                    EXECUTE format('REVOKE ALL ON ALL FUNCTIONS IN SCHEMA chat FROM %I',role_name);
                END IF;
            END LOOP;
        END $$
    """)


def downgrade() -> None:
    # Explicit migration only. No startup/age-based cleanup or checkpoint ownership here.
    op.execute("DROP TABLE chat.runs")
    op.execute("DROP TABLE chat.messages")
    op.execute("DROP TABLE chat.conversations")
    op.execute("DROP TABLE chat.owners")
    op.execute("DROP FUNCTION chat.preserve_original_message()")
    op.execute("DROP FUNCTION chat.preserve_run_identity()")
    op.execute("DROP SCHEMA chat")
