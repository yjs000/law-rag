import asyncio
import json

import pytest

from law_rag_api.nvidia_stream import NVIDIAStreamError, collect_completion

MODEL = "test-model"


def frame(content="", *, finish=None, **delta):
    return {
        "model": MODEL,
        "choices": [
            {
                "index": 0,
                "delta": {"role": "assistant", "content": content, **delta},
                "finish_reason": finish,
            }
        ],
    }


class Client:
    infer_url = "https://test.invalid"

    def __init__(self, events, *, hang=False):
        self.events, self.hang = events, hang
        self.closed = False
        self.calls = 0

    async def _post_async(self, *args, **kwargs):
        self.calls += 1
        assert kwargs["extra_headers"]["Accept"] == "text/event-stream"
        client = self

        class Response:
            status = 200

            @property
            def content(self):
                async def lines():
                    yield b": heartbeat\n"
                    yield b"\n"
                    for value in client.events:
                        text = (
                            value
                            if isinstance(value, str)
                            else json.dumps(value, ensure_ascii=False)
                        )
                        yield ("data: " + text + "\r\n").encode()
                        yield b"\r\n"
                    if client.hang:
                        await asyncio.Event().wait()

                return lines()

        return Response(), self

    async def close(self):
        self.closed = True


def test_collects_only_content_and_usage_then_closes_without_eof():
    client = Client(
        [
            frame("첫😀", reasoning_content="private chain"),
            frame(" 문장", finish="stop"),
            {"model": MODEL, "choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 5}},
            "[DONE]",
        ],
        hang=True,
    )
    result = asyncio.run(collect_completion(client, {"stream": True}, {}, MODEL))
    value = json.loads(result)
    assert value["choices"][0]["message"]["content"] == "첫😀 문장"
    assert value["usage"]["completion_tokens"] == 5
    assert "private chain" not in result and "reasoning" not in result
    assert client.calls == 1 and client.closed


@pytest.mark.parametrize(
    ("events", "reason"),
    [
        ([frame("unfinished")], "incomplete_stream"),
        ([frame("unfinished"), "[DONE]"], "incomplete_stream"),
        ([frame("partial", finish="length"), "[DONE]"], "truncated"),
        ([frame("x" * 16001, finish="stop"), "[DONE]"], "oversized"),
        ([frame("", finish="stop", role="user"), "[DONE]"], "envelope"),
        ([frame("", finish="stop", role=None), "[DONE]"], "envelope"),
        ([frame("", finish="stop", tool_calls=[{"id": "private"}]), "[DONE]"], "tool_call"),
        ([frame("end", finish="stop"), frame("extra"), "[DONE]"], "envelope"),
        ([{"model": "wrong", "choices": []}, "[DONE]"], "envelope"),
    ],
)
def test_bad_frames_never_return_partial_completion(events, reason):
    client = Client(events)
    with pytest.raises(NVIDIAStreamError) as error:
        asyncio.run(collect_completion(client, {}, {}, MODEL))
    assert error.value.reason == reason
    assert "private" not in str(error.value)
    assert client.closed and client.calls == 1


def test_cancellation_closes_active_provider_stream():
    client = Client([frame("not yet validated")], hang=True)

    async def scenario():
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.01):
                await collect_completion(client, {}, {}, MODEL)

    asyncio.run(scenario())
    assert client.closed and client.calls == 1
