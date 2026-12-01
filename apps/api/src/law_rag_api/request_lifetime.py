"""Cancel resource-owning HTTP work when its connection closes, on all ASGI specs."""

import asyncio
from contextlib import suppress

from starlette.requests import ClientDisconnect
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class RequestLifetime:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        managed = path == "/questions" or path.startswith(
            ("/questions/", "/sources/", "/anonymous-owners", "/conversations")
        )
        if scope["type"] != "http" or not managed:
            await self.app(scope, receive, send)
            return
        incoming: asyncio.Queue[Message] = asyncio.Queue(maxsize=1)
        disconnected = asyncio.Event()
        response_finished = False

        async def relay() -> None:
            try:
                while True:
                    message = await receive()  # Exactly one reader of the ASGI channel.
                    if message["type"] == "http.disconnect":
                        disconnected.set()
                        await incoming.put(message)
                        return
                    await incoming.put(message)  # Preserve bytes and backpressure.
            except asyncio.CancelledError:
                raise
            except Exception:
                disconnected.set()  # A broken receive channel cannot support more work.

        async def forwarded_receive() -> Message:
            if disconnected.is_set() and incoming.empty():
                return {"type": "http.disconnect"}
            return await incoming.get()

        async def watched_send(message: Message) -> None:
            nonlocal response_finished
            if disconnected.is_set():
                raise ClientDisconnect()
            try:
                await send(message)
            except OSError:
                disconnected.set()
                raise ClientDisconnect() from None
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                response_finished = True

        async def run_app() -> None:
            await self.app(scope, forwarded_receive, watched_send)

        work = asyncio.create_task(run_app())
        receiver = asyncio.create_task(relay())
        watcher = asyncio.create_task(disconnected.wait())
        try:
            done, _ = await asyncio.wait((work, watcher), return_when=asyncio.FIRST_COMPLETED)
            if watcher in done and not response_finished:
                if not work.done():
                    work.cancel()
                with suppress(asyncio.CancelledError, ClientDisconnect):
                    await work
            else:
                # ASGI may report disconnect immediately after a normal final body.
                # Let already-completed responses finish their resource cleanup.
                with suppress(ClientDisconnect):
                    await work
        finally:
            for task in (work, receiver, watcher):
                if not task.done():
                    task.cancel()
            await asyncio.gather(work, receiver, watcher, return_exceptions=True)
