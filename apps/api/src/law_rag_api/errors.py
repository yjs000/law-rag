"""HTTP error boundary: return fixed public messages, never raw exception data."""

from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from pydantic import Field, model_validator
from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .contracts import Contract
from .events import FailureCode, can_retry
from .request_lifetime import RequestLifetime

type PublicErrorCode = (
    Literal["not_found", "http_error", "state_conflict", "request_in_progress"] | FailureCode
)

_MESSAGES: dict[PublicErrorCode, str] = {
    "request_in_progress": "이 질문을 처리하고 있습니다. 대화에서 진행 상태를 확인해 주세요.",
    "provider_access_denied": "답변 기능의 이용 설정을 확인해야 합니다.",
    "invalid_request": "입력 내용을 확인해 주세요.",
    "not_found": "요청한 자료를 찾을 수 없습니다.",
    "http_error": "요청을 처리할 수 없습니다.",
    "state_conflict": "자료가 변경되었습니다. 최신 내용을 확인한 뒤 다시 시도해 주세요.",
    "internal_error": "처리하지 못했습니다. 잠시 후 다시 시도해 주세요.",
    "ai_disabled": "현재 답변 기능을 사용할 수 없습니다.",
    "corpus_not_ready": "법률자료가 아직 준비되지 않았습니다. 잠시 후 다시 시도해 주세요.",
    "upstream_unavailable": "연결에 문제가 있습니다. 잠시 후 다시 시도해 주세요.",
    "timeout": "처리 시간이 초과됐습니다. 다시 시도해 주세요.",
    "rate_limited": "요청이 많습니다. 잠시 후 다시 시도해 주세요.",
    "budget_exceeded": "처리 한도를 초과했습니다. 질문을 나누어 다시 시도해 주세요.",
    "invalid_response": "답변 검증을 마치지 못했습니다. 다시 시도해 주세요.",
}


class ErrorResponse(Contract):
    request_id: UUID
    code: PublicErrorCode
    message: str
    retryable: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def retry_policy(self) -> "ErrorResponse":
        expected = can_retry(self.code)
        if "retryable" in self.model_fields_set and self.retryable != expected:
            raise ValueError("retry policy must match failure code")
        object.__setattr__(self, "retryable", expected)
        return self


class PublicHTTPError(HTTPException):
    def __init__(self, status_code: int, code: PublicErrorCode) -> None:
        self.code = code
        super().__init__(status_code=status_code)


def error_response(
    scope: Scope, status: int, *, code: PublicErrorCode | None = None
) -> JSONResponse:
    if code is None:
        code = (
            "invalid_request"
            if status in {413, 422}
            else "not_found"
            if status == 404
            else "internal_error"
            if status >= 500
            else "http_error"
        )
    body = ErrorResponse(
        request_id=scope["state"]["request_id"], code=code, message=_MESSAGES[code]
    )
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
                headers = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() not in {b"x-request-id", b"cache-control"}
                ]
                headers.extend(
                    [
                        (b"x-request-id", str(scope["state"]["request_id"]).encode("ascii")),
                        (b"cache-control", b"no-store"),
                    ]
                )
                message["headers"] = headers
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
        return error_response(
            request.scope,
            error.status_code,
            code=error.code if isinstance(error, PublicHTTPError) else None,
        )

    app.add_middleware(RequestLifetime)
    app.add_middleware(ErrorBoundary)
