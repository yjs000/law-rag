"""Private pinned checkpoint storage, bound to an existing owned execution.

Revision ID: 0014
Revises: 0013
"""

from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA chat_checkpoint")
    op.execute("REVOKE ALL ON SCHEMA chat_checkpoint FROM PUBLIC")
    op.execute("""ALTER TABLE chat.runs ADD CONSTRAINT runs_request_conversation
        UNIQUE(request_id,conversation_id)""")
    op.execute("""CREATE TABLE chat_checkpoint.threads (
        thread_id text PRIMARY KEY,
        request_id uuid NOT NULL UNIQUE,
        conversation_id uuid NOT NULL,
        created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        CHECK (thread_id='run:' || request_id::text),
        FOREIGN KEY(request_id,conversation_id)
            REFERENCES chat.runs(request_id,conversation_id) ON DELETE CASCADE
    )""")
    op.execute("""CREATE TABLE chat_checkpoint.checkpoint_migrations (v integer PRIMARY KEY)""")
    op.execute("""CREATE TABLE chat_checkpoint.checkpoints (
        thread_id text NOT NULL REFERENCES chat_checkpoint.threads ON DELETE CASCADE,
        checkpoint_ns text NOT NULL DEFAULT '', checkpoint_id text NOT NULL,
        parent_checkpoint_id text, type text, checkpoint jsonb NOT NULL,
        metadata jsonb NOT NULL DEFAULT '{}',
        PRIMARY KEY(thread_id,checkpoint_ns,checkpoint_id)
    )""")
    op.execute("""CREATE TABLE chat_checkpoint.checkpoint_blobs (
        thread_id text NOT NULL REFERENCES chat_checkpoint.threads ON DELETE CASCADE,
        checkpoint_ns text NOT NULL DEFAULT '', channel text NOT NULL,
        version text NOT NULL, type text NOT NULL, blob bytea,
        PRIMARY KEY(thread_id,checkpoint_ns,channel,version)
    )""")
    op.execute("""CREATE TABLE chat_checkpoint.checkpoint_writes (
        thread_id text NOT NULL REFERENCES chat_checkpoint.threads ON DELETE CASCADE,
        checkpoint_ns text NOT NULL DEFAULT '', checkpoint_id text NOT NULL,
        task_id text NOT NULL, idx integer NOT NULL, channel text NOT NULL,
        type text, blob bytea NOT NULL, task_path text NOT NULL DEFAULT '',
        PRIMARY KEY(thread_id,checkpoint_ns,checkpoint_id,task_id,idx)
    )""")
    # Equivalent to pinned checkpoint-postgres 3.2.1 migrations 0..9. Ordinary
    # indexes are transactional; no concurrent DDL or library setup runs at runtime.
    for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
        op.execute(f"CREATE INDEX {table}_thread_id_idx ON chat_checkpoint.{table}(thread_id)")
    op.execute("INSERT INTO chat_checkpoint.checkpoint_migrations(v) SELECT generate_series(0,9)")
    for table in (
        "threads",
        "checkpoint_migrations",
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
    ):
        op.execute(f"ALTER TABLE chat_checkpoint.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"REVOKE ALL ON TABLE chat_checkpoint.{table} FROM PUBLIC")
    op.execute("""DO $$ DECLARE role_name text; BEGIN
        FOREACH role_name IN ARRAY ARRAY['anon','authenticated'] LOOP
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname=role_name) THEN
                EXECUTE format('REVOKE ALL ON SCHEMA chat_checkpoint FROM %I',role_name);
                EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA chat_checkpoint '
                    'FROM %I',role_name);
            END IF;
        END LOOP;
    END $$""")


def downgrade() -> None:
    for table in (
        "checkpoint_writes",
        "checkpoint_blobs",
        "checkpoints",
        "checkpoint_migrations",
        "threads",
    ):
        op.execute(f"DROP TABLE chat_checkpoint.{table}")
    op.execute("DROP SCHEMA chat_checkpoint")
    op.execute("ALTER TABLE chat.runs DROP CONSTRAINT runs_request_conversation")
