"""HTTP error boundary: return fixed public messages, never raw exception data."""

from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .contracts import Contract


class ErrorResponse(Contract):
    request_id: UUID
    code: Literal["invalid_request", "not_found", "http_error", "internal_error"]
    message: str


def error_response(scope: Scope, status: int) -> JSONResponse:
    code: Literal["invalid_request", "not_found", "http_error", "internal_error"]
    if status == 422:
        code, message = "invalid_request", "입력 내용을 확인해 주세요."
    elif status == 404:
        code, message = "not_found", "요청한 주소를 찾을 수 없습니다."
    elif status >= 500:
        code, message = "internal_error", "처리하지 못했습니다. 잠시 후 다시 시도해 주세요."
    else:
        code, message = "http_error", "요청을 처리할 수 없습니다."
    body = ErrorResponse(request_id=scope["state"]["request_id"], code=code, message=message)
    return JSONResponse(body.model_dump(mode="json"), status_code=status)


class ErrorBoundary:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = uuid4()
        scope.setdefault("state", {})["request_id"] = request_id
        started = False

        async def send_response(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                message.setdefault("headers", []).append(
                    (b"x-request-id", str(request_id).encode("ascii"))
                )
            await send(message)

        try:
            await self.app(scope, receive, send_response)
        except Exception:
            if started:
                # A second response is illegal; suppress sensitive exception context.
                raise RuntimeError("response stream interrupted") from None
            await error_response(scope, 500)(scope, receive, send_response)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, error: RequestValidationError) -> JSONResponse:
        return error_response(request.scope, 422)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        return error_response(request.scope, error.status_code)

    app.add_middleware(ErrorBoundary)
