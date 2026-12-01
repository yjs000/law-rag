"""Immutable submission identity; only authenticated callers may inspect a stored run."""

import hashlib
import json
import re
from datetime import datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from pydantic import TypeAdapter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from .contracts import QuestionRequest
from .errors import PublicHTTPError
from .execution import Terminal

_terminal = TypeAdapter(Terminal)


def submission_key(conversation_id: UUID | None, value: str | None) -> UUID | None:
    if conversation_id is None:
        if value is not None:
            raise PublicHTTPError(422, "invalid_request")
        return None
    if value is None or not re.fullmatch(
        r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value
    ):
        raise PublicHTTPError(422, "invalid_request")
    return UUID(value)


def question_fingerprint(question: QuestionRequest, clock: datetime) -> str:
    if clock.tzinfo is None or clock.utcoffset() is None:
        raise ValueError("reference_clock_requires_timezone")
    # Search policy also uses today's Seoul date, including reference publication checks.
    value = {
        "version": "question-v1",
        "question": question.model_dump(mode="json"),
        "reference_day": clock.astimezone(ZoneInfo("Asia/Seoul")).date().isoformat(),
    }
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


async def existing_submission(
    connection: AsyncConnection, conversation: UUID, key: UUID, fingerprint: str
) -> tuple[UUID, Terminal | None] | None:
    # Caller already holds the authenticated conversation FOR UPDATE, before any insertion.
    row = (
        (
            await connection.execute(
                text("""SELECT request_id,state,input_fingerprint,terminal_event
                FROM chat.runs WHERE conversation_id=:conversation AND client_key=:key"""),
                {"conversation": conversation, "key": key},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        return None
    if row["input_fingerprint"] != fingerprint:
        raise PublicHTTPError(409, "state_conflict")
    request = UUID(str(row["request_id"]))
    if row["state"] == "running":
        return request, None
    terminal = _terminal.validate_python(row["terminal_event"])
    if terminal.request_id != request or terminal.event != row["state"]:
        raise ValueError("stored_terminal_mismatch")
    return request, terminal
