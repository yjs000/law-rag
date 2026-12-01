"""Bounded provider SSE collection; never publish unverified deltas or reasoning."""

import json
from collections.abc import AsyncIterable, AsyncIterator
from typing import Any

from .answering import GenerationOutputFailure

MAX_WIRE_BYTES = 2 * 1024 * 1024
MAX_EVENT_BYTES = 64 * 1024


class NVIDIAStreamError(ValueError):
    def __init__(self, reason: GenerationOutputFailure, *, status: int | None = None) -> None:
        self.reason, self.status = reason, status
        super().__init__(reason)


async def _data_events(lines: AsyncIterable[bytes]) -> AsyncIterator[str]:
    total, event_size = 0, 0
    fields: list[bytes] = []
    async for line in lines:
        total += len(line)
        event_size += len(line)
        if total > MAX_WIRE_BYTES or event_size > MAX_EVENT_BYTES:
            raise NVIDIAStreamError("oversized")
        line = line.rstrip(b"\r\n")
        if not line:
            if fields:
                yield b"\n".join(fields).decode("utf-8")
            fields, event_size = [], 0
        elif line.startswith(b"data:"):
            value = line[5:]
            fields.append(value[1:] if value.startswith(b" ") else value)
        # Other SSE fields and comments carry no model output.
    if fields:
        raise NVIDIAStreamError("incomplete_stream")


async def collect_completion(
    client: Any, payload: dict[str, Any], headers: dict[str, str], model: str
) -> str:
    """One SDK-authenticated POST; stop at DONE and always close its session.

    Raw deltas are checked before the SDK can discard model/choice identity.
    Only content and available usage survive; reasoning is never accumulated.
    """
    response, session = await client._post_async(
        client.infer_url, payload=payload, extra_headers={**headers, "Accept": "text/event-stream"}
    )
    fragments: list[str] = []
    size, finished, done, role_seen = 0, False, False, False
    usage: dict[str, Any] = {}
    try:
        if response.status != 200:
            raise NVIDIAStreamError("envelope", status=response.status)
        async for data in _data_events(response.content):
            if data == "[DONE]":
                done = True
                break
            frame = json.loads(data)
            choices = frame["choices"]
            if not isinstance(choices, list) or frame.get("model") not in {None, model}:
                raise NVIDIAStreamError("envelope")
            if isinstance(frame.get("usage"), dict):
                usage = frame["usage"]
            if not choices and isinstance(frame.get("usage"), dict):
                continue
            if len(choices) != 1 or frame.get("model") != model:
                raise NVIDIAStreamError("envelope")
            choice = choices[0]
            delta = choice["delta"]
            if choice.get("index") != 0 or not isinstance(delta, dict):
                raise NVIDIAStreamError("envelope")
            if delta.get("role") not in {None, "assistant"} or finished:
                raise NVIDIAStreamError("envelope")
            role_seen = role_seen or delta.get("role") == "assistant"
            if delta.get("tool_calls"):
                raise NVIDIAStreamError("tool_call")
            content = delta.get("content")
            if content is not None:
                if not isinstance(content, str):
                    raise NVIDIAStreamError("non_text")
                size += len(content)
                if size > 16000:
                    raise NVIDIAStreamError("oversized")
                fragments.append(content)
            finish = choice.get("finish_reason")
            if finish is not None:
                if finish != "stop":
                    raise NVIDIAStreamError(
                        "truncated" if finish == "length" else "finish_rejected"
                    )
                finished = True
        if not done or not finished:
            raise NVIDIAStreamError("incomplete_stream")
        if not role_seen:
            raise NVIDIAStreamError("envelope")
        return json.dumps(
            {
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "".join(fragments)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": usage,
            }
        )
    except NVIDIAStreamError:
        raise
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeError, IndexError):
        raise NVIDIAStreamError("envelope") from None
    finally:
        await session.close()
