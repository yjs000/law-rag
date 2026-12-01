"""Select latest memory before status filtering; ambiguous facts need user resolution."""

from collections import defaultdict
from typing import Literal
from uuid import UUID

from pydantic import Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from .contracts import Contract
from .memory_contracts import MemoryVersion
from .memory_records import memory_from_row

LATEST_MEMORY = """WITH latest AS (
    SELECT DISTINCT ON (memory_id) * FROM chat.memory_versions
    WHERE conversation_id=:conversation ORDER BY memory_id,version DESC
) """


class CurrentFactSelection(Contract):
    status: Literal["ready", "limit_exceeded"]
    facts: list[MemoryVersion] = Field(max_length=100)
    ambiguous_fact_keys: list[str] = Field(max_length=100)


class ActiveMemoryPage(Contract):
    items: list[MemoryVersion]
    next_after_memory_id: UUID | None


async def current_confirmed_facts(
    connection: AsyncConnection, conversation: UUID
) -> CurrentFactSelection:
    """Caller authenticates and locks the owned conversation before this internal read."""
    rows = (
        (
            await connection.execute(
                text(
                    LATEST_MEMORY
                    + """
        SELECT * FROM latest WHERE status='confirmed' ORDER BY memory_id LIMIT 101
    """
                ),
                {"conversation": conversation},
            )
        )
        .mappings()
        .all()
    )
    if len(rows) > 100:
        return CurrentFactSelection(status="limit_exceeded", facts=[], ambiguous_fact_keys=[])
    grouped: dict[str, list[MemoryVersion]] = defaultdict(list)
    for row in rows:
        item = memory_from_row(row)
        grouped[item.fact_key].append(item)
    selected = []
    ambiguous = []
    for key, items in sorted(grouped.items()):
        if len({item.value for item in items}) > 1:
            ambiguous.append(key)
        else:
            selected.append(max(items, key=lambda item: (item.created_at, item.memory_id)))
    return CurrentFactSelection(status="ready", facts=selected, ambiguous_fact_keys=ambiguous)


async def active_memory_page(
    connection: AsyncConnection, conversation: UUID, *, limit: int, after: UUID | None
) -> ActiveMemoryPage:
    # API callers validate limit/anchor and hold the conversation ownership lock.
    clause = " AND memory_id>:after" if after else ""
    params: dict[str, object] = {"conversation": conversation, "count": limit + 1}
    if after:
        params["after"] = after
    rows = (
        (
            await connection.execute(
                text(
                    LATEST_MEMORY
                    + """
        SELECT * FROM latest WHERE status<>'retracted'"""
                    + clause
                    + """
        ORDER BY memory_id LIMIT :count
    """
                ),
                params,
            )
        )
        .mappings()
        .all()
    )
    items = [memory_from_row(row) for row in rows[:limit]]
    return ActiveMemoryPage(
        items=items, next_after_memory_id=items[-1].memory_id if len(rows) > limit else None
    )
