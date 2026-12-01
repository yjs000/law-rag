"""Load bounded question context under the caller's authenticated conversation lock."""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncConnection

from .context_selection import (
    TOPIC_CHANGE_PATTERN,
    ContextRecord,
    ContextSelection,
    FactEvidence,
    select_context,
)
from .current_memory import current_confirmed_facts
from .memory_contracts import OriginalRecord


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


async def load_context(
    connection: AsyncConnection, conversation: UUID, current_message_id: UUID
) -> ContextSelection:
    """Keep the ownership lock only through this read, never through inference or user waits."""
    current_row = (
        (
            await connection.execute(
                text("""SELECT message_id,ordinal,role,payload
        FROM chat.messages WHERE conversation_id=:conversation AND message_id=:message"""),
                {"conversation": conversation, "message": current_message_id},
            )
        )
        .mappings()
        .first()
    )
    if current_row is None:
        raise ValueError("context_current_not_found")
    current = _record(current_row, conversation)
    parameters = {"conversation": conversation, "through": current.ordinal}
    # Find resets on the server; don't transfer the full original conversation into a prompt.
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
    recent_rows = (
        (
            await connection.execute(
                text("""SELECT message_id,ordinal,role,payload
        FROM chat.messages WHERE conversation_id=:conversation AND ordinal<:through
        AND role='user' AND payload ? 'question' ORDER BY ordinal DESC LIMIT 5"""),
                parameters,
            )
        )
        .mappings()
        .all()
    )
    confirmed = await current_confirmed_facts(connection, conversation)
    ids = {
        identifier
        for fact in confirmed.facts
        for identifier in (fact.source.message_id, fact.confirmed_by_message_id)
        if identifier is not None
    }
    originals = {}
    if ids:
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
        source = originals.get(fact.source.message_id)
        proof = originals.get(fact.confirmed_by_message_id)
        if source is None or proof is None:
            raise ValueError("context_provenance_missing")
        evidence.append(FactEvidence(fact, source, proof))
    return select_context(
        conversation,
        current,
        [_record(row, conversation) for row in recent_rows],
        confirmed,
        evidence,
        boundary=int(boundary or 1),
        history_has_more=len(recent_rows) > 4,
    )
