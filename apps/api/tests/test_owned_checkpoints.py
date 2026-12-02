import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TypedDict
from uuid import UUID, uuid4

import pytest
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import SecretStr, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from test_anonymous_ownership import ORIGIN, api, auth, issue
from test_conversation_routes import create

from law_rag_api.errors import PublicHTTPError
from law_rag_api.owned_checkpoints import (
    AgentCheckpointState,
    OwnedCheckpointSaver,
    bind_checkpoint_run,
    thread_id,
)
from law_rag_api.settings import Settings


def config():
    return Settings(_env_file=None, database_url=os.environ["TEST_DATABASE_URL"])


def seed(client, engine):
    token = issue(client)
    conversation = UUID(create(client, token))
    execution = uuid4()
    with engine.begin() as connection:
        message = connection.scalar(
            text("""INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
            VALUES(:conversation,1,'user','{"question":"합성 조건"}') RETURNING message_id"""),
            {"conversation": conversation},
        )
        connection.execute(
            text("""INSERT INTO chat.runs(request_id,conversation_id,user_message_id,state)
            VALUES(:execution,:conversation,:message,'running')"""),
            {"execution": execution, "conversation": conversation, "message": message},
        )
    authorization = SecretStr("Bearer " + token)
    asyncio.run(bind_checkpoint_run(config(), authorization, conversation, execution))
    return token, conversation, execution


def state(conversation, execution):
    return AgentCheckpointState(
        conversation_id=conversation,
        execution_id=execution,
        state_version=1,
        status="waiting",
        data={"question": "합성 조건🌞"},
    ).model_dump(mode="json")


class Channels(TypedDict):
    state: dict


def graph(saver, on_node=None):
    def ask(value):
        if on_node is not None:
            on_node()
        current = AgentCheckpointState.model_validate(value["state"])
        result = interrupt({"kind": "fact_check", "question": current.data["question"]})
        next_state = current.model_copy(
            update={
                "status": "completed",
                "state_version": current.state_version + 1,
                "data": current.data | {"answer": result},
            }
        )
        return {"state": next_state.model_dump(mode="json")}

    builder = StateGraph(Channels)
    builder.add_node("ask", ask)
    builder.add_edge(START, "ask")
    builder.add_edge("ask", END)
    return builder.compile(checkpointer=saver)


def test_persisted_interrupt_survives_a_new_process_and_connections_are_not_held(
    engine, monkeypatch
):
    from contextlib import asynccontextmanager

    import law_rag_api.owned_checkpoints as module

    original = module.open_checkpoint_saver
    active, seen = [], []

    @asynccontextmanager
    async def tracked(*args, **kwargs):
        async with original(*args, **kwargs) as saver:
            active.append(saver.conn)
            seen.append(saver.conn)
            try:
                yield saver
            finally:
                active.remove(saver.conn)

    monkeypatch.setattr(module, "open_checkpoint_saver", tracked)
    with api() as client:
        token, conversation, execution = seed(client, engine)
        saver = OwnedCheckpointSaver(
            config(), SecretStr("Bearer " + token), conversation, execution
        )

        def no_connection_in_node():
            assert active == [] and all(connection.closed for connection in seen)

        async def save():
            result = await graph(saver, no_connection_in_node).ainvoke(
                {"state": state(conversation, execution)}, saver.config, durability="sync"
            )
            assert result["__interrupt__"] and active == []
            assert all(connection.closed for connection in seen)
            snapshot = await graph(saver).aget_state(saver.config)
            assert snapshot.next == ("ask",) and active == []
            history = saver.alist(saver.config, limit=10)
            assert await anext(history)
            assert active == [] and all(connection.closed for connection in seen)
            await history.aclose()

        asyncio.run(save())
        child = """
import asyncio,json,sys
from uuid import UUID
from pydantic import SecretStr
from langgraph.types import Command
from law_rag_api.settings import Settings
from law_rag_api.owned_checkpoints import OwnedCheckpointSaver
from test_owned_checkpoints import graph
p=json.load(sys.stdin)
async def run():
 s=OwnedCheckpointSaver(
  Settings(_env_file=None,database_url=p['database']),SecretStr('Bearer '+p['token']),
  UUID(p['conversation']),UUID(p['execution']))
 g=graph(s)
 before=await g.aget_state(s.config)
 assert before.next==('ask',)
 result=await g.ainvoke(Command(resume='합성 사용자 확인'),s.config)
 print(json.dumps({'status':result['state']['status'],'answer':result['state']['data']['answer']},ensure_ascii=False))
asyncio.run(run())
"""
        result = subprocess.run(
            [sys.executable, "-c", child],
            input=json.dumps(
                {
                    "database": os.environ["TEST_DATABASE_URL"],
                    "token": token,
                    "conversation": str(conversation),
                    "execution": str(execution),
                }
            ),
            text=True,
            capture_output=True,
            timeout=15,
            env=os.environ
            | {
                "PYTHONPATH": os.pathsep.join(
                    str(path) for path in (Path(__file__).parents[1] / "src", Path(__file__).parent)
                )
            },
        )
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout) == {"status": "completed", "answer": "합성 사용자 확인"}


