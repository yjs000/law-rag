"""Owned JSON graph state with a new short-lived DB connection for every saver I/O."""

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, Literal, Self
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.postgres.base import BasePostgresSaver
from langgraph.types import Interrupt
from psycopg import AsyncCursor
from psycopg.rows import DictRow
from pydantic import (
    ConfigDict,
    Field,
    JsonValue,
    SecretStr,
    TypeAdapter,
    ValidationError,
    model_validator,
)
from sqlalchemy import text

from .anonymous_ownership import (
    bearer_digest,
    ownership_connection,
    require_owned_conversation,
    require_owner,
)
from .checkpoint_storage import (
    TransactionCheckpointSaver,
    checkpoint_serializer,
    open_checkpoint_saver,
)
from .contracts import Contract
from .errors import PublicHTTPError
from .settings import Settings

_JSON = TypeAdapter(JsonValue)
MAX_STATE_BYTES = 32 * 1024


class AgentCheckpointState(Contract):
    model_config = ConfigDict(allow_inf_nan=False)
    schema_version: Literal["agent-checkpoint-v1"] = "agent-checkpoint-v1"
    conversation_id: UUID
    execution_id: UUID
    state_version: int = Field(ge=1, le=2**31 - 1, strict=True)
    status: Literal["running", "waiting", "completed", "failed", "cancelled"]
    data: dict[str, JsonValue] = Field(default_factory=dict, repr=False)

    @model_validator(mode="after")
    def bounded_state(self) -> Self:
        if len(self.model_dump_json().encode()) > MAX_STATE_BYTES:
            raise ValueError("checkpoint_state_limit")
        return self


def thread_id(execution: UUID) -> str:
    return f"run:{execution}"


async def bind_checkpoint_run(
    settings: Settings, authorization: SecretStr, conversation: UUID, execution: UUID
) -> None:
    async with ownership_connection(settings) as connection:
        owner = await require_owner(connection, authorization.get_secret_value())
        await require_owned_conversation(connection, owner, conversation)
        found = await connection.scalar(
            text("""SELECT request_id FROM chat.runs
            WHERE request_id=:execution AND conversation_id=:conversation AND state='running'
            FOR KEY SHARE"""),
            {"execution": execution, "conversation": conversation},
        )
        if found is None:
            raise PublicHTTPError(404, "not_found")
        await connection.execute(
            text("""INSERT INTO chat_checkpoint.threads(thread_id,request_id,conversation_id)
            VALUES(:thread,:execution,:conversation) ON CONFLICT(request_id) DO NOTHING"""),
            {"thread": thread_id(execution), "execution": execution, "conversation": conversation},
        )


class OwnedCheckpointSaver(BasePostgresSaver):
    """A server-bound saver; no external thread ID or namespace is an authorization token."""

    def __init__(
        self, settings: Settings, authorization: SecretStr, conversation: UUID, execution: UUID
    ) -> None:
        super().__init__(serde=checkpoint_serializer())
        if settings.database_url is None:
            raise PublicHTTPError(503, "upstream_unavailable")
        self._database_url = settings.database_url
        self._digest = bearer_digest(authorization.get_secret_value())
        self._conversation = conversation
        self._execution = execution
        self._io_lock = asyncio.Lock()

    @property
    def config(self) -> RunnableConfig:
        return {"configurable": {"thread_id": thread_id(self._execution), "checkpoint_ns": ""}}

    def _config(self, config: RunnableConfig) -> None:
        values = config.get("configurable", {})
        if values.get("thread_id") != thread_id(self._execution) or values.get("checkpoint_ns", ""):
            raise ValueError("checkpoint_scope_mismatch")

    def _state(self, value: object) -> None:
        self._json(value)
        state = AgentCheckpointState.model_validate(value)
        if state.conversation_id != self._conversation or state.execution_id != self._execution:
            raise ValueError("checkpoint_state_scope")

    def _json(self, value: object) -> None:
        try:
            parsed = _JSON.validate_python(value, strict=True)
            if len(_JSON.dump_json(parsed)) > MAX_STATE_BYTES:
                raise ValueError("checkpoint_state_limit")
        except ValidationError:
            raise ValueError("invalid_checkpoint_json") from None

    def _channel(self, key: str, value: Any) -> None:
        if key == "state":
            self._state(value)
        elif key == "__start__":
            if not isinstance(value, dict) or set(value) != {"state"}:
                raise ValueError("invalid_checkpoint_input")
            self._state(value["state"])
        elif key == "__interrupt__":
            if not isinstance(value, (list, tuple)) or not all(
                isinstance(v, Interrupt) for v in value
            ):
                raise ValueError("invalid_checkpoint_interrupt")
            for item in value:
                self._json(item.value)
        elif key.startswith("branch:to:") and value is None:
            return
        else:
            # Framework resume/error markers may contain only plain JSON, never SDK objects.
            self._json(value)

    def _tuple(self, result: CheckpointTuple) -> None:
        found = False
        for key, value in result.checkpoint["channel_values"].items():
            self._channel(key, value)
            found |= key in {"state", "__start__"}
        for _, key, value in result.pending_writes or []:
            self._channel(key, value)
            found |= key in {"state", "__start__"}
        if not found:
            raise ValueError("checkpoint_state_missing")

    async def _authorize(self, cursor: AsyncCursor[DictRow]) -> None:
        found = await (
            await cursor.execute(
                """SELECT t.thread_id FROM chat_checkpoint.threads t
                JOIN chat.runs r ON (r.request_id,r.conversation_id)
                    =(t.request_id,t.conversation_id)
                JOIN chat.conversations c ON c.conversation_id=t.conversation_id
                JOIN chat.owners o ON o.owner_id=c.owner_id
                WHERE t.request_id=%s AND t.conversation_id=%s AND o.credential_digest=%s
                FOR KEY SHARE OF t,r,c,o""",
                (self._execution, self._conversation, self._digest),
            )
        ).fetchone()
        if found is None:
            raise PublicHTTPError(404, "not_found")

    @asynccontextmanager
    async def _saver(self) -> AsyncIterator[TransactionCheckpointSaver]:
        # Only I/O is serialized. A model/tool/interrupt keeps this object, not a connection.
        async with asyncio.timeout(15), self._io_lock:
            async with open_checkpoint_saver(
                self._database_url, authorize=self._authorize
            ) as saver:
                yield saver

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        self._config(config)
        async with self._saver() as saver:
            result = await saver.aget_tuple(config)
        if result is not None:
            self._tuple(result)
        return result

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        self._config(config)
        for key, value in checkpoint["channel_values"].items():
            self._channel(key, value)
        async with self._saver() as saver:
            return await saver.aput(config, checkpoint, metadata, new_versions)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        self._config(config)
        for key, value in writes:
            self._channel(key, value)
        async with self._saver() as saver:
            await saver.aput_writes(config, writes, task_id, task_path)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        if config is None or limit is None or not 1 <= limit <= 50:
            raise ValueError("checkpoint_history_limit_required")
        self._config(config)
        if before is not None:
            self._config(before)
        async with self._saver() as saver:
            rows = [
                row async for row in saver.alist(config, filter=filter, before=before, limit=limit)
            ]
        # Close the connection before yielding history to an external consumer.
        for row in rows:
            self._tuple(row)
            yield row
