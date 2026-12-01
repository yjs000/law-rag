import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text
from test_anonymous_ownership import ORIGIN, auth, issue
from test_conversation_routes import create
from test_question_recording import config, runner

from law_rag_api.events import Failed
from law_rag_api.main import create_app


def location(conversation, key):
    return f"/conversations/{conversation}/submissions/{key}"


def test_failed_submission_lookup_is_owned_and_never_reexecutes_or_writes(engine, monkeypatch):
    async def unexpected(*args, **kwargs):
        raise AssertionError("read must not invoke a question runner")

    with TestClient(create_app(config("disabled"))) as client:
        token = issue(client)
        other = issue(client)
        conversation = create(client, token)
        key = uuid4()
        sent = client.post(
            "/questions",
            params={"conversation_id": conversation},
            headers=auth(token) | {"Origin": ORIGIN, "Idempotency-Key": str(key)},
            json={"question": "  그대로 남길 질문  "},
        )
        assert sent.status_code == 503
        monkeypatch.setattr("law_rag_api.question_routes.run_question", unexpected)
        monkeypatch.setattr("law_rag_api.question_stream.run_question", unexpected)
        for _ in range(3):
            result = client.get(location(conversation, key), headers=auth(token))
            assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
            data = result.json()
            assert data["state"] == "failed" and data["terminal_event"]["code"] == "ai_disabled"
            assert data["request_id"] == sent.headers["x-request-id"]
            assert data["question"]["question"] == "  그대로 남길 질문  "
            assert "credential" not in data
        assert client.get(location(conversation, key), headers=auth(other)).status_code == 404
        assert client.get(location(conversation, uuid4()), headers=auth(token)).status_code == 404
        assert client.get(location(conversation, key)).status_code == 401
        with engine.connect() as connection:
            assert (
                connection.scalar(
                    text("SELECT count(*) FROM chat.runs WHERE conversation_id=:id"),
                    {"id": UUID(conversation)},
                )
                == 1
            )
            assert (
                connection.scalar(
                    text("SELECT count(*) FROM chat.messages WHERE conversation_id=:id"),
                    {"id": UUID(conversation)},
                )
                == 2
            )


def test_running_status_becomes_the_same_terminal_without_a_second_runner(engine, monkeypatch):
    started, release = threading.Event(), threading.Event()
    calls = []
    delegate = runner(engine, calls)

    async def run(*args, **kwargs):
        started.set()
        assert await asyncio.to_thread(release.wait, 5)
        return await delegate(*args, **kwargs)

    monkeypatch.setattr("law_rag_api.question_routes.run_question", run)
    with TestClient(create_app(config())) as client:
        token = issue(client)
        conversation = create(client, token)
        key = uuid4()
        with ThreadPoolExecutor(max_workers=1) as executor:
            pending = executor.submit(
                client.post,
                "/questions",
                params={"conversation_id": conversation},
                headers=auth(token) | {"Origin": ORIGIN, "Idempotency-Key": str(key)},
                json={"question": "현재 질문"},
            )
            assert started.wait(4)
            try:
                for _ in range(2):
                    state = client.get(location(conversation, key), headers=auth(token)).json()
                    assert state["state"] == "running" and state["terminal_event"] is None
                    assert state["finished_at"] is None
            finally:
                release.set()
            response = pending.result(timeout=4)
        result = client.get(location(conversation, key), headers=auth(token)).json()
        assert result["request_id"] == state["request_id"] == response.json()["request_id"]
        assert result["terminal_event"] == response.json() and len(calls) == 1


def test_lookup_does_not_depend_on_loaded_history_page(engine):
    with TestClient(create_app(config("disabled"))) as client:
        token = issue(client)
        conversation = create(client, token)
        with engine.begin() as connection:
            connection.execute(
                text("""INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
                SELECT :id,n,'user','{"question":"앞선 기록"}' FROM generate_series(1,60) n"""),
                {"id": UUID(conversation)},
            )
        key = uuid4()
        client.post(
            "/questions",
            params={"conversation_id": conversation},
            headers=auth(token) | {"Origin": ORIGIN, "Idempotency-Key": str(key)},
            json={"question": "최근 질문"},
        )
        page = client.get(
            f"/conversations/{conversation}", params={"limit": 50}, headers=auth(token)
        ).json()
        assert len(page["messages"]) == 50 and page["next_cursor"] is not None
        status = client.get(location(conversation, key), headers=auth(token)).json()
        assert status["question"]["question"] == "최근 질문"
        assert status["user_message_id"] not in [
            message["message_id"] for message in page["messages"]
        ]


def test_old_submission_has_no_automatic_expiry(engine):
    with TestClient(create_app(config("disabled"))) as client:
        token = issue(client)
        conversation = create(client, token)
        request, key = uuid4(), uuid4()
        terminal = Failed(request_id=request, sequence=1, event="failed", code="ai_disabled")
        with engine.begin() as connection:
            message = connection.scalar(
                text("""INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
                VALUES(:id,1,'user','{"question":"오래된 질문"}') RETURNING message_id"""),
                {"id": UUID(conversation)},
            )
            connection.execute(
                text("""INSERT INTO chat.runs(request_id,conversation_id,user_message_id,
                state,started_at,finished_at,terminal_event,client_key,input_fingerprint)
                VALUES(:request,:id,:message,'failed','2010-01-01Z','2010-01-01Z',:terminal,:key,:hash)"""),
                {
                    "request": request,
                    "id": UUID(conversation),
                    "message": message,
                    "key": key,
                    "hash": "a" * 64,
                    "terminal": json.dumps(terminal.model_dump(mode="json")),
                },
            )
        result = client.get(location(conversation, key), headers=auth(token))
        assert result.status_code == 200 and result.json()["terminal_event"] == terminal.model_dump(
            mode="json"
        )
