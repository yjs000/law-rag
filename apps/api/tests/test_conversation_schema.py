import json
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError


def records(connection):
    owner = connection.scalar(
        text("INSERT INTO chat.owners(credential_digest) VALUES(:digest) RETURNING owner_id"),
        {"digest": uuid4().hex * 2},
    )
    conversation = connection.scalar(
        text("""INSERT INTO chat.conversations(owner_id) VALUES(:owner)
             RETURNING conversation_id"""),
        {"owner": owner},
    )
    message = connection.scalar(
        text("""INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
            VALUES(:conversation,1,'user',:payload) RETURNING message_id"""),
        {"conversation": conversation, "payload": json.dumps({"question": "원래 발언"})},
    )
    return owner, conversation, message


def test_owner_conversation_original_message_and_running_record(connection):
    _, conversation, message = records(connection)
    request = uuid4()
    connection.execute(
        text("""INSERT INTO chat.runs(request_id,conversation_id,user_message_id,state)
             VALUES(:request,:conversation,:message,'running')"""),
        {"request": request, "conversation": conversation, "message": message},
    )
    assert (
        connection.scalar(text("SELECT state FROM chat.runs WHERE request_id=:id"), {"id": request})
        == "running"
    )
    columns = (
        connection.execute(
            text("SELECT column_name FROM information_schema.columns WHERE table_schema='chat'")
        )
        .scalars()
        .all()
    )
    assert "expires_at" not in columns and "token" not in columns


@pytest.mark.parametrize("ordinal", [0, -1, 1])
def test_message_order_rejects_nonpositive_and_duplicate_ordinals(connection, ordinal):
    _, conversation, _ = records(connection)
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(
            text("""INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
                VALUES(:conversation,:ordinal,'assistant','{}')"""),
            {"conversation": conversation, "ordinal": ordinal},
        )


def test_run_cannot_reference_another_conversation_or_assistant_message(connection):
    _, conversation, message = records(connection)
    _, other, _ = records(connection)
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(
            text("""INSERT INTO chat.runs(request_id,conversation_id,user_message_id,state)
                VALUES(:id,:conversation,:message,'running')"""),
            {"id": uuid4(), "conversation": other, "message": message},
        )
    assistant = connection.scalar(
        text("""INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
            VALUES(:conversation,2,'assistant','{}') RETURNING message_id"""),
        {"conversation": conversation},
    )
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(
            text("""INSERT INTO chat.runs(request_id,conversation_id,user_message_id,state)
                VALUES(:id,:conversation,:message,'running')"""),
            {"id": uuid4(), "conversation": conversation, "message": assistant},
        )


@pytest.mark.parametrize("state", ["completed", "failed", "cancelled"])
def test_terminal_state_requires_matching_event_and_request_id(connection, state):
    _, conversation, message = records(connection)
    request = uuid4()
    sql = text("""INSERT INTO chat.runs(
            request_id,conversation_id,user_message_id,state,finished_at,terminal_event)
        VALUES(:id,:conversation,:message,:state,clock_timestamp(),:event)""")
    params = {"id": request, "conversation": conversation, "message": message, "state": state}
    for event in [None, "{}", json.dumps({"event": state, "request_id": str(uuid4())})]:
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(sql, params | {"event": event})
    connection.execute(
        sql, params | {"event": json.dumps({"event": state, "request_id": str(request)})}
    )


def test_original_messages_cannot_be_updated_but_explicit_owner_delete_cascades(connection):
    owner, _, message = records(connection)
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("UPDATE chat.messages SET payload='{}' WHERE message_id=:id"), {"id": message}
        )
    connection.execute(text("DELETE FROM chat.owners WHERE owner_id=:id"), {"id": owner})
    assert (
        connection.scalar(
            text("SELECT count(*) FROM chat.messages WHERE message_id=:id"), {"id": message}
        )
        == 0
    )


def test_all_private_tables_enable_rls_without_public_policy(connection):
    rows = connection.execute(
        text("""SELECT relname,relrowsecurity FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='chat' AND c.relkind='r'""")
    ).all()
    assert {name for name, enabled in rows if enabled} == {
        "owners",
        "conversations",
        "messages",
        "runs",
        "memory_versions",
    }
    assert connection.scalar(text("SELECT count(*) FROM pg_policies WHERE schemaname='chat'")) == 0


def test_final_result_cannot_be_replaced_or_restarted_and_owner_delete_removes_run(connection):
    owner, conversation, message = records(connection)
    request = uuid4()
    params = {"id": request, "conversation": conversation, "message": message}
    connection.execute(
        text("""INSERT INTO chat.runs(
        request_id,conversation_id,user_message_id,state)
        VALUES(:id,:conversation,:message,'running')
    """),
        params,
    )
    connection.execute(
        text("""UPDATE chat.runs SET state='failed',finished_at=clock_timestamp(),
        terminal_event=jsonb_build_object('event','failed','request_id',request_id::text)
        WHERE request_id=:id"""),
        params,
    )
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("""UPDATE chat.runs SET state='running',finished_at=NULL,
            terminal_event=NULL WHERE request_id=:id"""),
            params,
        )
    connection.execute(text("DELETE FROM chat.owners WHERE owner_id=:id"), {"id": owner})
    assert (
        connection.scalar(text("SELECT count(*) FROM chat.runs WHERE request_id=:id"), params) == 0
    )


def test_conversation_migration_down_and_up_preserves_legal_sources(engine):
    from alembic import command
    from conftest import migration_config

    with engine.begin() as connection:
        connection.execute(text("INSERT INTO legal.law_sources(source_id) VALUES('109')"))
        command.downgrade(migration_config(connection), "0010")
        assert connection.scalar(text("SELECT to_regclass('chat.owners')")) is None
        assert (
            connection.scalar(text("SELECT source_id FROM legal.law_sources WHERE source_id='109'"))
            == "109"
        )
        command.upgrade(migration_config(connection), "head")
        assert connection.scalar(text("SELECT count(*) FROM chat.owners")) == 0
        connection.execute(text("DELETE FROM legal.law_sources WHERE source_id='109'"))
