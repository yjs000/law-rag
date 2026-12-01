"""Anonymous bearer ownership and explicit discard, without time-based expiry."""

import hashlib
import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from .contracts import Contract
from .database import create_async_database_engine
from .errors import PublicHTTPError
from .settings import Settings


class EmptyRequest(Contract):
    pass


class IssuedOwner(Contract):
    credential: SecretStr


class CurrentOwner(Contract):
    owner_id: UUID


def bearer_digest(authorization: str | None) -> str:
    if not authorization or not re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}", authorization):
        raise PublicHTTPError(401, "http_error")
    return hashlib.sha256(authorization[7:].encode("ascii")).hexdigest()


def require_browser_mutation(request: Request, settings: Settings) -> None:
    # Origin is a browser boundary, not a replacement for bearer authorization.
    if request.headers.get("origin") not in settings.allowed_origins:
        raise PublicHTTPError(403, "http_error")
    if (
        request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        != "application/json"
    ):
        raise PublicHTTPError(415, "http_error")


@asynccontextmanager
async def ownership_connection(settings: Settings) -> AsyncIterator[AsyncConnection]:
    if settings.database_url is None:
        raise PublicHTTPError(503, code="upstream_unavailable")
    engine = create_async_database_engine(settings.database_url)
    try:
        async with engine.begin() as connection:
            yield connection
    except SQLAlchemyError:
        raise PublicHTTPError(503, code="upstream_unavailable") from None
    finally:
        await engine.dispose()


async def require_owner(connection: AsyncConnection, authorization: str | None) -> UUID:
    digest = bearer_digest(authorization)
    owner = await connection.scalar(
        text("SELECT owner_id FROM chat.owners WHERE credential_digest=:digest FOR KEY SHARE"),
        {"digest": digest},
    )
    if owner is None:
        raise PublicHTTPError(401, "http_error")
    return UUID(str(owner))


async def require_owned_conversation(
    connection: AsyncConnection, owner_id: UUID, conversation_id: UUID, *, for_update: bool = False
) -> None:
    owned = await connection.scalar(
        text(
            """SELECT conversation_id FROM chat.conversations
             WHERE owner_id=:owner AND conversation_id=:conversation"""
            + (" FOR UPDATE" if for_update else " FOR KEY SHARE")
        ),
        {"owner": owner_id, "conversation": conversation_id},
    )
    if owned is None:
        raise PublicHTTPError(404, "not_found")


def ownership_router(settings: Settings) -> APIRouter:
    router = APIRouter(max_body_size=1024)

    @router.post("/anonymous-owners", response_model=IssuedOwner, status_code=201)
    async def issue(request: Request, body: EmptyRequest) -> Response:
        require_browser_mutation(request, settings)
        if request.headers.get("authorization"):
            # Issuance must not silently replace a credential already in use.
            raise PublicHTTPError(409, "http_error")
        credential = secrets.token_urlsafe(32)
        digest = hashlib.sha256(credential.encode("ascii")).hexdigest()
        async with ownership_connection(settings) as connection:
            await connection.execute(
                text("INSERT INTO chat.owners(credential_digest) VALUES(:digest)"),
                {"digest": digest},
            )
        # SecretStr redacts normal serialization. Expose only this one issuance response.
        return JSONResponse({"credential": credential}, status_code=201)

    @router.get("/anonymous-owners/current", response_model=CurrentOwner)
    async def current(request: Request) -> CurrentOwner:
        authorization = request.headers.get("authorization")
        bearer_digest(authorization)  # Missing credentials never need a database connection.
        async with ownership_connection(settings) as connection:
            return CurrentOwner(owner_id=await require_owner(connection, authorization))

    @router.post("/anonymous-owners/current/discard", status_code=204)
    async def discard(request: Request, body: EmptyRequest) -> Response:
        require_browser_mutation(request, settings)
        digest = bearer_digest(request.headers.get("authorization"))
        async with ownership_connection(settings) as connection:
            # Missing rows deliberately succeed so a lost success response can be retried.
            # Current FK cascades remove originals and executions atomically.
            await connection.execute(
                text("DELETE FROM chat.owners WHERE credential_digest=:digest"),
                {"digest": digest},
            )
        return Response(status_code=204)

    return router
