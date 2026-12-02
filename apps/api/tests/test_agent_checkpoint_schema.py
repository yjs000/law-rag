from uuid import uuid4

import pytest
from alembic import command
from conftest import migration_config
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from test_conversation_schema import records


def test_explicit_schema_has_pinned_ledger_private_rights_and_reversible_migration(engine):
    with engine.begin() as connection:
        _, conversation, message = records(connection)
        execution = uuid4()
        connection.execute(
            text("""INSERT INTO chat.runs(request_id,conversation_id,user_message_id,state)
            VALUES(:id,:conversation,:message,'running')"""),
            {"id": execution, "conversation": conversation, "message": message},
        )
        rows = connection.execute(
            text("""SELECT c.relname,c.relrowsecurity FROM pg_class c
            JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='chat_checkpoint'
            AND c.relkind='r'""")
        ).all()
        assert len(rows) == 5 and all(row.relrowsecurity for row in rows)
        assert (
            connection.scalar(text("SELECT count(*) FROM chat_checkpoint.checkpoint_migrations"))
            == 10
        )
        assert (
            connection.scalar(text("SELECT max(v) FROM chat_checkpoint.checkpoint_migrations")) == 9
        )
        assert (
            connection.scalar(
                text("""SELECT is_nullable FROM information_schema.columns
            WHERE table_schema='chat_checkpoint' AND table_name='checkpoint_blobs'
            AND column_name='blob'""")
            )
            == "YES"
        )
        assert (
            connection.scalar(
                text("""SELECT count(*) FROM pg_namespace n,
            LATERAL aclexplode(n.nspacl) a WHERE n.nspname='chat_checkpoint'
            AND a.grantee=0""")
            )
            == 0
        )
        command.downgrade(migration_config(connection), "0013")
        assert (
            connection.scalar(
                text("SELECT count(*) FROM chat.runs WHERE request_id=:id"), {"id": execution}
            )
            == 1
        )
        assert (
            connection.scalar(
                text("SELECT count(*) FROM pg_namespace WHERE nspname='chat_checkpoint'")
            )
            == 0
        )
        command.upgrade(migration_config(connection), "head")
        assert connection.scalar(text("SELECT count(*) FROM chat_checkpoint.threads")) == 0
        assert (
            connection.scalar(
                text("SELECT count(*) FROM chat.runs WHERE request_id=:id"), {"id": execution}
            )
            == 1
        )


def test_browser_role_cannot_read_any_checkpoint_storage(connection):
    connection.execute(text("CREATE ROLE rag_p2_checkpoint_schema_probe NOLOGIN"))
    for table in (
        "threads",
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
        "checkpoint_migrations",
    ):
        with pytest.raises(DBAPIError) as failure, connection.begin_nested():
            connection.execute(text("SET LOCAL ROLE rag_p2_checkpoint_schema_probe"))
            connection.execute(text(f"SELECT * FROM chat_checkpoint.{table}"))
        assert failure.value.orig.sqlstate == "42501"
