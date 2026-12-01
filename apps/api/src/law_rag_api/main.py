from collections.abc import Callable
from typing import Literal

from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from .anonymous_ownership import ownership_router
from .conversation_routes import conversation_router
from .database import check_database
from .errors import install_error_handlers
from .memory_routes import memory_router
from .question_routes import question_router
from .settings import Settings, get_settings


class HealthResponse(BaseModel):
    status: Literal["ok"] = "ok"


class ReadinessResponse(BaseModel):
    status: Literal["ready", "unavailable"]
    database: Literal["ok", "unavailable"]


def create_app(
    settings: Settings | None = None, database_probe: Callable[[], bool] | None = None
) -> FastAPI:
    config = settings if settings is not None else get_settings()
    application = FastAPI(title="law-rag-api", version="0.1.0")
    install_error_handlers(application)
    probe = (
        database_probe
        if database_probe is not None
        else lambda: check_database(config.database_url)
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=config.allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Authorization", "Idempotency-Key"],
        expose_headers=["X-Request-ID", "Retry-After"],
    )

    @application.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        # Liveness does not initialize providers or contact the database.
        return HealthResponse()

    @application.get("/ready", response_model=ReadinessResponse)
    def readiness(response: Response) -> ReadinessResponse:
        if probe():
            return ReadinessResponse(status="ready", database="ok")
        response.status_code = 503
        return ReadinessResponse(status="unavailable", database="unavailable")

    application.include_router(ownership_router(config))
    application.include_router(conversation_router(config))
    application.include_router(memory_router(config))
    application.include_router(question_router(config))
    return application


app = create_app()
