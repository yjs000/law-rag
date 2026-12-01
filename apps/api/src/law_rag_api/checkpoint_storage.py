"""Pinned Postgres saver with transaction-local schema, no runtime DDL or pickle."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from anyio import CancelScope
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg import AsyncConnection, AsyncCursor
from psycopg.pq import TransactionStatus
from psycopg.rows import DictRow, dict_row
from pydantic import SecretStr

CHECKPOINT_SCHEMA = "chat_checkpoint"


def checkpoint_serializer() -> JsonPlusSerializer:
    # Built-in graph containers (including Interrupt) remain available. App/model classes
    # and arbitrary imported callables are not added to the decoder allowlist.
    return JsonPlusSerializer(
        pickle_fallback=False, allowed_json_modules=[], allowed_msgpack_modules=[]
    )


class TransactionCheckpointSaver(AsyncPostgresSaver):
    def __init__(self, connection: AsyncConnection[DictRow]) -> None:
        if (
            connection.closed
            or not connection.autocommit
            or connection.prepare_threshold is not None
            or connection.info.transaction_status != TransactionStatus.IDLE
        ):
            raise ValueError("invalid_checkpoint_connection")
        super().__init__(connection, serde=checkpoint_serializer())

    async def setup(self) -> None:
        raise RuntimeError("checkpoint_schema_requires_migration")

    @asynccontextmanager
    async def _cursor(self, *, pipeline: bool = False) -> AsyncIterator[AsyncCursor[DictRow]]:
        # The pinned upstream writer asks for pipeline=True. Always use one short
        # transaction instead; session SET/search_path cannot survive transaction pooling.
        async with super()._cursor(pipeline=False) as cursor:
            async with cursor.connection.transaction():
                await cursor.execute("SET LOCAL search_path = pg_catalog, chat_checkpoint")
                await cursor.execute("SET LOCAL statement_timeout = '5s'")
                await cursor.execute("SET LOCAL lock_timeout = '2s'")
                await cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '5s'")
                yield cursor


@asynccontextmanager
async def open_checkpoint_saver(
    database_url: SecretStr,
) -> AsyncIterator[TransactionCheckpointSaver]:
    connection = await AsyncConnection.connect(
        database_url.get_secret_value(),
        autocommit=True,
        prepare_threshold=None,
        row_factory=dict_row,
        connect_timeout=5,
    )
    try:
        yield TransactionCheckpointSaver(connection)
    finally:
        # HTTP cancellation may stay active through cleanup. Closing the owned connection
        # also rolls back an interrupted cursor if cancellation prevented its normal exit.
        with CancelScope(shield=True):
            async with asyncio.timeout(5):
                await connection.close()
