"""Owner-scoped conversation reads with bounded keyset pagination."""

import base64
import binascii
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import AwareDatetime, Field, JsonValue, ValidationError, model_validator
from sqlalchemy import text

from .anonymous_ownership import (
    EmptyRequest,
    bearer_digest,
    ownership_connection,
    require_browser_mutation,
    require_owned_conversation,
    require_owner,
)
from .contracts import Contract, QuestionRequest
from .errors import PublicHTTPError
from .execution import Terminal
from .settings import Settings


class Conversation(Contract):
    conversation_id: UUID
    created_at: datetime


class ConversationPage(Contract):
    items: list[Conversation]
    next_cursor: str | None


class RunSummary(Contract):
    request_id: UUID
    state: Literal["running", "completed", "failed", "cancelled"]
    started_at: datetime
    finished_at: datetime | None


class SubmissionStatus(RunSummary):
    user_message_id: UUID
    question: QuestionRequest = Field(repr=False)
    terminal_event: Terminal | None = Field(repr=False)

    @model_validator(mode="after")
    def matching_run(self) -> "SubmissionStatus":
        terminal = self.terminal_event
        if self.state == "running":
            if terminal is not None or self.finished_at is not None:
                raise ValueError("invalid_running_submission")
        elif (
            terminal is None
            or terminal.request_id != self.request_id
            or terminal.event != self.state
            or self.finished_at is None
        ):
            raise ValueError("invalid_terminal_submission")
        return self


class StoredMessage(Contract):
    message_id: UUID
    ordinal: int
    role: Literal["user", "assistant"]
    payload: dict[str, JsonValue] = Field(repr=False)
    created_at: datetime
    execution: RunSummary | None


class ConversationDetail(Conversation):
    messages: list[StoredMessage]
    next_cursor: str | None


class ListCursor(Contract):
    owner_id: UUID
    before_time: AwareDatetime
    before_id: UUID


class MessageCursor(Contract):
    owner_id: UUID
    conversation_id: UUID
    after: int = Field(ge=1, le=2**63 - 1, strict=True)
    through: int = Field(ge=1, le=2**63 - 1, strict=True)


def encode_cursor(cursor: ListCursor | MessageCursor) -> str:
    # These positions contain no credentials and grant no authority.
    return base64.urlsafe_b64encode(cursor.model_dump_json().encode()).decode()


def decode_cursor[T: Contract](value: str, kind: type[T]) -> T:
    try:
        raw = base64.b64decode(value, altchars=b"-_", validate=True)
        return kind.model_validate_json(raw)
    except (ValueError, binascii.Error, ValidationError):
        raise PublicHTTPError(422, "invalid_request") from None


PageSize = Annotated[int, Query(ge=1, le=50)]
CursorQuery = Annotated[str | None, Query(max_length=512)]


