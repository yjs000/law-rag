"""Authenticated fact proposals, explicit changes, and bounded immutable history."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from .anonymous_ownership import (
    bearer_digest,
    ownership_connection,
    require_browser_mutation,
    require_owned_conversation,
    require_owner,
)
from .contracts import Contract
from .current_memory import ActiveMemoryPage, active_memory_page
from .errors import PublicHTTPError
from .memory_contracts import MemorySource, MemoryVersion, OriginalRecord, verify_original
from .memory_records import (
    MemoryChange,
    MemoryProposal,
    MemoryRecordError,
    change_memory,
    latest_memory,
    memory_from_row,
    propose_memory,
)
from .settings import Settings


class MemoryOriginal(Contract):
    memory_id: UUID
    version: int
    source: MemorySource
    original_text: str = Field(repr=False)


class MemoryHistory(Contract):
    versions: list[MemoryVersion]
    through_version: int
    next_after_version: int | None


def public_memory_error(error: MemoryRecordError) -> PublicHTTPError:
    if error.code == "not_found":
        return PublicHTTPError(404, "not_found")
    if error.code == "conflict":
        return PublicHTTPError(409, "state_conflict")
    return PublicHTTPError(422, "invalid_request")


def memory_router(settings: Settings) -> APIRouter:
    router = APIRouter(max_body_size=16 * 1024)

    @router.get("/conversations/{conversation_id}/memories", response_model=ActiveMemoryPage)
    async def active(
        request: Request,
        conversation_id: UUID,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        after_memory_id: UUID | None = None,
    ) -> ActiveMemoryPage:
        authorization = request.headers.get("authorization")
        bearer_digest(authorization)
        async with ownership_connection(settings) as connection:
            owner = await require_owner(connection, authorization)
            await require_owned_conversation(connection, owner, conversation_id)
            if after_memory_id:
                exists = await connection.scalar(
                    text("""SELECT memory_id FROM chat.memory_versions
                    WHERE conversation_id=:conversation AND memory_id=:memory LIMIT 1"""),
                    {"conversation": conversation_id, "memory": after_memory_id},
                )
                if exists is None:
                    raise PublicHTTPError(422, "invalid_request")
            return await active_memory_page(
                connection, conversation_id, limit=limit, after=after_memory_id
            )

    @router.post(
        "/conversations/{conversation_id}/memories", response_model=MemoryVersion, status_code=201
    )
    async def propose(
        request: Request, conversation_id: UUID, body: MemoryProposal
    ) -> MemoryVersion:
        require_browser_mutation(request, settings)
        authorization = request.headers.get("authorization")
        bearer_digest(authorization)
        async with ownership_connection(settings) as connection:
            owner = await require_owner(connection, authorization)
            await require_owned_conversation(connection, owner, conversation_id, for_update=True)
            try:
                return await propose_memory(connection, conversation_id, body)
            except MemoryRecordError as error:
                raise public_memory_error(error) from None

    @router.post(
        "/conversations/{conversation_id}/memories/{memory_id}/changes",
        response_model=MemoryVersion,
    )
    async def change(
        request: Request, conversation_id: UUID, memory_id: UUID, body: MemoryChange
    ) -> MemoryVersion:
        require_browser_mutation(request, settings)
        authorization = request.headers.get("authorization")
        bearer_digest(authorization)
        async with ownership_connection(settings) as connection:
            owner = await require_owner(connection, authorization)
            await require_owned_conversation(connection, owner, conversation_id, for_update=True)
            try:
                return await change_memory(connection, conversation_id, memory_id, body)
            except MemoryRecordError as error:
                raise public_memory_error(error) from None
            except IntegrityError:
                raise PublicHTTPError(409, "state_conflict") from None

    @router.get(
        "/conversations/{conversation_id}/memories/{memory_id}/source",
        response_model=MemoryOriginal,
    )
    async def original(
        request: Request,
        conversation_id: UUID,
        memory_id: UUID,
        version: Annotated[int, Query(ge=1, le=2**31 - 1)],
    ) -> MemoryOriginal:
        authorization = request.headers.get("authorization")
        bearer_digest(authorization)
        async with ownership_connection(settings) as connection:
            owner = await require_owner(connection, authorization)
            await require_owned_conversation(connection, owner, conversation_id)
            row = (
                (
                    await connection.execute(
                        text("""SELECT * FROM chat.memory_versions
                    WHERE conversation_id=:conversation AND memory_id=:memory
                    AND version=:version"""),
                        {"conversation": conversation_id, "memory": memory_id, "version": version},
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise PublicHTTPError(404, "not_found")
            memory = memory_from_row(row)
            record = (
                (
                    await connection.execute(
                        text("""SELECT message_id,conversation_id,role,payload FROM chat.messages
                    WHERE conversation_id=:conversation AND message_id=:message"""),
                        {"conversation": conversation_id, "message": memory.source.message_id},
                    )
                )
                .mappings()
                .one()
            )
            original = OriginalRecord.model_validate(dict(record))
            value = verify_original(memory, original)
            return MemoryOriginal(
                memory_id=memory_id, version=version, source=memory.source, original_text=value
            )

    @router.get(
        "/conversations/{conversation_id}/memories/{memory_id}/history",
        response_model=MemoryHistory,
    )
    async def history(
        request: Request,
        conversation_id: UUID,
        memory_id: UUID,
        limit: Annotated[int, Query(ge=1, le=50)] = 20,
        after_version: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
        through_version: Annotated[int | None, Query(ge=1, le=2**31 - 1)] = None,
    ) -> MemoryHistory:
        authorization = request.headers.get("authorization")
        bearer_digest(authorization)
        async with ownership_connection(settings) as connection:
            owner = await require_owner(connection, authorization)
            await require_owned_conversation(connection, owner, conversation_id)
            try:
                current = await latest_memory(connection, conversation_id, memory_id)
            except MemoryRecordError as error:
                raise public_memory_error(error) from None
            through = current.version if through_version is None else through_version
            if through > current.version or after_version > through:
                raise PublicHTTPError(422, "invalid_request")
            rows = (
                (
                    await connection.execute(
                        text("""SELECT * FROM chat.memory_versions
                WHERE conversation_id=:conversation AND memory_id=:memory
                  AND version>:after AND version<=:through ORDER BY version LIMIT :count"""),
                        {
                            "conversation": conversation_id,
                            "memory": memory_id,
                            "after": after_version,
                            "through": through,
                            "count": limit + 1,
                        },
                    )
                )
                .mappings()
                .all()
            )
            items = [memory_from_row(row) for row in rows[:limit]]
            return MemoryHistory(
                versions=items,
                through_version=through,
                next_after_version=items[-1].version if len(rows) > limit else None,
            )

    return router
