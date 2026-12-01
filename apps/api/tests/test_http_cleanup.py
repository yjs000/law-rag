import asyncio
import os
from uuid import uuid4

import pytest
from asgi_harness import HTTPHarness
from sqlalchemy import event, text
from test_retrieval import corpus as corpus
from test_retrieval import prepare_scope

from law_rag_api.database import create_async_database_engine
from law_rag_api.main import create_app
from law_rag_api.nvidia_embeddings import BoundedNVIDIAEmbeddings
from law_rag_api.settings import Settings


def settings():
    return Settings(
        _env_file=None,
        ai_mode="live",
        nvidia_api_key="synthetic",
        database_url=os.environ["TEST_DATABASE_URL"],
    )


def track_connections(monkeypatch, modules):
    active = [0]

    def opened(*args):
        active[0] += 1

    def closed(*args):
        active[0] -= 1

    def factory(url):
        engine = create_async_database_engine(url)
        event.listen(engine.sync_engine, "connect", opened)
        event.listen(engine.sync_engine, "close", closed)
        return engine

    for module in modules:
        monkeypatch.setattr(f"law_rag_api.{module}.create_async_database_engine", factory)
    return active


def waiting_models(monkeypatch, active, *, timeout=False):
    started = asyncio.Event()
    sessions, held_connections, calls, models = [], [], [], []

    class Session:
        def __init__(self):
            self.closed = False

        async def post(self, **kwargs):
            held_connections.append(active[0])
            calls.append("query")
            started.set()
            await asyncio.Event().wait()

        async def close(self):
            self.closed = True

    def model(config, admission, **kwargs):
        value = BoundedNVIDIAEmbeddings(
            config,
            admission,
            **kwargs,
            **({"request_seconds": 0.02, "total_seconds": 2} if timeout else {}),
        )

        def session():
            value = Session()
            sessions.append(value)
            return value

        value._sdk._async_client.get_async_session_fn = session
        models.append(value)
        return value

    class NoGeneration:
        def __init__(self, *args, **kwargs):
            pass

        async def generate(self, *args, **kwargs):
            calls.append("generation")
            raise AssertionError("must not start after an interrupted search")

    monkeypatch.setattr("law_rag_api.question_service.BoundedNVIDIAEmbeddings", model)
    monkeypatch.setattr("law_rag_api.question_service.BoundedNVIDIAGeneration", NoGeneration)
    return started, sessions, held_connections, calls, models


@pytest.mark.parametrize(
    "path,spec", [("/questions", "2.4"), ("/questions/stream", "2.4"), ("/questions/stream", "2.3")]
)
def test_disconnect_closes_actual_sdk_http_session_and_db_without_next_generation(
    corpus, collect, monkeypatch, path, spec
):
    prepare_scope(corpus, collect, include_references=True)
    active = track_connections(monkeypatch, ("retrieval", "provider_budget"))
    started, sessions, held, calls, models = waiting_models(monkeypatch, active)

    async def scenario():
        harness = HTTPHarness(
            create_app(settings()),
            path,
            spec=spec,
            body={"question": "태양광 정의", "as_of": "2026-11-30"},
        )
        task = asyncio.create_task(harness.run())
        async with asyncio.timeout(3):
            await started.wait()
            harness.disconnect()
            await task
        assert harness.writes_after_close == 0

    asyncio.run(scenario())
    assert calls == ["query"] and held == [0] and active[0] == 0
    assert len(sessions) == 1 and sessions[0].closed
    assert models[0]._sdk._async_client.last_inputs == {}
    assert models[0]._sdk._async_client.last_response is None


def test_model_timeout_closes_session_and_returns_one_failure_without_retry(
    corpus, collect, monkeypatch
):
    prepare_scope(corpus, collect, include_references=True)
    active = track_connections(monkeypatch, ("retrieval", "provider_budget"))
    _, sessions, held, calls, _ = waiting_models(monkeypatch, active, timeout=True)

    async def scenario():
        harness = HTTPHarness(
            create_app(settings()),
            "/questions",
            body={"question": "태양광 정의", "as_of": "2026-11-30"},
        )
        async with asyncio.timeout(3):
            await harness.run()
        assert (
            next(row for row in harness.messages if row["type"] == "http.response.start")["status"]
            == 504
        )
        assert b'"code":"timeout"' in b"".join(row.get("body", b"") for row in harness.messages)

    asyncio.run(scenario())
    assert calls == ["query"] and held == [0] and active[0] == 0
    assert sessions[0].closed


def test_disconnected_source_query_is_cancelled_in_postgresql_and_connection_closed(
    corpus, monkeypatch
):
    active = track_connections(monkeypatch, ("source_lookup",))
    started, backend = asyncio.Event(), []

    async def waiting(engine, conditions):
        async with engine.connect() as connection:
            backend.append(await connection.scalar(text("SELECT pg_backend_pid()")))
            started.set()
            await connection.execute(text("SELECT pg_sleep(30)"))

    monkeypatch.setattr("law_rag_api.source_lookup.resolve_published_sources", waiting)

    async def scenario():
        harness = HTTPHarness(
            create_app(settings()), f"/sources/e:{uuid4()}", method="GET", query=b"as_of=2026-11-30"
        )
        task = asyncio.create_task(harness.run())
        async with asyncio.timeout(3):
            await started.wait()
            harness.disconnect()
            await task
        assert not harness.messages and harness.writes_after_close == 0
        async with asyncio.timeout(2):
            while True:
                with corpus.connect() as connection:
                    running = connection.scalar(
                        text(
                            "SELECT count(*) FROM pg_stat_activity "
                            "WHERE pid=:pid AND state='active' AND query LIKE '%pg_sleep%'"
                        ),
                        {"pid": backend[0]},
                    )
                if not running:
                    break
                await asyncio.sleep(0.01)

    asyncio.run(scenario())
    assert active[0] == 0
