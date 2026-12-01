import asyncio
import json

import pytest
from asgi_harness import HTTPHarness

from law_rag_api.request_lifetime import RequestLifetime


@pytest.mark.parametrize(
    "path,spec",
    [
        ("/questions", "2.4"),
        ("/questions/stream", "2.3"),
        ("/sources/e:test", "2.4"),
        ("/anonymous-owners", "2.4"),
        ("/conversations/x", "2.4"),
    ],
)
def test_disconnect_cancels_and_awaits_owned_work_without_writing_after_close(path, spec):
    closed, started = [], asyncio.Event()

    async def app(scope, receive, send):
        await receive()
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            closed.append(True)

    async def scenario():
        harness = HTTPHarness(RequestLifetime(app), path, spec=spec)
        task = asyncio.create_task(harness.run())
        async with asyncio.timeout(2):
            await started.wait()
            harness.disconnect()
            await task
        assert not harness.messages and harness.writes_after_close == 0

    asyncio.run(scenario())
    assert closed == [True]


def test_body_relay_preserves_unicode_whitespace_and_fragment_boundaries():
    original = {"question": "  긴 한글 질문  ", "as_of": "2026-11-30"}
    payload = json.dumps(original, ensure_ascii=False).encode()
    received = []

    async def app(scope, receive, send):
        while True:
            message = await receive()
            received.append(message["body"])
            if not message["more_body"]:
                break
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok", "more_body": False})

    async def scenario():
        fragments = [payload[:17], payload[17:23], payload[23:]]
        harness = HTTPHarness(RequestLifetime(app), "/questions", chunks=fragments)
        await harness.run()
        assert received == fragments
        assert json.loads(b"".join(received)) == original

    asyncio.run(scenario())


def test_normal_final_body_disconnect_does_not_interrupt_cleanup():
    finished, cleaned, release, disconnect_read = (asyncio.Event() for _ in range(4))
    cancelled = []

    async def app(scope, receive, send):
        await receive()
        try:
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok", "more_body": False})
            await release.wait()
            cleaned.set()
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    calls = 0

    async def receive():
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"type": "http.request", "body": b"", "more_body": False}
        await finished.wait()
        disconnect_read.set()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.body":
            finished.set()

    async def scenario():
        task = asyncio.create_task(
            RequestLifetime(app)({"type": "http", "path": "/questions"}, receive, send)
        )
        async with asyncio.timeout(2):
            await disconnect_read.wait()
            await asyncio.sleep(0)
            assert not task.done() and not cancelled
            release.set()
            await task

    asyncio.run(scenario())
    assert cleaned.is_set() and not cancelled


def test_parent_cancellation_propagates_after_children_finish_cleanup():
    started, cleaned = asyncio.Event(), []

    async def app(scope, receive, send):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaned.append(True)

    async def scenario():
        harness = HTTPHarness(RequestLifetime(app), "/questions")
        task = asyncio.create_task(harness.run())
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert cleaned == [True]


def test_broken_send_is_connection_termination_without_second_response():
    cleaned = []

    async def app(scope, receive, send):
        try:
            await send({"type": "http.response.start", "status": 200, "headers": []})
        finally:
            cleaned.append(True)

    async def send(message):
        raise OSError("private connection details")

    async def receive():
        await asyncio.Event().wait()

    asyncio.run(RequestLifetime(app)({"type": "http", "path": "/questions"}, receive, send))
    assert cleaned == [True]
