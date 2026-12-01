import asyncio
import os
from uuid import uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import event, text
from sqlalchemy.exc import ProgrammingError

from law_rag_api.database import create_async_database_engine
from law_rag_api.question_admission import (
    QuestionAdmissionError,
    acquire_question,
    question_slot,
    release_question,
)


@pytest.fixture
def admission_url(engine):
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM retrieval.question_leases"))
        connection.execute(text("DELETE FROM retrieval.question_admission"))
    return SecretStr(os.environ["TEST_DATABASE_URL"])


async def allow_next(engine):
    async with engine.begin() as connection:
        await connection.execute(
            text("""
            UPDATE retrieval.question_admission SET next_allowed_at=clock_timestamp()
        """)
        )


def test_independent_workers_share_frequency_and_no_wait_queue(admission_url):
    async def scenario():
        first = create_async_database_engine(admission_url)
        second = create_async_database_engine(admission_url)
        try:
            results = await asyncio.gather(
                acquire_question(first, uuid4()),
                acquire_question(second, uuid4()),
                return_exceptions=True,
            )
            errors = [value for value in results if isinstance(value, QuestionAdmissionError)]
            assert len(errors) == 1 and errors[0].code == "rate_limited"
            assert 1 <= errors[0].retry_after <= 3
        finally:
            await first.dispose()
            await second.dispose()

    asyncio.run(scenario())


def test_concurrency_release_duplicate_and_expiry(admission_url):
    async def scenario():
        engine = create_async_database_engine(admission_url)
        ids = [uuid4() for _ in range(3)]
        try:
            await acquire_question(engine, ids[0])
            await allow_next(engine)
            await acquire_question(engine, ids[1])
            await allow_next(engine)
            for identifier in (ids[0], ids[2]):
                with pytest.raises(QuestionAdmissionError, match="rate_limited"):
                    await acquire_question(engine, identifier)
            await release_question(engine, uuid4())  # Cannot release someone else's lease.
            with pytest.raises(QuestionAdmissionError):
                await acquire_question(engine, ids[2])
            await release_question(engine, ids[0])
            await acquire_question(engine, ids[2])
            await allow_next(engine)
            async with engine.begin() as connection:
                await connection.execute(
                    text("""
                    UPDATE retrieval.question_leases
                    SET expires_at=clock_timestamp()-interval '1 second'
                """)
                )
            await acquire_question(engine, uuid4())
            async with engine.connect() as connection:
                assert (
                    await connection.execute(text("SELECT count(*) FROM retrieval.question_leases"))
                ).scalar_one() == 1
        finally:
            await engine.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("outcome", ["complete", "fail", "cancel"])
def test_slot_releases_on_all_outcomes_and_holds_no_db_connection(
    admission_url, monkeypatch, outcome
):
    async def scenario():
        engine = create_async_database_engine(admission_url)
        active = 0

        @event.listens_for(engine.sync_engine, "checkout")
        def checkout(*_):
            nonlocal active
            active += 1

        @event.listens_for(engine.sync_engine, "checkin")
        def checkin(*_):
            nonlocal active
            active -= 1

        monkeypatch.setattr(
            "law_rag_api.question_admission.create_async_database_engine", lambda _: engine
        )
        entered = asyncio.Event()

        async def work():
            async with question_slot(admission_url, uuid4()):
                assert active == 0
                entered.set()
                if outcome == "fail":
                    raise ValueError("synthetic")
                if outcome == "cancel":
                    await asyncio.Event().wait()

        task = asyncio.create_task(work())
        await entered.wait()
        if outcome == "cancel":
            task.cancel()
        result = await asyncio.gather(task, return_exceptions=True)
        if outcome == "fail":
            assert isinstance(result[0], ValueError)
        if outcome == "cancel":
            assert isinstance(result[0], asyncio.CancelledError)
        async with engine.connect() as connection:
            assert (
                await connection.execute(text("SELECT count(*) FROM retrieval.question_leases"))
            ).scalar_one() == 0
        await engine.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("table", ["question_admission", "question_leases"])
