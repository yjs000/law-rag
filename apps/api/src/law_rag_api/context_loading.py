"""Load bounded question context under the caller's authenticated conversation lock."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncConnection

from .context_budget import HistoryPage
from .context_selection import (
    TOPIC_CHANGE_PATTERN,
    ContextRecord,
    ContextSelection,
    FactEvidence,
    SelectedUtterance,
    select_context,
)
from .contracts import QuestionRequest
from .current_memory import current_confirmed_facts
from .memory_contracts import OriginalRecord

MAX_SOURCE_BYTES = 512 * 1024


def _record(row: RowMapping, conversation: UUID) -> ContextRecord:
    return ContextRecord(
        original=OriginalRecord(
            message_id=row["message_id"],
            conversation_id=conversation,
            role=row["role"],
            payload=row["payload"],
        ),
        ordinal=row["ordinal"],
    )


def _source_limit(conversation: UUID, message: UUID, ordinal: int) -> ContextSelection:
    return ContextSelection(
        conversation_id=conversation,
        current_message_id=message,
        through_ordinal=ordinal,
        topic_start_ordinal=1,
        facts=[],
        utterances=[],
        needs_confirmation=[],
        excluded_fact_keys=[],
        history_has_more=True,
        status="source_limit",
    )


async def _source_bytes(connection: AsyncConnection, conversation: UUID, ids: set[UUID]) -> int:
    if not ids:
        return 0
    value = await connection.scalar(
        text("""SELECT coalesce(sum(octet_length(payload::text)),0)
        FROM chat.messages WHERE conversation_id=:conversation
        AND message_id=ANY(CAST(:ids AS uuid[]))"""),
        {"conversation": conversation, "ids": list(ids)},
    )
    return int(value or 0)


async def load_context(
    connection: AsyncConnection, conversation: UUID, current_message_id: UUID
) -> ContextSelection:
    """Keep the ownership lock only through this read, never through inference or user waits."""
    current_meta = (
        (
            await connection.execute(
                text("""SELECT message_id,ordinal
        FROM chat.messages WHERE conversation_id=:conversation AND message_id=:message"""),
                {"conversation": conversation, "message": current_message_id},
            )
        )
        .mappings()
        .first()
    )
    if current_meta is None:
        raise ValueError("context_current_not_found")
    through = current_meta["ordinal"]
    parameters = {"conversation": conversation, "through": through}
    boundary = await connection.scalar(
        text("""WITH explicit_purpose AS (
        SELECT ordinal,payload->>'purpose' AS purpose FROM chat.messages
        WHERE conversation_id=:conversation AND ordinal<=:through AND role='user'
        AND payload->>'purpose' IN ('self_consumption','generation_business')
    ), purpose_changes AS (
        SELECT ordinal,purpose,lag(purpose) OVER (ORDER BY ordinal) AS previous
        FROM explicit_purpose
    ), resets AS (
        SELECT ordinal FROM purpose_changes WHERE previous IS NOT NULL AND previous<>purpose
        UNION ALL
        SELECT ordinal FROM chat.messages WHERE conversation_id=:conversation
        AND ordinal<=:through AND role='user' AND payload->>'question' ~ :pattern
    ) SELECT coalesce(max(ordinal),1) FROM resets"""),
        parameters | {"pattern": TOPIC_CHANGE_PATTERN},
    )
    recent_ids = (
        (
            await connection.execute(
                text("""SELECT message_id FROM chat.messages
        WHERE conversation_id=:conversation AND ordinal<:through AND role='user'
        AND payload ? 'question' ORDER BY ordinal DESC LIMIT 5"""),
                parameters,
            )
        )
        .scalars()
        .all()
    )
    confirmed = await current_confirmed_facts(connection, conversation)
    ids = (
        {
            identifier
            for fact in confirmed.facts
            for identifier in (fact.source.message_id, fact.confirmed_by_message_id)
            if identifier is not None
        }
        | set(recent_ids)
        | {current_message_id}
    )
    if await _source_bytes(connection, conversation, ids) > MAX_SOURCE_BYTES:
        return _source_limit(conversation, current_message_id, through)
    rows = (
        (
            await connection.execute(
                text("""SELECT message_id,ordinal,role,payload
        FROM chat.messages WHERE conversation_id=:conversation
        AND message_id=ANY(CAST(:ids AS uuid[]))"""),
                {"conversation": conversation, "ids": list(ids)},
            )
        )
        .mappings()
        .all()
    )
    originals = {row["message_id"]: _record(row, conversation) for row in rows}
    evidence = []
    for fact in confirmed.facts:
        source, proof = (
            originals.get(fact.source.message_id),
            originals.get(fact.confirmed_by_message_id),
        )
        if source is None or proof is None:
            raise ValueError("context_provenance_missing")
        evidence.append(FactEvidence(fact, source, proof))
    return select_context(
        conversation,
        originals[current_message_id],
        [originals[identifier] for identifier in recent_ids],
        confirmed,
        evidence,
        boundary=int(boundary or 1),
        history_has_more=len(recent_ids) > 4,
    )


async def load_older_questions(
    connection: AsyncConnection, conversation: UUID, *, before: int, through: int, boundary: int
) -> HistoryPage:
    """One extra page, at most four whole user questions; no model calls or silent clipping."""
    if not 1 <= boundary <= before <= through or through > 2**63 - 1:
        raise ValueError("invalid_context_history_position")
    ids = (
        (
            await connection.execute(
                text("""SELECT message_id,ordinal FROM chat.messages
        WHERE conversation_id=:conversation AND ordinal>=:boundary AND ordinal<:before
        AND role='user' AND payload ? 'question' ORDER BY ordinal DESC LIMIT 5"""),
                {"conversation": conversation, "boundary": boundary, "before": before},
            )
        )
        .mappings()
        .all()
    )
    wanted = {row["message_id"] for row in ids[:4]}
    if await _source_bytes(connection, conversation, wanted) > MAX_SOURCE_BYTES:
        return HistoryPage(
            conversation_id=conversation,
            through_ordinal=through,
            items=[],
            next_before_ordinal=None,
            status="source_limit",
        )
    records: Sequence[RowMapping] = []
    if wanted:
        records = (
            (
                await connection.execute(
                    text("""SELECT message_id,ordinal,payload
            FROM chat.messages WHERE conversation_id=:conversation
            AND message_id=ANY(CAST(:ids AS uuid[])) ORDER BY ordinal"""),
                    {"conversation": conversation, "ids": list(wanted)},
                )
            )
            .mappings()
            .all()
        )
    return HistoryPage(
        conversation_id=conversation,
        through_ordinal=through,
        items=[
            SelectedUtterance(
                message_id=row["message_id"],
                ordinal=row["ordinal"],
                question=QuestionRequest.model_validate(row["payload"]),
            )
            for row in records
        ],
        next_before_ordinal=ids[3]["ordinal"] if len(ids) > 4 else None,
        status="ready",
    )
