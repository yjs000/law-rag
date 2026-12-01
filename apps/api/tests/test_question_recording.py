import asyncio
import json
import os
from uuid import UUID, uuid4

import pytest
from asgi_harness import HTTPHarness
from fastapi.testclient import TestClient
from sqlalchemy import text
from test_anonymous_ownership import ORIGIN, auth, issue
from test_conversation_routes import create
from test_question_stream import parse_frames

from law_rag_api.contracts import NeedsClarification
from law_rag_api.events import Completed, Progress
from law_rag_api.execution import ExecutionReport
from law_rag_api.main import create_app
from law_rag_api.settings import Settings


def config(mode="live"):
    return Settings(_env_file=None, ai_mode=mode, database_url=os.environ["TEST_DATABASE_URL"])


def runner(engine, calls):
    async def run(
        request_id,
        question,
        settings,
        *,
        on_event=None,
        now=None,
        limits=None,
        context=None,
        context_guard=None,
    ):
        # The recording path must preserve the shared five-minute policy, not the old 60s cap.
        assert limits is not None and 60 < limits.total_seconds <= 290
        calls.append(question.model_dump(mode="json"))
        assert set(calls[-1]) == {"question", "region", "purpose", "as_of", "event_date"}
        with engine.begin() as connection:
            row = connection.execute(
                text("""SELECT r.state,r.conversation_id,m.payload
                FROM chat.runs r JOIN chat.messages m ON m.message_id=r.user_message_id
                WHERE r.request_id=:id"""),
                {"id": request_id},
            ).one()
            assert row.state == "running" and row.payload["question"] == question.question
            # A separate connection can lock the conversation during inference.
            connection.execute(
                text(
                    "SELECT conversation_id FROM chat.conversations "
                    "WHERE conversation_id=:id FOR UPDATE NOWAIT"
                ),
                {"id": row.conversation_id},
            )
        progress = Progress(request_id=request_id, sequence=1, event="progress", phase="accepted")
        terminal = Completed(
            request_id=request_id,
            sequence=2,
            event="completed",
            answer=NeedsClarification(
                request_id=request_id,
                as_of=now.date(),
                status="needs_clarification",
                questions=("설치 지역을 알려주세요.",),
            ),
        )
        if on_event:
            on_event(progress)
            on_event(terminal)
        return ExecutionReport(
            terminal=terminal,
            model_calls=0,
            reserved_calls=0,
            phases=("accepted",),
            elapsed_ms=1,
            terminal_delivered=True,
        )

    return run


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
def test_json_and_stream_commit_input_before_model_and_terminal_before_publication(
    engine, monkeypatch, path
):
    calls = []
    run = runner(engine, calls)
    monkeypatch.setattr("law_rag_api.question_routes.run_question", run)
    monkeypatch.setattr("law_rag_api.question_stream.run_question", run)
    with TestClient(create_app(config())) as client:
        token = issue(client)
        conversation = create(client, token)
        response = client.post(
            path,
            params={"conversation_id": conversation},
            json={"question": "  원래 질문  "},
            headers=auth(token) | {"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        )
        assert response.status_code == 200
        terminal = (
            response.json() if path == "/questions" else parse_frames(response.text)[-1]["data"]
        )
        assert (
            terminal["event"] == "completed"
            and terminal["request_id"] == response.headers["X-Request-ID"]
        )
        detail = client.get(f"/conversations/{conversation}", headers=auth(token)).json()
        assert [message["role"] for message in detail["messages"]] == ["user", "assistant"]
        assert detail["messages"][0]["payload"]["question"] == "  원래 질문  "
        assert detail["messages"][0]["execution"]["state"] == "completed"
        assert detail["messages"][1]["payload"] == terminal
        assert (
            len(calls) == 1
            and token not in json.dumps(calls)
            and conversation not in json.dumps(calls)
        )


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
def test_disabled_execution_is_recorded_as_failed_without_provider_calls(engine, path):
    with TestClient(create_app(config("disabled"))) as client:
        token = issue(client)
        conversation = create(client, token)
        response = client.post(
            path,
            params={"conversation_id": conversation},
            json={"question": "기록할 질문"},
            headers=auth(token) | {"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        )
        assert response.status_code == 503
        detail = client.get(f"/conversations/{conversation}", headers=auth(token)).json()
        assert detail["messages"][0]["execution"]["state"] == "failed"
        assert detail["messages"][1]["payload"]["code"] == "ai_disabled"


def test_ownership_failure_never_starts_a_model_or_creates_a_record(engine, monkeypatch):
    async def unexpected(*args, **kwargs):
        pytest.fail("must not execute")

    monkeypatch.setattr("law_rag_api.question_routes.run_question", unexpected)
    monkeypatch.setattr("law_rag_api.question_stream.run_question", unexpected)
    with TestClient(create_app(config())) as client:
        token = issue(client)
        other = issue(client)
        conversation = create(client, token)
        for path in ["/questions", "/questions/stream"]:
            response = client.post(
                path,
                params={"conversation_id": conversation},
                json={"question": "질문"},
                headers=auth(other) | {"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
            )
            assert response.status_code == 404
            assert (
                client.post(
                    path,
                    params={"conversation_id": conversation},
                    json={"question": "질문"},
                    headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
                ).status_code
                == 401
            )
        assert (
            client.get(f"/conversations/{conversation}", headers=auth(token)).json()["messages"]
            == []
        )


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
def test_terminal_storage_failure_does_not_publish_completed_or_erase_input(
    engine, monkeypatch, path
):
    calls = []
    run = runner(engine, calls)
    monkeypatch.setattr("law_rag_api.question_routes.run_question", run)
    monkeypatch.setattr("law_rag_api.question_stream.run_question", run)
    with TestClient(create_app(config())) as client:
        token = issue(client)
        conversation = create(client, token)
        with engine.begin() as connection:
            connection.execute(
                text("""CREATE FUNCTION chat.fail_test_answer() RETURNS trigger
                LANGUAGE plpgsql AS $$ BEGIN IF NEW.role='assistant' THEN
                RAISE EXCEPTION 'private detail' USING ERRCODE='58000';
                END IF; RETURN NEW; END $$""")
            )
            connection.execute(
                text("""CREATE TRIGGER fail_test_answer BEFORE INSERT ON chat.messages
                FOR EACH ROW EXECUTE FUNCTION chat.fail_test_answer()""")
            )
        try:
            response = client.post(
                path,
                params={"conversation_id": conversation},
                json={"question": "보존할 입력"},
                headers=auth(token) | {"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
            )
            if path == "/questions":
                assert response.status_code == 503
            else:
                frames = parse_frames(response.text)
                assert frames[-1]["event"] == "failed" and all(
                    frame["event"] != "completed" for frame in frames
                )
            assert "private detail" not in response.text and len(calls) == 1
            detail = client.get(f"/conversations/{conversation}", headers=auth(token)).json()
            assert (
                len(detail["messages"]) == 1
                and detail["messages"][0]["payload"]["question"] == "보존할 입력"
            )
        finally:
            with engine.begin() as connection:
                connection.execute(text("DROP TRIGGER fail_test_answer ON chat.messages"))
                connection.execute(text("DROP FUNCTION chat.fail_test_answer()"))


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
def test_disconnect_cancels_worker_and_records_terminal_without_writing_after_close(
    engine, monkeypatch, path
):
    started = asyncio.Event()
    closed = []

    async def run(
        request_id,
        question,
        settings,
        *,
        on_event=None,
        now=None,
        limits=None,
        context=None,
        context_guard=None,
    ):
        on_event(Progress(request_id=request_id, sequence=1, event="progress", phase="accepted"))
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    monkeypatch.setattr("law_rag_api.question_routes.run_question", run)
    monkeypatch.setattr("law_rag_api.question_stream.run_question", run)
    app = create_app(config())
    with TestClient(app) as client:
        token = issue(client)
        conversation = create(client, token)

    async def scenario():
        harness = HTTPHarness(
            app,
            path,
            body={"question": "취소할 입력"},
            query=f"conversation_id={conversation}".encode(),
        )
        harness.scope["headers"] += [
            (b"origin", ORIGIN.encode()),
            (b"idempotency-key", str(uuid4()).encode()),
            (b"authorization", auth(token)["Authorization"].encode()),
        ]
        task = asyncio.create_task(harness.run())
        async with asyncio.timeout(5):
            await started.wait()
            await asyncio.sleep(0)
            harness.disconnect()
            await task
        assert harness.writes_after_close == 0

    asyncio.run(scenario())
    assert closed == [True]
    with engine.connect() as connection:
        row = connection.execute(
            text("SELECT state,terminal_event FROM chat.runs WHERE conversation_id=:id"),
            {"id": UUID(conversation)},
        ).one()
        assert row.state == "cancelled", row.terminal_event
        assert row.terminal_event["reason"] == "client_disconnected"


@pytest.mark.parametrize("path", ["/questions", "/questions/stream"])
@pytest.mark.parametrize("invalid", [False, True])
def test_failure_after_acceptance_records_fixed_terminal_without_drafts(
    engine, monkeypatch, path, invalid
):
    from law_rag_api.nvidia_generation import GenerationError

    async def run(request_id, question, settings, *, on_event=None, **kwargs):
        event = Progress(request_id=request_id, sequence=1, event="progress", phase="accepted")
        on_event(event)
        if invalid:
            on_event(event)
        raise GenerationError("private provider response")

    monkeypatch.setattr("law_rag_api.question_routes.run_question", run)
    monkeypatch.setattr("law_rag_api.question_stream.run_question", run)
    with TestClient(create_app(config())) as client:
        token = issue(client)
        conversation = create(client, token)
        response = client.post(
            path,
            params={"conversation_id": conversation},
            json={"question": "실패해도 남길 원문"},
            headers=auth(token) | {"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        )
        terminal = (
            response.json() if path == "/questions" else parse_frames(response.text)[-1]["data"]
        )
        assert terminal["event"] == "failed"
        assert terminal["code"] == ("invalid_response" if invalid else "upstream_unavailable")
        assert "private provider response" not in response.text
        messages = client.get(f"/conversations/{conversation}", headers=auth(token)).json()[
            "messages"
        ]
        assert len(messages) == 2
        assert messages[0]["execution"]["state"] == "failed"
        assert messages[1]["payload"] == terminal
