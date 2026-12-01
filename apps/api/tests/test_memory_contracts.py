import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from test_conversation_schema import records

from law_rag_api.memory_contracts import MemoryVersion, OriginalRecord, verify_original


def memory(conversation=None, message=None, **updates):
    value = {
        "memory_id": uuid4(),
        "conversation_id": conversation or uuid4(),
        "fact_key": "region",
        "version": 1,
        "supersedes_version": None,
        "kind": "unconfirmed_information",
        "status": "unconfirmed",
        "value": "원래 발언",
        "source": {
            "message_id": message or uuid4(),
            "role": "user",
            "path": ["question"],
            "start": 0,
            "end": 5,
            "quote": "원래 발언",
        },
        "created_at": datetime.now(UTC),
    }
    return value | updates


def insert(connection, values):
    v = MemoryVersion.model_validate(values)
    params = v.model_dump(exclude={"source", "created_at"}) | {
        "source_message_id": v.source.message_id,
        "source_role": v.source.role,
        "source_path": json.dumps(v.source.path),
        "span_start": v.source.start,
        "span_end": v.source.end,
        "quote": v.source.quote,
    }
    connection.execute(
        text("""INSERT INTO chat.memory_versions(
        memory_id,version,conversation_id,fact_key,supersedes_version,kind,status,value,
        source_message_id,source_role,source_path,span_start,span_end,quote,confirmed_by_message_id)
        VALUES(:memory_id,:version,:conversation_id,:fact_key,:supersedes_version,:kind,:status,:value,
        :source_message_id,:source_role,:source_path,:span_start,:span_end,:quote,:confirmed_by_message_id)
    """),
        params,
    )
    return v


def test_original_message_can_be_retraced_without_promoting_it():
    v = MemoryVersion.model_validate(memory())
    original = OriginalRecord(
        message_id=v.source.message_id,
        conversation_id=v.conversation_id,
        role="user",
        payload={"question": "원래 발언"},
    )
    verify_original(v, original)
    assert v.status == "unconfirmed"
    with pytest.raises(ValueError, match="another record"):
        verify_original(v, original.model_copy(update={"conversation_id": uuid4()}))
    with pytest.raises(ValueError, match="does not match"):
        verify_original(v, original.model_copy(update={"payload": {"question": "바뀐 발언"}}))


@pytest.mark.parametrize(
    "updates",
    [
        {"kind": "confirmed_fact", "status": "confirmed"},
        {"version": 3, "supersedes_version": 1},
        {"kind": "model_inference"},
        {"status": "confirmed", "confirmed_by_message_id": uuid4()},
        {"confirmed_by_message_id": uuid4()},
    ],
)
def test_invalid_confirmation_and_version_contract_is_rejected(updates):
    with pytest.raises(ValidationError):
        MemoryVersion.model_validate(memory(**updates))


def test_scoped_provenance_chain_and_user_confirmation_are_kept_in_db(connection):
    owner, conversation, message = records(connection)
    v = insert(connection, memory(conversation, message))
    confirmation = connection.scalar(
        text("""INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
        VALUES(:id,2,'user','{"value":"원래 발언","action":"confirm"}') RETURNING message_id"""),
        {"id": conversation},
    )
    confirmed = v.model_dump() | {
        "version": 2,
        "supersedes_version": 1,
        "kind": "confirmed_fact",
        "status": "confirmed",
        "confirmed_by_message_id": confirmation,
    }
    insert(connection, confirmed)
    rows = connection.execute(
        text(
            "SELECT version,status FROM chat.memory_versions WHERE memory_id=:id ORDER BY version"
        ),
        {"id": v.memory_id},
    ).all()
    assert rows == [(1, "unconfirmed"), (2, "confirmed")]
    with pytest.raises(DBAPIError), connection.begin_nested():
        connection.execute(
            text("UPDATE chat.memory_versions SET value='바꾼 값' WHERE memory_id=:id"),
            {"id": v.memory_id},
        )
    connection.execute(text("DELETE FROM chat.owners WHERE owner_id=:id"), {"id": owner})
    assert (
        connection.scalar(
            text("SELECT count(*) FROM chat.memory_versions WHERE memory_id=:id"),
            {"id": v.memory_id},
        )
        == 0
    )


def test_db_rejects_mismatched_quote_and_other_conversation_source(connection):
    _, conversation, message = records(connection)
    value = memory(conversation, message)
    value["source"] = value["source"] | {"quote": "위조 인용"}
    with pytest.raises(IntegrityError), connection.begin_nested():
        insert(connection, value)
    _, other, _ = records(connection)
    with pytest.raises(IntegrityError), connection.begin_nested():
        insert(connection, memory(other, message))


def test_model_inference_needs_user_message_for_confirmation_even_in_raw_sql(connection):
    _, conversation, message = records(connection)
    v = insert(connection, memory(conversation, message))
    # Bypass Pydantic to verify the database enforces explicit confirmation independently.
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(
            text("""INSERT INTO chat.memory_versions(
            memory_id,version,conversation_id,fact_key,kind,status,value,
            source_message_id,source_role,source_path,span_start,span_end,quote)
            SELECT :id,1,conversation_id,fact_key,'confirmed_fact','confirmed',value,
                source_message_id,source_role,source_path,span_start,span_end,quote
            FROM chat.memory_versions WHERE memory_id=:old
        """),
            {"id": uuid4(), "old": v.memory_id},
        )


def test_missing_predecessor_and_duplicate_version_are_rejected(connection):
    _, conversation, message = records(connection)
    v = insert(connection, memory(conversation, message))
    with pytest.raises(IntegrityError), connection.begin_nested():
        insert(connection, v.model_dump())
    with pytest.raises(IntegrityError), connection.begin_nested():
        insert(connection, v.model_dump() | {"version": 3, "supersedes_version": 2})
