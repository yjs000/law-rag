"""Optional isolated Postgres + real transaction-PgBouncer compatibility suite."""

import asyncio
import os
from importlib.metadata import version
from typing import TypedDict
from uuid import uuid4

import ormsgpack
import pytest
from anyio import CancelScope, sleep
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from psycopg import AsyncConnection
from psycopg.conninfo import conninfo_to_dict
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row
from pydantic import SecretStr

from law_rag_api.checkpoint_storage import (
    TransactionCheckpointSaver,
    checkpoint_serializer,
    open_checkpoint_saver,
)


@pytest.fixture(scope="module")
def urls():
    pool = os.environ.get("CHECKPOINT_TEST_DATABASE_URL")
    direct = os.environ.get("CHECKPOINT_TEST_DIRECT_URL")
    if not pool or not direct:
        pytest.skip("isolated checkpoint database and transaction pooler URLs are required")
    for value in (pool, direct):
        parsed = conninfo_to_dict(value)
        if (
            parsed.get("host") not in {"127.0.0.1", "localhost", "::1"}
            or parsed.get("dbname") != "law_rag_checkpoint_test"
        ):
            pytest.fail("checkpoint probes require the isolated local law_rag_checkpoint_test")

    async def setup():
        async with await AsyncConnection.connect(
            direct, autocommit=True, prepare_threshold=None, row_factory=dict_row
        ) as connection:
            # Test-only DDL uses a direct connection. Production runtime never calls setup.
            await connection.execute("DROP SCHEMA IF EXISTS chat_checkpoint CASCADE")
            await connection.execute("CREATE SCHEMA chat_checkpoint")
            await connection.execute("REVOKE ALL ON SCHEMA chat_checkpoint FROM PUBLIC")
            await connection.execute("SET search_path = chat_checkpoint, pg_catalog")
            await AsyncPostgresSaver(connection).setup()
            await connection.execute(
                "REVOKE ALL ON ALL TABLES IN SCHEMA chat_checkpoint FROM PUBLIC"
            )
            await connection.execute(
                "ALTER DEFAULT PRIVILEGES IN SCHEMA chat_checkpoint "
                "REVOKE ALL ON TABLES FROM PUBLIC"
            )

    asyncio.run(setup())
    return pool, direct


def test_pinned_versions_and_decoder_exclude_pickle_and_arbitrary_app_classes(monkeypatch):
    assert version("langgraph") == "1.2.24"
    assert version("langgraph-checkpoint") == "4.3.2"
    assert version("langgraph-checkpoint-postgres") == "3.2.1"
    serde = checkpoint_serializer()
    value = {"question": "합성 조건🌞", "facts": [None, True, 3, "kW"]}
    assert serde.loads_typed(serde.dumps_typed(value)) == value
    with pytest.raises(NotImplementedError):
        serde.loads_typed(("pickle", b"not-a-pickle"))
    from law_rag_api.contracts import QuestionRequest

    encoded = serde.dumps_typed(QuestionRequest(question="합성 질문"))
    decoded = serde.loads_typed(encoded)
    assert isinstance(decoded, dict) and not isinstance(decoded, QuestionRequest)
    calls = []
    monkeypatch.setattr(os, "system", lambda command: calls.append(command))
    malicious = ormsgpack.packb(ormsgpack.Ext(1, ormsgpack.packb(("os", "system", ("synthetic",)))))
    serde.loads_typed(("msgpack", malicious))
    assert calls == []


def test_runtime_setup_forbidden_and_transaction_settings_restore_on_success_and_error(urls):
    async def check():
        async with open_checkpoint_saver(SecretStr(urls[0])) as saver:
            with pytest.raises(RuntimeError, match="requires_migration"):
                await saver.setup()
            connection = saver.conn
            assert isinstance(connection, AsyncConnection)
            assert connection.prepare_threshold is None and connection.autocommit
            async with saver._cursor(pipeline=True) as cursor:
                row = await (
                    await cursor.execute(
                        "SELECT current_schema() AS schema, "
                        "current_setting('statement_timeout') AS timeout"
                    )
                ).fetchone()
                assert row == {"schema": "pg_catalog", "timeout": "5s"}
                assert connection.info.transaction_status == TransactionStatus.INTRANS
                assert await (
                    await cursor.execute("SELECT count(*) AS n FROM checkpoint_migrations")
                ).fetchone()
            assert connection.info.transaction_status == TransactionStatus.IDLE
            with pytest.raises(RuntimeError, match="synthetic"):
                async with saver._cursor() as cursor:
                    raise RuntimeError("synthetic")
            assert connection.info.transaction_status == TransactionStatus.IDLE
        assert connection.closed

    asyncio.run(check())


class ProbeState(TypedDict, total=False):
    question: str
    answer: str


def graph(saver):
    def ask(state):
        result = interrupt({"kind": "fact_confirmation", "question": state["question"]})
        return {"answer": result}

    builder = StateGraph(ProbeState)
    builder.add_node("ask", ask)
    builder.add_edge(START, "ask")
    builder.add_edge("ask", END)
    return builder.compile(checkpointer=saver)


