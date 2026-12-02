"""Persist ordered original messages and immutable terminal runs in caller-owned transactions."""

import json
from datetime import datetime
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from .contracts import QuestionRequest

if TYPE_CHECKING:
    from .execution import Terminal


async def append_message(
    connection: AsyncConnection,
    conversation: UUID,
    role: Literal["user", "assistant"],
    payload: dict[str, JsonValue],
) -> UUID:
    # Every writer must hold the owned conversation FOR UPDATE before allocating an ordinal.
    row = (
        await connection.execute(
            text("""INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
        SELECT :id,coalesce(max(ordinal),0)+1,:role,:payload FROM chat.messages
        WHERE conversation_id=:id RETURNING message_id"""),
            {"id": conversation, "role": role, "payload": json.dumps(payload, ensure_ascii=False)},
        )
    ).scalar_one()
    return UUID(str(row))


async def begin_question_run(
    connection: AsyncConnection,
    conversation: UUID,
    request_id: UUID,
    question: QuestionRequest,
    *,
    key: UUID,
    fingerprint: str,
    clock: datetime,
) -> datetime:
    message = await append_message(
        connection, conversation, "user", question.model_dump(mode="json")
    )
    row = (
        await connection.execute(
            text("""INSERT INTO chat.runs(
        request_id,conversation_id,user_message_id,state,client_key,input_fingerprint,started_at)
        VALUES(:request,:conversation,:message,'running',:key,:fingerprint,:clock)
        RETURNING started_at"""),
            {
                "request": request_id,
                "conversation": conversation,
                "message": message,
                "key": key,
                "fingerprint": fingerprint,
                "clock": clock,
            },
        )
    ).scalar_one()
    if not isinstance(row, datetime):
        raise ValueError("invalid_run_clock")
    return row


async def finish_question_run(
    connection: AsyncConnection, conversation: UUID, request_id: UUID, terminal: "Terminal"
) -> None:
    if terminal.request_id != request_id:
        raise ValueError("stored_run_terminal_mismatch")
    row = (
        (
            await connection.execute(
                text("""SELECT state,terminal_event FROM chat.runs
        WHERE conversation_id=:conversation AND request_id=:request"""),
                {"conversation": conversation, "request": request_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise ValueError("stored_run_not_found")
    payload = terminal.model_dump(mode="json")
    if row["state"] != "running":
        if row["terminal_event"] == payload:
            return
        raise ValueError("stored_run_conflict")
    await append_message(connection, conversation, "assistant", payload)
    await connection.execute(
        text("""UPDATE chat.runs SET state=:state,
        finished_at=clock_timestamp(),terminal_event=:event
        WHERE request_id=:request AND conversation_id=:conversation"""),
        {
            "state": terminal.event,
            "event": json.dumps(payload, ensure_ascii=False),
            "request": request_id,
            "conversation": conversation,
        },
    )
