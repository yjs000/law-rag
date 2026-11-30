"""Validated HTTP publication; never expose execution state or provider details."""

from datetime import UTC, datetime

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from .citations import CitationError
from .contracts import CalendarDate, QuestionRequest
from .errors import ErrorResponse, error_response
from .events import Cancelled, Failed, FailureCode
from .execution import Terminal
from .nvidia_embeddings import EmbeddingError
from .nvidia_generation import GenerationError
from .provider_budget import ProviderBudgetError
from .question_admission import QuestionAdmissionError
from .question_service import QuestionServiceError, run_question
from .question_stream import stream_router
from .settings import Settings
from .source_lookup import SourceDetail, SourceLookupError, lookup_source


def failure_status(code: FailureCode) -> int:
    return {
        "invalid_request": 422,
        "budget_exceeded": 422,
        "rate_limited": 429,
        "timeout": 504,
        "upstream_unavailable": 503,
        "corpus_not_ready": 503,
        "ai_disabled": 503,
        "provider_access_denied": 503,
        "invalid_response": 502,
        "internal_error": 500,
    }[code]


def question_router(settings: Settings) -> APIRouter:
    router = APIRouter(max_body_size=64 * 1024)

    @router.post(
        "/questions",
        response_model=Terminal,
        responses={
            422: {"model": ErrorResponse | Failed},
            429: {"model": Failed},
            502: {"model": Failed},
            503: {"model": Failed},
            504: {"model": Failed},
            409: {"model": Cancelled},
            500: {"model": ErrorResponse | Failed},
        },
    )
    async def question(request: Request, body: QuestionRequest, response: Response) -> Terminal:
        try:
            report = await run_question(request.state.request_id, body, settings)
            terminal = report.terminal
        except TimeoutError:
            terminal = Failed(
                request_id=request.state.request_id,
                sequence=1,
                event="failed",
                code="timeout",
            )
        except QuestionAdmissionError as error:
            if error.retry_after is not None:
                response.headers["Retry-After"] = str(error.retry_after)
            terminal = Failed(
                request_id=request.state.request_id,
                sequence=1,
                event="failed",
                retry_after_seconds=error.retry_after,
                code="rate_limited"
                if error.code == "rate_limited"
                else "corpus_not_ready"
                if error.code == "corpus_not_ready"
                else "upstream_unavailable",
            )
        except QuestionServiceError as error:
            terminal = Failed(
                request_id=request.state.request_id,
                sequence=1,
                event="failed",
                code="ai_disabled" if str(error) == "ai_disabled" else "upstream_unavailable",
            )
        except (EmbeddingError, GenerationError, ProviderBudgetError):
            terminal = Failed(
                request_id=request.state.request_id,
                sequence=1,
                event="failed",
                code="upstream_unavailable",
            )
        if isinstance(terminal, Failed):
            response.status_code = failure_status(terminal.code)
            if terminal.retry_after_seconds is not None:
                response.headers["Retry-After"] = str(terminal.retry_after_seconds)
        elif isinstance(terminal, Cancelled):
            response.status_code = 409
        return terminal

    @router.get(
        "/sources/{evidence_id}",
        response_model=SourceDetail,
        responses={
            422: {"model": ErrorResponse},
            404: {"model": ErrorResponse},
            503: {"model": ErrorResponse},
            504: {"model": ErrorResponse},
            500: {"model": ErrorResponse},
        },
    )
    async def source(
        request: Request, evidence_id: str, as_of: CalendarDate
    ) -> SourceDetail | JSONResponse:
        if settings.database_url is None:
            return error_response(request.scope, 503, code="corpus_not_ready")
        try:
            return await lookup_source(
                evidence_id, as_of, database_url=settings.database_url, now=datetime.now(UTC)
            )
        except SourceLookupError as error:
            if str(error) == "source_not_found":
                return error_response(request.scope, 404)
            code: FailureCode = (
                "corpus_not_ready"
                if str(error) in {"source_not_ready", "source_changed"}
                else "timeout"
                if str(error) == "source_lookup_timeout"
                else "upstream_unavailable"
            )
            return error_response(request.scope, failure_status(code), code=code)
        except CitationError as error:
            code = (
                "timeout"
                if str(error) == "citation_timeout"
                else "corpus_not_ready"
                if str(error) == "citation_sources_not_ready"
                else "upstream_unavailable"
            )
            return error_response(request.scope, failure_status(code), code=code)

    router.include_router(stream_router(settings))
    return router