def test_interrupt_persists_after_connection_close_and_resumes_with_a_new_graph(urls):
    async def check():
        config = {"configurable": {"thread_id": str(uuid4())}}
        async with open_checkpoint_saver(SecretStr(urls[0])) as saver:
            first = graph(saver)
            result = await first.ainvoke({"question": "합성 조건🌞"}, config)
            assert result["__interrupt__"][0].value["kind"] == "fact_confirmation"
            snapshot = await first.aget_state(config)
            assert snapshot.next == ("ask",)
            assert isinstance(saver.conn, AsyncConnection)
            assert saver.conn.info.transaction_status == TransactionStatus.IDLE
            first_connection = saver.conn
        assert first_connection.closed
        async with open_checkpoint_saver(SecretStr(urls[0])) as saver:
            restored = graph(saver)
            before = await restored.aget_state(config)
            assert before.values["question"] == "합성 조건🌞" and before.next == ("ask",)
            result = await restored.ainvoke(Command(resume="내가 확인한 합성 조건"), config)
            assert result["answer"] == "내가 확인한 합성 조건"
            assert (await restored.aget_state(config)).next == ()

    asyncio.run(check())


def test_same_client_uses_two_real_backends_without_session_schema_or_prepared_statements(urls):
    async def check():
        async with (
            await AsyncConnection.connect(
                urls[0], autocommit=True, prepare_threshold=None
            ) as holder_a,
            await AsyncConnection.connect(
                urls[0], autocommit=True, prepare_threshold=None
            ) as holder_b,
            open_checkpoint_saver(SecretStr(urls[0])) as saver,
        ):
            # Pin A, save/read on B; pin B before releasing A, then read on A.
            await holder_a.execute("BEGIN")
            pid_a = (await (await holder_a.execute("SELECT pg_backend_pid()")).fetchone())[0]
            async with saver._cursor() as cursor:
                pid_b = (await (await cursor.execute("SELECT pg_backend_pid() AS pid")).fetchone())[
                    "pid"
                ]
                assert pid_a != pid_b
                await cursor.execute("SELECT count(*) FROM checkpoints")
            await holder_b.execute("BEGIN")
            assert (await (await holder_b.execute("SELECT pg_backend_pid()")).fetchone())[
                0
            ] == pid_b
            await holder_a.execute("COMMIT")
            async with saver._cursor() as cursor:
                assert (await (await cursor.execute("SELECT pg_backend_pid() AS pid")).fetchone())[
                    "pid"
                ] == pid_a
                assert (
                    await (
                        await cursor.execute("SELECT count(*) AS n FROM pg_prepared_statements")
                    ).fetchone()
                )["n"] == 0
                await cursor.execute("SELECT count(*) FROM checkpoints")
            await holder_b.execute("COMMIT")
            assert isinstance(saver, TransactionCheckpointSaver)

    asyncio.run(check())


def test_active_anyio_cancellation_closes_only_the_owned_connection(urls):
    async def check():
        connection = None
        with CancelScope() as scope:
            async with open_checkpoint_saver(SecretStr(urls[0])) as saver:
                connection = saver.conn
                async with saver._cursor() as cursor:
                    await cursor.execute("SELECT count(*) FROM checkpoints")
                    scope.cancel()
                    await sleep(0)
        assert isinstance(connection, AsyncConnection) and connection.closed

    asyncio.run(check())


def test_browser_role_cannot_read_private_checkpoint_tables(urls):
    async def check():
        async with await AsyncConnection.connect(urls[1], autocommit=True) as connection:
            await connection.execute(
                """DO $$ BEGIN IF NOT EXISTS (
                SELECT 1 FROM pg_roles WHERE rolname='rag_p2_checkpoint_probe')
                THEN CREATE ROLE rag_p2_checkpoint_probe NOLOGIN; END IF; END $$"""
            )
            await connection.execute("SET ROLE rag_p2_checkpoint_probe")
            from psycopg.errors import InsufficientPrivilege

            with pytest.raises(InsufficientPrivilege):
                await connection.execute("SELECT * FROM chat_checkpoint.checkpoints")
            await connection.execute("RESET ROLE")
            await connection.execute("DROP ROLE rag_p2_checkpoint_probe")

    asyncio.run(check())


def test_invalid_preparation_or_transaction_config_is_rejected(urls):
    async def check():
        async with await AsyncConnection.connect(
            urls[0], autocommit=True, prepare_threshold=0, row_factory=dict_row
        ) as connection:
            with pytest.raises(ValueError, match="invalid_checkpoint_connection"):
                TransactionCheckpointSaver(connection)
        async with await AsyncConnection.connect(
            urls[0], autocommit=False, prepare_threshold=None, row_factory=dict_row
        ) as connection:
            with pytest.raises(ValueError, match="invalid_checkpoint_connection"):
                TransactionCheckpointSaver(connection)

    asyncio.run(check())