def test_tables_are_private(connection, table):
    connection.execute(text("SET LOCAL ROLE anon"))
    with pytest.raises(ProgrammingError), connection.begin_nested():
        connection.execute(text(f"SELECT * FROM retrieval.{table}"))
    connection.execute(text("RESET ROLE"))


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
def test_body_limit_counts_fragments_without_content_length(path, monkeypatch):
    from asgi_harness import HTTPHarness

    from law_rag_api.main import create_app
    from law_rag_api.settings import Settings

    async def unexpected(*args, **kwargs):
        pytest.fail("oversized body must not reach execution")

    monkeypatch.setattr("law_rag_api.question_routes.run_question", unexpected)
    monkeypatch.setattr("law_rag_api.question_stream.run_question", unexpected)
    config = Settings(_env_file=None, ai_mode="disabled", database_url=None)
    # 4000 ordinary Korean characters fit; padded JSON over 64KiB does not.
    harness = HTTPHarness(create_app(config), path, chunks=[b" " * 32768, b" " * 32769])
    asyncio.run(harness.run())
    start = next(
        message for message in harness.messages if message["type"] == "http.response.start"
    )
    assert start["status"] == 413
    content = b"".join(message.get("body", b"") for message in harness.messages)
    assert b"invalid_request" in content and b"input" not in content


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
def test_admission_rejection_stays_failure_without_answer(path, monkeypatch):
    from fastapi.testclient import TestClient

    from law_rag_api.main import create_app
    from law_rag_api.settings import Settings

    async def limited(*args, **kwargs):
        raise QuestionAdmissionError("rate_limited", 3)

    monkeypatch.setattr("law_rag_api.question_routes.run_question", limited)
    monkeypatch.setattr("law_rag_api.question_stream.run_question", limited)
    config = Settings(_env_file=None, ai_mode="live", nvidia_api_key="synthetic", database_url=None)
    with TestClient(create_app(config)) as api:
        response = api.post(path, json={"question": "원래 질문"})
    if path == "/questions":
        assert response.status_code == 429 and response.headers["retry-after"] == "3"
        assert response.json()["code"] == "rate_limited"
    else:
        assert response.status_code == 200 and "event: failed" in response.text
        assert "rate_limited" in response.text
    assert "claims" not in response.text


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
def test_valid_4000_astral_characters_fit_even_when_json_escaped(path):
    import json

    from fastapi.testclient import TestClient

    from law_rag_api.main import create_app
    from law_rag_api.settings import Settings

    config = Settings(_env_file=None, ai_mode="disabled", database_url=None)
    with TestClient(create_app(config)) as api:
        response = api.post(
            path,
            content=json.dumps({"question": "😀" * 4000}),
            headers={"Content-Type": "application/json"},
        )
    assert response.status_code == 503 and response.json()["code"] == "ai_disabled"


def test_reduced_provider_rpm_also_reduces_question_start_frequency(admission_url):
    async def scenario():
        engine = create_async_database_engine(admission_url)
        try:
            await acquire_question(engine, uuid4(), rpm=20)
            with pytest.raises(QuestionAdmissionError) as error:
                await acquire_question(engine, uuid4(), rpm=20)
            assert 5 <= error.value.retry_after <= 6
        finally:
            await engine.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("repeat_cancel", [False, True])
def test_cancellation_during_release_finishes_cleanup_before_returning(
    admission_url, monkeypatch, repeat_cancel
):
    async def scenario():
        engine = create_async_database_engine(admission_url)
        entered, finish = asyncio.Event(), asyncio.Event()
        disposed = []
        original_dispose = engine.dispose

        async def delayed_release(value, request_id):
            entered.set()
            await finish.wait()
            await release_question(value, request_id)

        async def dispose(value):
            assert value is engine
            await original_dispose()
            disposed.append(True)

        monkeypatch.setattr(
            "law_rag_api.question_admission.create_async_database_engine", lambda _: engine
        )
        monkeypatch.setattr("law_rag_api.question_admission.release_question", delayed_release)
        monkeypatch.setattr(type(engine), "dispose", dispose)

        async def work():
            async with question_slot(admission_url, uuid4()):
                pass  # A terminal response may already have reached the consumer.

        task = asyncio.create_task(work())
        await entered.wait()
        task.cancel()
        if repeat_cancel:
            await asyncio.sleep(0)
            task.cancel()
        finish.set()
        result = await asyncio.gather(task, return_exceptions=True)
        assert isinstance(result[0], asyncio.CancelledError)
        async with engine.connect() as connection:
            count = await connection.scalar(text("SELECT count(*) FROM retrieval.question_leases"))
        await original_dispose()
        assert count == 0
        assert disposed == [True]

    asyncio.run(scenario())


def test_unavailable_cleanup_is_bounded_and_retains_expiring_lease(admission_url, monkeypatch):
    async def scenario():
        engine = create_async_database_engine(admission_url)

        async def unavailable(*_):
            await asyncio.Event().wait()

        monkeypatch.setattr("law_rag_api.question_admission.CLEANUP_SECONDS", 0.01)
        monkeypatch.setattr("law_rag_api.question_admission.release_question", unavailable)

        async def work():
            async with question_slot(admission_url, uuid4()):
                pass

        await asyncio.wait_for(work(), timeout=1)
        async with engine.connect() as connection:
            remaining = await connection.scalar(
                text(
                    "SELECT extract(epoch FROM expires_at-clock_timestamp()) "
                    "FROM retrieval.question_leases"
                )
            )
        assert 0 < remaining <= 330
        await engine.dispose()

    asyncio.run(scenario())
