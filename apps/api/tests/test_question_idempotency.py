import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from test_anonymous_ownership import ORIGIN, auth, issue
from test_conversation_routes import create
from test_conversation_schema import records
from test_question_recording import config, runner
from test_question_stream import parse_frames

from law_rag_api.contracts import QuestionRequest
from law_rag_api.main import create_app
from law_rag_api.question_idempotency import question_fingerprint


def headers(token, key):
    return auth(token) | {"Origin": ORIGIN, "Idempotency-Key": str(key)}


@pytest.mark.parametrize("first_path", ["/questions", "/questions/stream"])
def test_terminal_replay_across_transports_and_changed_input_conflict(
    engine, monkeypatch, first_path
):
    calls = []
    run = runner(engine, calls)
    monkeypatch.setattr("law_rag_api.question_routes.run_question", run)
    monkeypatch.setattr("law_rag_api.question_stream.run_question", run)
    with TestClient(create_app(config())) as client:
        token = issue(client)
        conversation = create(client, token)
        key = uuid4()
        options = dict(
            params={"conversation_id": conversation},
            json={"question": "원문"},
            headers=headers(token, key),
        )
        first = client.post(first_path, **options)
        assert first.status_code == 200
        original = (
            first.json() if first_path == "/questions" else parse_frames(first.text)[-1]["data"]
        )
        for path in ["/questions", "/questions/stream", "/questions"]:
            replay = client.post(path, **options)
            assert replay.status_code == 200
            terminal = (
                replay.json() if path == "/questions" else parse_frames(replay.text)[0]["data"]
            )
            assert terminal["request_id"] == first.headers["x-request-id"]
            assert replay.headers["x-request-id"] == first.headers["x-request-id"]
            assert terminal["answer"] == original["answer"]
            assert terminal["sequence"] == (original["sequence"] if path == "/questions" else 1)
            if path.endswith("stream"):
                assert len(parse_frames(replay.text)) == 1
        conflict = client.post("/questions", **(options | {"json": {"question": "원문 "}}))
        assert conflict.status_code == 409 and conflict.json()["code"] == "state_conflict"
        messages = client.get(f"/conversations/{conversation}", headers=auth(token)).json()[
            "messages"
        ]
        assert len(calls) == 1 and len(messages) == 2
        # Keys are scoped by an authenticated conversation, not globally reserved.
        other = create(client, token)
        assert (
            client.post(
                "/questions", **(options | {"params": {"conversation_id": other}})
            ).status_code
            == 200
        )
        assert len(calls) == 2
        foreign = issue(client)
        assert (
            client.post("/questions", **(options | {"headers": headers(foreign, key)})).status_code
            == 404
        )


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
def test_concurrent_resend_returns_running_and_executes_model_once(engine, monkeypatch, path):
    started, release = threading.Event(), threading.Event()
    calls = []
    delegate = runner(engine, calls)

    async def run(*args, **kwargs):
        started.set()
        assert await asyncio.to_thread(release.wait, 4)
        return await delegate(*args, **kwargs)

    monkeypatch.setattr("law_rag_api.question_routes.run_question", run)
    monkeypatch.setattr("law_rag_api.question_stream.run_question", run)
    with TestClient(create_app(config())) as client:
        token = issue(client)
        conversation = create(client, token)
        options = dict(
            params={"conversation_id": conversation},
            json={"question": "동시에 보낸 원문"},
            headers=headers(token, uuid4()),
        )
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(client.post, path, **options)
            assert started.wait(3)
            try:
                second = executor.submit(client.post, path, **options).result(timeout=3)
                assert second.status_code == 409
                assert second.json()["code"] == "request_in_progress"
                assert not second.json()["retryable"]
                with engine.connect() as connection:
                    row = connection.execute(
                        text("SELECT request_id,state FROM chat.runs WHERE conversation_id=:id"),
                        {"id": UUID(conversation)},
                    ).one()
                    assert row.state == "running"
                    assert second.headers["x-request-id"] == str(row.request_id)
                    assert (
                        connection.scalar(
                            text("SELECT count(*) FROM chat.messages WHERE conversation_id=:id"),
                            {"id": UUID(conversation)},
                        )
                        == 1
                    )
            finally:
                release.set()
            response = first.result(timeout=4)
        assert response.status_code == 200 and len(calls) == 1
        replay = client.post(path, **options)
        assert replay.status_code == 200 and len(calls) == 1


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
def test_failed_submission_replays_without_execution_and_key_validation(engine, monkeypatch, path):
    with TestClient(create_app(config("disabled"))) as client:
        token = issue(client)
        conversation = create(client, token)
        key = uuid4()
        options = dict(
            params={"conversation_id": conversation},
            json={"question": "원문"},
            headers=headers(token, key),
        )
        first = client.post(path, **options)
        assert first.status_code == 503
        again = client.post(path, **options)
        assert again.headers["x-request-id"] == first.headers["x-request-id"]
        terminal = again.json() if path == "/questions" else parse_frames(again.text)[0]["data"]
        assert terminal["event"] == "failed" and terminal["code"] == "ai_disabled"
        for invalid in [None, "", "not-uuid", str(key) * 50]:
            value = auth(token) | {"Origin": ORIGIN}
            if invalid is not None:
                value["Idempotency-Key"] = invalid
            assert client.post(path, **(options | {"headers": value})).status_code == 422
        assert client.post(path, **(options | {"params": {}})).status_code == 422
        messages = client.get(f"/conversations/{conversation}", headers=auth(token)).json()[
            "messages"
        ]
        assert len(messages) == 2