def conversation_router(settings: Settings) -> APIRouter:
    router = APIRouter(max_body_size=1024)

    @router.post("/conversations", response_model=Conversation, status_code=201)
    async def create(request: Request, body: EmptyRequest) -> Conversation:
        require_browser_mutation(request, settings)
        authorization = request.headers.get("authorization")
        bearer_digest(authorization)
        async with ownership_connection(settings) as connection:
            owner = await require_owner(connection, authorization)
            row = (
                (
                    await connection.execute(
                        text("""INSERT INTO chat.conversations(owner_id) VALUES(:owner)
                         RETURNING conversation_id,created_at"""),
                        {"owner": owner},
                    )
                )
                .mappings()
                .one()
            )
            return Conversation.model_validate(dict(row))

    @router.get("/conversations", response_model=ConversationPage)
    async def listing(
        request: Request, limit: PageSize = 20, cursor: CursorQuery = None
    ) -> ConversationPage:
        authorization = request.headers.get("authorization")
        bearer_digest(authorization)
        position = decode_cursor(cursor, ListCursor) if cursor is not None else None
        async with ownership_connection(settings) as connection:
            owner = await require_owner(connection, authorization)
            if position and position.owner_id != owner:
                raise PublicHTTPError(422, "invalid_request")
            if (
                position
                and await connection.scalar(
                    text("""SELECT conversation_id FROM chat.conversations
                    WHERE owner_id=:owner AND conversation_id=:id AND created_at=:time"""),
                    {"owner": owner, "id": position.before_id, "time": position.before_time},
                )
                is None
            ):
                raise PublicHTTPError(422, "invalid_request")
            clause = (
                " AND (created_at,conversation_id)<(:before_time,:before_id)" if position else ""
            )
            params: dict[str, object] = {"owner": owner, "count": limit + 1}
            if position:
                params.update(before_time=position.before_time, before_id=position.before_id)
            rows = (
                (
                    await connection.execute(
                        text(
                            """SELECT conversation_id,created_at FROM chat.conversations
                         WHERE owner_id=:owner"""
                            + clause
                            + """
                         ORDER BY created_at DESC,conversation_id DESC LIMIT :count"""
                        ),
                        params,
                    )
                )
                .mappings()
                .all()
            )
            items = [Conversation.model_validate(dict(row)) for row in rows[:limit]]
            next_cursor = None
            if len(rows) > limit:
                next_cursor = encode_cursor(
                    ListCursor(
                        owner_id=owner,
                        before_time=items[-1].created_at,
                        before_id=items[-1].conversation_id,
                    )
                )
            return ConversationPage(items=items, next_cursor=next_cursor)

    @router.get(
        "/conversations/{conversation_id}/submissions/{client_key}",
        response_model=SubmissionStatus,
    )
    async def submission(
        request: Request, conversation_id: UUID, client_key: UUID
    ) -> SubmissionStatus:
        authorization = request.headers.get("authorization")
        bearer_digest(authorization)
        async with ownership_connection(settings) as connection:
            owner = await require_owner(connection, authorization)
            await require_owned_conversation(connection, owner, conversation_id)
            row = (
                (
                    await connection.execute(
                        text("""SELECT r.request_id,r.state,
                r.started_at,r.finished_at,r.user_message_id,r.terminal_event,m.payload AS question
                FROM chat.runs r JOIN chat.messages m ON m.message_id=r.user_message_id
                AND m.conversation_id=r.conversation_id
                WHERE r.conversation_id=:conversation AND r.client_key=:key"""),
                        {"conversation": conversation_id, "key": client_key},
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise PublicHTTPError(404, "not_found")
            return SubmissionStatus.model_validate(dict(row))

    @router.get("/conversations/{conversation_id}", response_model=ConversationDetail)
    async def detail(
        request: Request, conversation_id: UUID, limit: PageSize = 20, cursor: CursorQuery = None
    ) -> ConversationDetail:
        authorization = request.headers.get("authorization")
        bearer_digest(authorization)
        position = decode_cursor(cursor, MessageCursor) if cursor is not None else None
        async with ownership_connection(settings) as connection:
            owner = await require_owner(connection, authorization)
            await require_owned_conversation(connection, owner, conversation_id)
            if position and (
                position.owner_id != owner
                or position.conversation_id != conversation_id
                or position.after > position.through
            ):
                raise PublicHTTPError(422, "invalid_request")
            if position:
                anchors = await connection.scalar(
                    text("""SELECT count(*) FROM chat.messages WHERE conversation_id=:id
                        AND ordinal IN (:after,:through)"""),
                    {"id": conversation_id, "after": position.after, "through": position.through},
                )
                if anchors != (1 if position.after == position.through else 2):
                    raise PublicHTTPError(422, "invalid_request")
            created_at = await connection.scalar(
                text("SELECT created_at FROM chat.conversations WHERE conversation_id=:id"),
                {"id": conversation_id},
            )
            # Freeze the upper ordinal on the first page so appends cannot move this read's end.
            through = (
                position.through
                if position
                else await connection.scalar(
                    text(
                        """SELECT coalesce(max(ordinal),0) FROM chat.messages
                        WHERE conversation_id=:id"""
                    ),
                    {"id": conversation_id},
                )
            )
            rows = (
                (
                    await connection.execute(
                        text("""SELECT m.message_id,m.ordinal,m.role,m.payload,m.created_at,
                        r.request_id,r.state,r.started_at,r.finished_at
                        FROM chat.messages m LEFT JOIN chat.runs r
                          ON r.conversation_id=m.conversation_id AND r.user_message_id=m.message_id
                        WHERE m.conversation_id=:id AND m.ordinal>:after AND m.ordinal<=:through
                        ORDER BY m.ordinal LIMIT :count"""),
                        {
                            "id": conversation_id,
                            "after": position.after if position else 0,
                            "through": through,
                            "count": limit + 1,
                        },
                    )
                )
                .mappings()
                .all()
            )
            messages = [
                StoredMessage(
                    message_id=row["message_id"],
                    ordinal=row["ordinal"],
                    role=row["role"],
                    payload=row["payload"],
                    created_at=row["created_at"],
                    execution=RunSummary(
                        request_id=row["request_id"],
                        state=row["state"],
                        started_at=row["started_at"],
                        finished_at=row["finished_at"],
                    )
                    if row["request_id"]
                    else None,
                )
                for row in rows[:limit]
            ]
            next_cursor = (
                encode_cursor(
                    MessageCursor(
                        owner_id=owner,
                        conversation_id=conversation_id,
                        after=messages[-1].ordinal,
                        through=through,
                    )
                )
                if len(rows) > limit
                else None
            )
            return ConversationDetail(
                conversation_id=conversation_id,
                created_at=created_at,
                messages=messages,
                next_cursor=next_cursor,
            )

    return router
