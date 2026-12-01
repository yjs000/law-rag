"""Append memory changes and user confirmations in one caller-owned transaction."""

import json
from datetime import UTC, datetime
from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import Field, model_validator
from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncConnection

from .contracts import Contract, Text
from .memory_contracts import MemorySource, MemoryVersion, OriginalRecord, verify_original


class MemoryRecordError(Exception):
    def __init__(self, code: Literal["not_found", "conflict", "invalid_source"]) -> None:
        self.code = code
        super().__init__(code)


class MemoryProposal(Contract):
    fact_key: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
    value: Text = Field(max_length=2000, repr=False)
    kind: Literal["unconfirmed_information", "model_inference"]
    source: MemorySource

    @model_validator(mode="after")
    def matching_origin(self) -> Self:
        if self.source.role != ("user" if self.kind == "unconfirmed_information" else "assistant"):
            raise ValueError("memory kind must retain the original speaker")
        return self


class MemoryChange(Contract):
    expected_version: int = Field(ge=1, le=2**31 - 1, strict=True)
    action: Literal["confirm", "correct", "retract"]
    value: Text | None = Field(default=None, max_length=2000, repr=False)

    @model_validator(mode="after")
    def explicit_edit(self) -> Self:
        if (self.action == "correct") != (self.value is not None):
            raise ValueError("only a correction supplies a replacement value")
        return self


def memory_from_row(row: RowMapping) -> MemoryVersion:
    return MemoryVersion(
        memory_id=row["memory_id"],
        conversation_id=row["conversation_id"],
        fact_key=row["fact_key"],
        version=row["version"],
        supersedes_version=row["supersedes_version"],
        kind=row["kind"],
        status=row["status"],
        value=row["value"],
        created_at=row["created_at"],
        confirmed_by_message_id=row["confirmed_by_message_id"],
        source=MemorySource(
            message_id=row["source_message_id"],
            role=row["source_role"],
            path=row["source_path"],
            start=row["span_start"],
            end=row["span_end"],
            quote=row["quote"],
        ),
    )


async def latest_memory(
    connection: AsyncConnection, conversation: UUID, memory: UUID
) -> MemoryVersion:
    row = (
        (
            await connection.execute(
                text("""SELECT * FROM chat.memory_versions
        WHERE conversation_id=:conversation AND memory_id=:memory
        ORDER BY version DESC LIMIT 1"""),
                {"conversation": conversation, "memory": memory},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise MemoryRecordError("not_found")
    return memory_from_row(row)


async def insert_version(connection: AsyncConnection, memory: MemoryVersion) -> MemoryVersion:
    params = memory.model_dump(exclude={"source", "created_at"}) | {
        "source_message_id": memory.source.message_id,
        "source_role": memory.source.role,
        "source_path": json.dumps(memory.source.path),
        "span_start": memory.source.start,
        "span_end": memory.source.end,
        "quote": memory.source.quote,
    }
    row = (
        (
            await connection.execute(
                text("""INSERT INTO chat.memory_versions(
        memory_id,version,conversation_id,fact_key,supersedes_version,kind,status,value,
        source_message_id,source_role,source_path,span_start,span_end,quote,confirmed_by_message_id)
        VALUES(:memory_id,:version,:conversation_id,:fact_key,:supersedes_version,:kind,:status,:value,
        :source_message_id,:source_role,:source_path,:span_start,:span_end,:quote,:confirmed_by_message_id)
        RETURNING *"""),
                params,
            )
        )
        .mappings()
        .one()
    )
    return memory_from_row(row)


async def propose_memory(
    connection: AsyncConnection, conversation: UUID, proposal: MemoryProposal
) -> MemoryVersion:
    row = (
        (
            await connection.execute(
                text("""SELECT message_id,conversation_id,role,payload
        FROM chat.messages WHERE conversation_id=:conversation AND message_id=:message"""),
                {"conversation": conversation, "message": proposal.source.message_id},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise MemoryRecordError("invalid_source")
    value = MemoryVersion(
        memory_id=uuid4(),
        conversation_id=conversation,
        version=1,
        supersedes_version=None,
        fact_key=proposal.fact_key,
        value=proposal.value,
        kind=proposal.kind,
        status="unconfirmed",
        source=proposal.source,
        confirmed_by_message_id=None,
        created_at=datetime.now(UTC),
    )
    try:
        verify_original(value, OriginalRecord.model_validate(dict(row)))
    except ValueError:
        raise MemoryRecordError("invalid_source") from None
    return await insert_version(connection, value)


async def change_memory(
    connection: AsyncConnection, conversation: UUID, memory: UUID, change: MemoryChange
) -> MemoryVersion:
    # Callers lock the conversation exclusively before reading the version or allocating an ordinal.
    current = await latest_memory(connection, conversation, memory)
    if (
        current.version != change.expected_version
        or current.status == "retracted"
        or (change.action == "confirm" and current.status == "confirmed")
    ):
        raise MemoryRecordError("conflict")
    replacement = change.value if change.value is not None else current.value
    payload = {
        "memory_confirmation": {
            "memory_id": str(memory),
            "expected_version": change.expected_version,
            "action": change.action,
            "value": replacement,
        }
    }
    ordinal = await connection.scalar(
        text("""SELECT coalesce(max(ordinal),0)+1 FROM chat.messages
        WHERE conversation_id=:id"""),
        {"id": conversation},
    )
    proof = await connection.scalar(
        text("""INSERT INTO chat.messages(conversation_id,ordinal,role,payload)
        VALUES(:id,:ordinal,'user',:payload) RETURNING message_id"""),
        {
            "id": conversation,
            "ordinal": ordinal,
            "payload": json.dumps(payload, ensure_ascii=False),
        },
    )
    source = current.source
    if change.action == "correct":
        source = MemorySource(
            message_id=proof,
            role="user",
            path=("memory_confirmation", "value"),
            start=0,
            end=len(replacement),
            quote=replacement,
        )
    revised = MemoryVersion(
        memory_id=memory,
        conversation_id=conversation,
        fact_key=current.fact_key,
        version=current.version + 1,
        supersedes_version=current.version,
        kind=current.kind if change.action == "retract" else "confirmed_fact",
        status="retracted" if change.action == "retract" else "confirmed",
        value=replacement,
        source=source,
        confirmed_by_message_id=proof,
        created_at=datetime.now(UTC),
    )
    return await insert_version(connection, revised)
