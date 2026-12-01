"""Read-only validation of an owned pending decision; never claim or execute a run."""

import asyncio
from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from anyio import CancelScope
from langgraph.types import Interrupt
from pydantic import Field, SecretStr, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .anonymous_ownership import ownership_connection, require_owned_conversation, require_owner
from .confirmation_contracts import (
    ConfirmationRequest,
    ConfirmationResolution,
    ConfirmationResponse,
    ConfirmationSnapshot,
    SourceBinding,
    confirmation_view,
    resolve_confirmation,
)
from .contracts import Contract
from .database import create_async_database_engine
from .errors import PublicHTTPError
from .owned_checkpoints import AgentCheckpointState, OwnedCheckpointSaver
from .retrieval import RetrievalError, resolve_published_sources
from .search_policy import SearchConditions
from .settings import Settings


class ResumeCandidate(Contract):
    conversation_id: UUID
    execution_id: UUID
    checkpoint_id: str
    state_version: int
    request_hash: str
    interrupt_id: str
    resolution: ConfirmationResolution = Field(repr=False)

    @property
    def may_continue_research(self) -> bool:
        return self.resolution.state == "confirmed" and self.resolution.next_action is not None


async def _snapshot(
    settings: Settings, authorization: SecretStr, request: ConfirmationRequest, *, now: datetime
) -> tuple[UUID, ConfirmationSnapshot]:
    async with ownership_connection(settings) as connection:
        owner = await require_owner(connection, authorization.get_secret_value())
        await require_owned_conversation(connection, owner, request.conversation_id)
        facts: dict[UUID, int] = {}
        if request.snapshot.fact_versions:
            rows = (
                await connection.execute(
                    text("""SELECT DISTINCT ON (memory_id) memory_id,version,status
                    FROM chat.memory_versions WHERE conversation_id=:conversation
                    AND memory_id=ANY(CAST(:ids AS uuid[])) ORDER BY memory_id,version DESC"""),
                    {
                        "conversation": request.conversation_id,
                        "ids": list(request.snapshot.fact_versions),
                    },
                )
            ).all()
            facts = {row.memory_id: row.version for row in rows if row.status != "retracted"}
        if facts != request.snapshot.fact_versions:
            raise PublicHTTPError(409, "state_conflict")
        active = await connection.scalar(
            text(
                "SELECT state FROM chat.runs "
                "WHERE request_id=:run AND conversation_id=:conversation"
            ),
            {"run": request.execution_id, "conversation": request.conversation_id},
        )
        if active != "running":
            raise PublicHTTPError(409, "state_conflict")
        sources = request.snapshot.source_versions
        law_ids: tuple[str, ...] = ()
        reference_keys: tuple[str, ...] = ()
        if sources:
            ids = list({value.version_id for value in sources.values()})
            law_ids = tuple(
                (
                    await connection.execute(
                        text(
                            "SELECT DISTINCT source_id FROM legal.law_versions "
                            "WHERE version_id=ANY(CAST(:ids AS uuid[]))"
                        ),
                        {"ids": ids},
                    )
                ).scalars()
            )
            reference_keys = tuple(
                (
                    await connection.execute(
                        text(
                            "SELECT DISTINCT source_key FROM retrieval.published_references "
                            "WHERE version_id=ANY(CAST(:ids AS uuid[]))"
                        ),
                        {"ids": ids},
                    )
                ).scalars()
            )
    # Release the ownership read before the separate model-free publication boundary.
    if sources:
        assert settings.database_url is not None
        engine = create_async_database_engine(settings.database_url)
        try:
            day = now.astimezone(ZoneInfo("Asia/Seoul")).date()
            conditions = SearchConditions(
                query="재개 근거 상태 확인",
                as_of=request.snapshot.as_of,
                reference_day=day,
                mode="current" if day == request.snapshot.as_of else "historical",
                date_basis="explicit_as_of",
                purpose=None,
                region=None,
                source_ids=law_ids,
                reference_source_keys=reference_keys,
            )
            selected = await resolve_published_sources(engine, conditions)
        finally:
            with CancelScope(shield=True):
                await engine.dispose()
        if selected.status != "ready":
            raise PublicHTTPError(409, "state_conflict")
        current = {
            (item.source.version_id, item.source.snapshot_id): item.source.raw_sha256
            for item in selected.sources
        }
        verified: dict[str, SourceBinding] = {}
        for key, binding in sources.items():
            if current.get((binding.version_id, binding.snapshot_id)) != binding.raw_sha256:
                raise PublicHTTPError(409, "state_conflict")
            verified[key] = binding
    else:
        verified = {}
    return owner, ConfirmationSnapshot(
        as_of=request.snapshot.as_of, fact_versions=facts, source_versions=verified
    )


async def prepare_resume(
    settings: Settings,
    authorization: SecretStr,
    conversation: UUID,
    execution: UUID,
    response: ConfirmationResponse,
    *,
    now: datetime | None = None,
) -> ResumeCandidate:
    """147/148 must revalidate when acquiring execution rights; this result is not a token."""
    try:
        async with asyncio.timeout(15):
            return await _prepare(
                settings,
                authorization,
                conversation,
                execution,
                response,
                now=now or datetime.now(UTC),
            )
    except (ValidationError, ValueError, RetrievalError):
        raise PublicHTTPError(409, "state_conflict") from None
    except SQLAlchemyError:
        raise PublicHTTPError(503, "upstream_unavailable") from None


async def _prepare(
    settings: Settings,
    authorization: SecretStr,
    conversation: UUID,
    execution: UUID,
    response: ConfirmationResponse,
    *,
    now: datetime,
) -> ResumeCandidate:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("invalid_resume_clock")
    saver = OwnedCheckpointSaver(settings, authorization, conversation, execution)
    saved = await saver.aget_tuple(saver.config)
    if saved is None:
        raise PublicHTTPError(404, "not_found")
    state = AgentCheckpointState.model_validate(saved.checkpoint["channel_values"].get("state"))
    if state.status != "waiting":
        raise PublicHTTPError(409, "state_conflict")
    request = ConfirmationRequest.model_validate(state.data.get("confirmation"))
    if (request.conversation_id, request.execution_id, request.state_version) != (
        conversation,
        execution,
        state.state_version,
    ):
        raise ValueError("confirmation_scope_mismatch")
    pending = [
        item
        for _, key, value in saved.pending_writes or []
        if key == "__interrupt__"
        for item in value
        if isinstance(item, Interrupt)
    ]
    if len(pending) != 1 or pending[0].value != confirmation_view(request):
        raise ValueError("confirmation_interrupt_mismatch")
    owner, snapshot = await _snapshot(settings, authorization, request, now=now)
    resolution = resolve_confirmation(
        request,
        response,
        actor_owner=owner,
        current_state_version=state.state_version,
        current_snapshot=snapshot,
        now=now,
    )
    latest = await saver.aget_tuple(saver.config)
    if latest is None or latest.checkpoint["id"] != saved.checkpoint["id"]:
        raise PublicHTTPError(409, "state_conflict")
    return ResumeCandidate(
        conversation_id=conversation,
        execution_id=execution,
        checkpoint_id=saved.checkpoint["id"],
        state_version=state.state_version,
        request_hash=request.binding_hash(),
        interrupt_id=pending[0].id,
        resolution=resolution,
    )
