"""Append-only, scoped memory provenance and explicit confirmation history.

Revision ID: 0012
Revises: 0011
"""

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE chat.memory_versions (
            memory_id uuid NOT NULL,
            version integer NOT NULL CHECK (version>=1),
            conversation_id uuid NOT NULL
                REFERENCES chat.conversations(conversation_id) ON DELETE CASCADE,
            fact_key text NOT NULL CHECK (fact_key ~ '^[A-Za-z][A-Za-z0-9_]{0,63}$'),
            supersedes_version integer,
            kind text NOT NULL CHECK (kind IN
                ('unconfirmed_information','model_inference','confirmed_fact')),
            status text NOT NULL CHECK (status IN ('unconfirmed','confirmed','retracted')),
            value text NOT NULL CHECK (length(value) BETWEEN 1 AND 2000 AND btrim(value)<>''),
            source_message_id uuid NOT NULL,
            source_role text NOT NULL,
            source_path jsonb NOT NULL CHECK (
                jsonb_typeof(source_path)='array'
                AND jsonb_array_length(source_path) BETWEEN 1 AND 8),
            span_start integer NOT NULL CHECK (span_start>=0),
            span_end integer NOT NULL CHECK (span_end>span_start),
            quote text NOT NULL CHECK (length(quote)=span_end-span_start
                AND length(quote) BETWEEN 1 AND 2000 AND btrim(quote)<>''),
            confirmed_by_message_id uuid,
            confirmation_role text NOT NULL DEFAULT 'user' CHECK (confirmation_role='user'),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (memory_id,version),
            UNIQUE (conversation_id,memory_id,version),
            FOREIGN KEY (conversation_id,memory_id,supersedes_version)
                REFERENCES chat.memory_versions(conversation_id,memory_id,version)
                ON DELETE CASCADE,
            FOREIGN KEY (conversation_id,source_message_id,source_role)
                REFERENCES chat.messages(conversation_id,message_id,role) ON DELETE CASCADE,
            FOREIGN KEY (conversation_id,confirmed_by_message_id,confirmation_role)
                REFERENCES chat.messages(conversation_id,message_id,role) ON DELETE CASCADE,
            CHECK (((version=1 AND supersedes_version IS NULL)
                 OR (version>1 AND supersedes_version=version-1)) IS TRUE),
            CHECK ((status='unconfirmed' AND confirmed_by_message_id IS NULL)
                 OR (status IN ('confirmed','retracted') AND confirmed_by_message_id IS NOT NULL)),
            CHECK (status='retracted' OR ((kind='confirmed_fact')=(status='confirmed'))),
            CHECK (kind<>'model_inference' OR source_role='assistant'),
            CHECK (kind<>'unconfirmed_information' OR source_role='user')
        )
    """)
    op.execute(
        """CREATE INDEX memory_conversation
        ON chat.memory_versions(conversation_id,memory_id,version DESC)"""
    )
    op.execute("""
        CREATE FUNCTION chat.verify_memory_provenance() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE original jsonb; keys text[]; previous chat.memory_versions;
        BEGIN
            IF jsonb_typeof(NEW.source_path)<>'array' OR EXISTS (
                SELECT FROM jsonb_array_elements(NEW.source_path) AS entry
                WHERE NOT (
                    (jsonb_typeof(entry)='string' AND length(entry #>> '{}') BETWEEN 1 AND 128)
                    OR (jsonb_typeof(entry)='number' AND entry::text ~ '^(0|[1-9][0-9]*)$')
                )
            ) THEN
                RAISE EXCEPTION 'invalid memory path' USING ERRCODE='23514';
            END IF;
            SELECT payload INTO original FROM chat.messages
                WHERE conversation_id=NEW.conversation_id AND message_id=NEW.source_message_id;
            SELECT array_agg(value ORDER BY ordinality) INTO keys
                FROM jsonb_array_elements_text(NEW.source_path) WITH ORDINALITY;
            IF jsonb_typeof(original #> keys) IS DISTINCT FROM 'string' OR
                substring(original #>> keys FROM NEW.span_start+1 FOR NEW.span_end-NEW.span_start)
                    IS DISTINCT FROM NEW.quote THEN
                RAISE EXCEPTION 'memory provenance mismatch' USING ERRCODE='23514';
            END IF;
            IF NEW.version>1 THEN
                SELECT * INTO previous FROM chat.memory_versions
                    WHERE memory_id=NEW.memory_id AND version=NEW.supersedes_version;
                IF previous.fact_key IS DISTINCT FROM NEW.fact_key OR
                    previous.status='retracted' OR
                    (previous.status='confirmed' AND NEW.status='unconfirmed') OR
                    (NEW.confirmed_by_message_id IS NOT NULL AND
                        NEW.confirmed_by_message_id=previous.confirmed_by_message_id) THEN
                    RAISE EXCEPTION 'invalid memory transition' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NEW;
        END $$
    """)
    op.execute("""
        CREATE TRIGGER verify_memory_provenance BEFORE INSERT ON chat.memory_versions
        FOR EACH ROW EXECUTE FUNCTION chat.verify_memory_provenance()
    """)
    op.execute("""
        CREATE TRIGGER preserve_memory_version BEFORE UPDATE ON chat.memory_versions
        FOR EACH ROW EXECUTE FUNCTION chat.preserve_original_message()
    """)
    op.execute("ALTER TABLE chat.memory_versions ENABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON chat.memory_versions FROM PUBLIC")
    op.execute("REVOKE ALL ON FUNCTION chat.verify_memory_provenance() FROM PUBLIC")
    op.execute("""
        DO $$ DECLARE role_name text; BEGIN
            FOREACH role_name IN ARRAY ARRAY['anon','authenticated'] LOOP
                IF EXISTS (SELECT FROM pg_roles WHERE rolname=role_name) THEN
                    EXECUTE format('REVOKE ALL ON chat.memory_versions FROM %I',role_name);
                    EXECUTE format(
                        'REVOKE ALL ON FUNCTION chat.verify_memory_provenance() FROM %I',role_name);
                END IF;
            END LOOP;
        END $$
    """)


def downgrade() -> None:
    op.execute("DROP TABLE chat.memory_versions")
    op.execute("DROP FUNCTION chat.verify_memory_provenance()")
