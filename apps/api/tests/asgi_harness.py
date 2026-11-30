"""Drive real ASGI requests with controlled body fragments and disconnects."""

import asyncio
import json


class HTTPHarness:
    def __init__(self, app, path, *, body=None, method="POST", spec="2.4", query=b"", chunks=None):
        self.app = app
        self.scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": spec},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": query,
            "root_path": "",
            "headers": [(b"content-type", b"application/json")],
            "server": ("testserver", 80),
            "client": ("127.0.0.1", 54321),
        }
        self.incoming = asyncio.Queue()
        data = json.dumps(body or {}, ensure_ascii=False).encode()
        fragments = chunks if chunks is not None else [data if method == "POST" else b""]
        for index, fragment in enumerate(fragments):
            self.incoming.put_nowait(
                {"type": "http.request", "body": fragment, "more_body": index < len(fragments) - 1}
            )
        self.messages = []
        self.closed = False
        self.writes_after_close = 0

    async def receive(self):
        return await self.incoming.get()

    async def send(self, message):
        if self.closed:
            self.writes_after_close += 1
        self.messages.append(message)

    def disconnect(self):
        self.closed = True
        self.incoming.put_nowait({"type": "http.disconnect"})

    async def run(self):
        await self.app(self.scope, self.receive, self.send)
