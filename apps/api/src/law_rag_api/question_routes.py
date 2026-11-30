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
from .question_service import QuestionServiceError, run_question
from .settings import Settings
from .source_lookup import SourceDetail, SourceLookupError, lookup_source


def failure_status(code: FailureCode) -> int:
    return (
        422
        if code in {"invalid_request", "budget_exceeded"}
        else 429
        if code == "rate_limited"
        else 504
        if code == "timeout"
        else 503
        if code in {"upstream_unavailable", "corpus_not_ready", "ai_disabled"}
        else 502
        if code == "invalid_response"
        else 500
    )


def question_router(settings: Settings) -> APIRouter:
    router = APIRouter()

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
        response.headers["Cache-Control"] = "no-store"
        try:
            report = await run_question(request.state.request_id, body, settings)
            terminal = report.terminal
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
        request: Request, evidence_id: str, as_of: CalendarDate, response: Response
    ) -> SourceDetail | JSONResponse:
        response.headers["Cache-Control"] = "no-store"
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

    return router
