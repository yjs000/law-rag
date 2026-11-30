import asyncio
import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from test_nvidia_generation import context as context

from law_rag_api.contracts import Answered, Claim
from law_rag_api.events import Completed, Failed, Progress
from law_rag_api.execution import ExecutionReport
from law_rag_api.main import create_app
from law_rag_api.question_stream import stream_question_events
from law_rag_api.settings import Settings


def config():
    return Settings(_env_file=None, ai_mode="live", nvidia_api_key="synthetic", database_url=None)


def runner(context, *, released=None, closed=None, bad=None):
    async def run(request_id, question, settings, *, on_event):
        try:
            on_event(
                Progress(request_id=request_id, sequence=1, event="progress", phase="accepted")
            )
            if released is not None:
                await released.wait()
            if bad == "raise":
                raise RuntimeError("private provider details and synthetic-secret")
            if bad == "duplicate_phase":
                on_event(
                    Progress(request_id=request_id, sequence=2, event="progress", phase="accepted")
                )
            if bad == "other_id":
                on_event(
                    Progress(request_id=uuid4(), sequence=2, event="progress", phase="generating")
                )
            if bad == "gap":
                on_event(
                    Progress(
                        request_id=request_id, sequence=3, event="progress", phase="generating"
                    )
                )
            answer = Answered(
                request_id=request_id,
                as_of=context[1].as_of,
                status="answered",
                claims=(Claim(text="검증된 최종 본문", evidence_ids=("e:test",)),),
                evidence=(context[1].items[0].evidence,),
            )
            terminal = Completed(
                request_id=request_id, sequence=2, event="completed", answer=answer
            )
            on_event(terminal)
            if bad == "after_terminal":
                on_event(
                    Failed(request_id=request_id, sequence=3, event="failed", code="internal_error")
                )
            return ExecutionReport(
                terminal=terminal,
                model_calls=2,
                reserved_calls=2,
                phases=("accepted",),
                elapsed_ms=1,
                terminal_delivered=True,
            )
        finally:
            if closed is not None:
                closed.append(True)

    return run


def parse_frames(text):
    frames = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        row = {}
        for line in block.splitlines():
            if line.startswith(":"):
                continue
            key, _, value = line.partition(":")
            if key in {"data", "id", "event"}:
                row[key] = value.lstrip()
        if "data" in row:
            row["data"] = json.loads(row["data"])
            frames.append(row)
    return frames


def test_native_sse_frames_have_server_ids_and_only_verified_final_body(context, monkeypatch):
    monkeypatch.setattr("law_rag_api.question_stream.run_question", runner(context))
    with TestClient(create_app(config())) as api:
        response = api.post("/questions/stream", json={"question": "태양광 정의"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert "no-store" in response.headers["cache-control"]
    assert response.headers["x-accel-buffering"] == "no"
    frames = parse_frames(response.text)
    assert [frame["event"] for frame in frames] == ["progress", "completed"]
    for number, frame in enumerate(frames, 1):
        assert frame["data"]["sequence"] == number
        assert frame["id"] == f"{response.headers['x-request-id']}:{number}"
        assert frame["data"]["request_id"] == response.headers["x-request-id"]
    assert "검증된 최종 본문" not in json.dumps(frames[0], ensure_ascii=False)


def test_first_progress_is_available_before_generator_finishes(context, monkeypatch):
    released, closed = asyncio.Event(), []
    monkeypatch.setattr(
        "law_rag_api.question_stream.run_question",
        runner(context, released=released, closed=closed),
    )

    async def scenario():
        events = stream_question_events(uuid4(), context[0], config())
        first = await anext(events)
        assert first.event == "progress" and not closed
        released.set()
        final = await anext(events)
        assert final.event == "completed"
        with pytest.raises(StopAsyncIteration):
            await anext(events)

    asyncio.run(scenario())
    assert closed == [True]


@pytest.mark.parametrize(
    "bad,code",
    [
        ("raise", "internal_error"),
        ("duplicate_phase", "invalid_response"),
        ("other_id", "invalid_response"),
        ("gap", "invalid_response"),
    ],
)
def test_bad_producer_contract_is_one_sanitized_terminal(context, monkeypatch, bad, code):
    monkeypatch.setattr("law_rag_api.question_stream.run_question", runner(context, bad=bad))
    with TestClient(create_app(config())) as api:
        response = api.post("/questions/stream", json={"question": "태양광 정의"})
    frames = parse_frames(response.text)
    assert [frame["event"] for frame in frames] == ["progress", "failed"]
    assert frames[-1]["data"]["code"] == code
    assert "synthetic-secret" not in response.text and "private provider" not in response.text


def test_no_frame_after_terminal_even_if_producer_emits_more(context, monkeypatch):
    monkeypatch.setattr(
        "law_rag_api.question_stream.run_question", runner(context, bad="after_terminal")
    )
    with TestClient(create_app(config())) as api:
        response = api.post("/questions/stream", json={"question": "태양광 정의"})
    assert [frame["event"] for frame in parse_frames(response.text)] == ["progress", "completed"]


def test_generator_close_cancels_and_awaits_active_producer(context, monkeypatch):
    closed = []
    monkeypatch.setattr(
        "law_rag_api.question_stream.run_question",
        runner(context, released=asyncio.Event(), closed=closed),
    )

    async def scenario():
        events = stream_question_events(uuid4(), context[0], config())
        assert (await anext(events)).event == "progress"
        await events.aclose()

    asyncio.run(scenario())
    assert closed == [True]


def test_timeout_without_terminal_is_a_fixed_failure(context, monkeypatch):
    monkeypatch.setattr("law_rag_api.question_stream.STREAM_TIMEOUT_SECONDS", 0.02)
    closed = []
    monkeypatch.setattr(
        "law_rag_api.question_stream.run_question",
        runner(context, released=asyncio.Event(), closed=closed),
    )
    with TestClient(create_app(config())) as api:
        response = api.post("/questions/stream", json={"question": "태양광 정의"})
    frames = parse_frames(response.text)
    assert frames[-1]["data"]["code"] == "timeout" and closed == [True]


def test_disabled_invalid_and_resume_requests_fail_before_streaming(monkeypatch):
    async def unexpected(*args, **kwargs):
        pytest.fail("must not start an execution")

    monkeypatch.setattr("law_rag_api.question_stream.run_question", unexpected)
    disabled = Settings(
        _env_file=None,
        ai_mode="disabled",
        database_url=None,
        nvidia_api_key=None,
        law_api_oc=None,
        supabase_secret_key=None,
    )
    with TestClient(create_app(disabled)) as api:
        response = api.post("/questions/stream", json={"question": "태양광 질문"})
        assert response.status_code == 503 and response.json()["code"] == "ai_disabled"
        response = api.post("/questions/stream", json={"question": " "})
        assert response.status_code == 422 and response.json()["code"] == "invalid_request"
    with TestClient(create_app(config())) as api:
        response = api.post(
            "/questions/stream",
            json={"question": "태양광 질문"},
            headers={"Last-Event-ID": "old-id"},
        )
        assert response.status_code == 422 and response.json()["code"] == "invalid_request"
