"""Prepare and revalidate context in short authenticated reads, outside inference."""

import asyncio
import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from .anonymous_ownership import ownership_connection, require_owned_conversation, require_owner
from .context_budget import budget_context
from .context_loading import load_context, load_older_questions
from .contracts import QuestionRequest
from .question_context import ContextClarification, QuestionContext, compile_question_context
from .settings import Settings


@dataclass(frozen=True)
class RecordedContext:
    conversation_id: UUID
    message_id: UUID
    selection_sha256: str
    plan: QuestionContext = field(repr=False)


async def prepare_recorded_context(
    settings: Settings,
    authorization: SecretStr,
    conversation: UUID,
    request_id: UUID,
    question: QuestionRequest,
    *,
    now: datetime,
) -> RecordedContext:
    async with asyncio.timeout(5), ownership_connection(settings) as connection:
        owner = await require_owner(connection, authorization.get_secret_value())
        await require_owned_conversation(connection, owner, conversation)
        message = await connection.scalar(
            text("""SELECT user_message_id FROM chat.runs
            WHERE conversation_id=:conversation AND request_id=:request AND state='running'"""),
            {"conversation": conversation, "request": request_id},
        )
        if message is None:
            raise ValueError("context_run_not_running")
        selection = await load_context(connection, conversation, message)
        budget = budget_context(question, selection)
        if budget.status == "additional_history_required":
            assert budget.next_before_ordinal is not None
            older = await load_older_questions(
                connection,
                conversation,
                before=budget.next_before_ordinal,
                through=selection.through_ordinal,
                boundary=selection.topic_start_ordinal,
            )
            budget = budget_context(question, selection, older=older)
        if selection.status == "requires_confirmation":
            raise ContextClarification(
                "대화의 설치 조건이 서로 다릅니다. 이번 질문의 조건을 다시 확인해 주세요."
            )
        plan = compile_question_context(question, budget, now=now)
        digest = hashlib.sha256(selection.model_dump_json().encode()).hexdigest()
        return RecordedContext(conversation, message, digest, plan)


async def context_snapshot_current(connection: AsyncConnection, prepared: RecordedContext) -> bool:
    """Recheck under the conversation lock, including in the final write transaction."""
    try:
        selection = await load_context(connection, prepared.conversation_id, prepared.message_id)
    except ValueError as error:
        if str(error) == "context_confirmation_scope":
            return False
        raise
    digest = hashlib.sha256(selection.model_dump_json().encode()).hexdigest()
    return digest == prepared.selection_sha256


async def recorded_context_current(
    prepared: RecordedContext, settings: Settings, authorization: SecretStr
) -> bool:
    async with asyncio.timeout(5), ownership_connection(settings) as connection:
        owner = await require_owner(connection, authorization.get_secret_value())
        await require_owned_conversation(connection, owner, prepared.conversation_id)
        return await context_snapshot_current(connection, prepared)