def test_binding_and_reads_are_scoped_to_real_owner_conversation_and_execution(engine):
    with api() as client:
        token, conversation, execution = seed(client, engine)
        other_token, other, other_execution = seed(client, engine)
        for actor, convo, run in [
            (other_token, conversation, execution),
            (token, other, execution),
            (token, conversation, other_execution),
        ]:
            with pytest.raises(PublicHTTPError) as error:
                asyncio.run(bind_checkpoint_run(config(), SecretStr("Bearer " + actor), convo, run))
            assert error.value.status_code == 404
        saver = OwnedCheckpointSaver(
            config(), SecretStr("Bearer " + token), conversation, execution
        )
        bad = saver.config | {"configurable": {"thread_id": thread_id(other_execution)}}
        with pytest.raises(ValueError, match="scope_mismatch"):
            asyncio.run(saver.aget_tuple(bad))
        foreign = OwnedCheckpointSaver(
            config(), SecretStr("Bearer " + other_token), conversation, execution
        )
        with pytest.raises(PublicHTTPError):
            asyncio.run(foreign.aget_tuple(foreign.config))
        with engine.begin() as connection:
            connection.execute(
                text("DELETE FROM chat_checkpoint.threads WHERE request_id=:id"),
                {"id": other_execution},
            )
            with pytest.raises(IntegrityError) as mismatch, connection.begin_nested():
                connection.execute(
                    text("""INSERT INTO chat_checkpoint.threads(
                    thread_id,request_id,conversation_id)
                    VALUES(:thread,:execution,:conversation)"""),
                    {
                        "thread": thread_id(other_execution),
                        "execution": other_execution,
                        "conversation": conversation,
                    },
                )
            assert mismatch.value.orig.sqlstate == "23503"


def test_bad_state_cannot_be_saved_or_silently_loaded(engine):
    with api() as client:
        token, conversation, execution = seed(client, engine)
        saver = OwnedCheckpointSaver(
            config(), SecretStr("Bearer " + token), conversation, execution
        )
        with pytest.raises(ValidationError):
            AgentCheckpointState.model_validate(
                state(conversation, execution) | {"status": "invented"}
            )
        with pytest.raises(ValidationError):
            AgentCheckpointState.model_validate(
                state(conversation, execution) | {"data": {"huge": "한" * 20000}}
            )
        with pytest.raises(ValueError, match="state_scope"):
            saver._state(state(uuid4(), execution))
        with pytest.raises(ValueError, match="state_scope"):
            saver._state(state(conversation, uuid4()))
        asyncio.run(graph(saver).ainvoke({"state": state(conversation, execution)}, saver.config))
        encoded = saver.serde.dumps_typed(state(uuid4(), execution))
        with engine.begin() as connection:
            connection.execute(
                text("""UPDATE chat_checkpoint.checkpoint_blobs
                SET type=:type,blob=:blob WHERE thread_id=:thread AND channel='state'"""),
                {
                    "thread": thread_id(execution),
                    "type": encoded[0],
                    "blob": encoded[1],
                },
            )
        with pytest.raises(ValueError, match="state_scope"):
            asyncio.run(saver.aget_tuple(saver.config))


def test_explicit_discard_cascades_all_private_state_and_existing_saver_loses_access(engine):
    with api() as client:
        token, conversation, execution = seed(client, engine)
        saver = OwnedCheckpointSaver(
            config(), SecretStr("Bearer " + token), conversation, execution
        )
        asyncio.run(graph(saver).ainvoke({"state": state(conversation, execution)}, saver.config))
        response = client.post(
            "/anonymous-owners/current/discard", json={}, headers=auth(token) | {"Origin": ORIGIN}
        )
        assert response.status_code == 204
        with engine.connect() as connection:
            for table in ("threads", "checkpoints", "checkpoint_blobs", "checkpoint_writes"):
                assert (
                    connection.scalar(
                        text(f"SELECT count(*) FROM chat_checkpoint.{table} WHERE thread_id=:id"),
                        {"id": thread_id(execution)},
                    )
                    == 0
                )
        with pytest.raises(PublicHTTPError):
            asyncio.run(saver.aget_tuple(saver.config))


def test_only_plain_json_state_is_accepted_before_opening_a_connection():
    conversation, execution = uuid4(), uuid4()
    settings = Settings(
        _env_file=None, database_url="postgresql://unused@127.0.0.1/law_rag_test?sslmode=require"
    )
    saver = OwnedCheckpointSaver(settings, SecretStr("Bearer " + "A" * 43), conversation, execution)
    model = AgentCheckpointState.model_validate(state(conversation, execution))
    with pytest.raises(ValueError, match="invalid_checkpoint_json"):
        saver._state(model)