def test_fingerprint_preserves_original_and_seoul_reference_day():
    clock = datetime(2026, 12, 1, 14, 59, tzinfo=UTC)
    question = QuestionRequest(question="원문")
    initial = question_fingerprint(question, clock)
    assert question_fingerprint(question, clock + timedelta(seconds=30)) == initial
    assert question_fingerprint(question, clock + timedelta(minutes=2)) != initial
    assert question_fingerprint(QuestionRequest(question="원문 "), clock) != initial
    assert question_fingerprint(QuestionRequest(question="원문", region="서울"), clock) != initial
    with pytest.raises(ValueError):
        question_fingerprint(question, clock.replace(tzinfo=None))


def test_database_key_pair_unique_and_immutable(connection):
    _, conversation, message = records(connection)
    key, request = uuid4(), uuid4()
    statement = text("""INSERT INTO chat.runs(
        request_id,conversation_id,user_message_id,state,client_key,input_fingerprint)
        VALUES(:request,:conversation,:message,'running',:key,:fingerprint)""")
    values = dict(
        request=request, conversation=conversation, message=message, key=key, fingerprint="a" * 64
    )
    for overrides in [{"fingerprint": None}, {"key": None}, {"fingerprint": "bad"}]:
        with pytest.raises(IntegrityError), connection.begin_nested():
            connection.execute(statement, values | overrides)
    connection.execute(statement, values)
    other_message = connection.scalar(
        text("""INSERT INTO chat.messages(
        conversation_id,ordinal,role,payload) VALUES(:id,2,'user','{}') RETURNING message_id"""),
        {"id": conversation},
    )
    with pytest.raises(IntegrityError), connection.begin_nested():
        connection.execute(statement, values | {"request": uuid4(), "message": other_message})
    for column, value in [("client_key", str(uuid4())), ("input_fingerprint", "b" * 64)]:
        with pytest.raises(DBAPIError), connection.begin_nested():
            connection.execute(
                text(f"UPDATE chat.runs SET {column}=:value WHERE request_id=:id"),
                {"value": value, "id": request},
            )


def test_simultaneous_first_submissions_compete_in_database(engine, monkeypatch):
    from concurrent.futures import FIRST_COMPLETED, wait

    barrier = threading.Barrier(2)
    release = threading.Event()
    calls = []
    delegate = runner(engine, calls)

    async def run(*args, **kwargs):
        assert await asyncio.to_thread(release.wait, 4)
        return await delegate(*args, **kwargs)

    monkeypatch.setattr("law_rag_api.question_routes.run_question", run)
    with TestClient(create_app(config())) as client:
        token = issue(client)
        conversation = create(client, token)
        key = uuid4()

        def post():
            barrier.wait(timeout=3)
            return client.post(
                "/questions",
                params={"conversation_id": conversation},
                json={"question": "최초 동시 제출"},
                headers=headers(token, key),
            )

        with ThreadPoolExecutor(max_workers=2) as executor:
            pending = {executor.submit(post), executor.submit(post)}
            try:
                done, _ = wait(pending, timeout=3, return_when=FIRST_COMPLETED)
                assert len(done) == 1
                running = next(iter(done)).result()
                assert running.status_code == 409
                assert running.json()["code"] == "request_in_progress"
            finally:
                release.set()
            responses = [future.result(timeout=4) for future in pending]
        assert sorted(response.status_code for response in responses) == [200, 409]
        assert len(calls) == 1
        messages = client.get(f"/conversations/{conversation}", headers=auth(token)).json()[
            "messages"
        ]
        assert len(messages) == 2


def test_cancelled_terminal_is_replayed_without_restarting(engine, monkeypatch):
    from law_rag_api.events import Cancelled
    from law_rag_api.execution import ExecutionReport

    calls = []

    async def run(request_id, *args, **kwargs):
        calls.append(request_id)
        terminal = Cancelled(
            request_id=request_id, sequence=1, event="cancelled", reason="user_cancelled"
        )
        return ExecutionReport(
            terminal=terminal,
            model_calls=0,
            reserved_calls=0,
            phases=(),
            elapsed_ms=1,
            terminal_delivered=False,
        )

    monkeypatch.setattr("law_rag_api.question_routes.run_question", run)
    with TestClient(create_app(config())) as client:
        token = issue(client)
        conversation = create(client, token)
        options = dict(
            params={"conversation_id": conversation},
            json={"question": "취소"},
            headers=headers(token, uuid4()),
        )
        first = client.post("/questions", **options)
        again = client.post("/questions", **options)
        assert first.status_code == again.status_code == 409
        assert first.json() == again.json()
        assert first.json()["event"] == "cancelled" and len(calls) == 1
