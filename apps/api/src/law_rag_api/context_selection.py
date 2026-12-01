"""Select scoped user context and current confirmations without inventing legal evidence."""

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from pydantic import Field

from .contracts import Contract, QuestionRequest
from .memory_contracts import MemorySource, MemoryVersion, OriginalRecord, verify_original

if TYPE_CHECKING:
    from .current_memory import CurrentFactSelection

CONTEXT_FACT_KEYS = (
    "purpose",
    "region",
    "capacity",
    "installation_site",
    "ownership",
    "stage",
    "contract",
    "event_date",
)
# Explicit resets are conservative hints, not a complete semantic topic classifier.
TOPIC_CHANGE_PATTERN = (
    r"다른[ ]*(건|사건|주제|질문)|별도[ ]*(땅|토지|건물|설비|사건)|새로운[ ]*(사건|주제)"
)
_TOPIC_CHANGE = re.compile(TOPIC_CHANGE_PATTERN)


@dataclass(frozen=True)
class ContextRecord:
    original: OriginalRecord = field(repr=False)
    ordinal: int


@dataclass(frozen=True)
class FactEvidence:
    memory: MemoryVersion = field(repr=False)
    source: ContextRecord = field(repr=False)
    confirmation: ContextRecord = field(repr=False)


class SelectedFact(Contract):
    memory_id: UUID
    version: int
    fact_key: str
    value: str = Field(repr=False)
    source: MemorySource
    confirmed_by_message_id: UUID


class SelectedUtterance(Contract):
    message_id: UUID
    ordinal: int
    question: QuestionRequest = Field(repr=False)
    authority: Literal["user_utterance_not_confirmed_fact"] = "user_utterance_not_confirmed_fact"


class ContextSelection(Contract):
    conversation_id: UUID
    current_message_id: UUID
    through_ordinal: int
    topic_start_ordinal: int
    facts: list[SelectedFact]
    utterances: list[SelectedUtterance]
    needs_confirmation: list[str]
    excluded_fact_keys: list[str]
    history_has_more: bool
    status: Literal["ready", "requires_confirmation", "source_limit"]
    authority: Literal["context_not_legal_evidence"] = "context_not_legal_evidence"


def _question(record: ContextRecord) -> QuestionRequest | None:
    if record.original.role != "user" or "question" not in record.original.payload:
        return None
    return QuestionRequest.model_validate(record.original.payload)


def topic_start(
    records: list[ContextRecord], *, confirmed_purpose: str | None, initial: int = 1
) -> int:
    boundary = initial
    previous_purpose = confirmed_purpose
    for record in sorted(records, key=lambda r: r.ordinal):
        question = _question(record)
        if question is not None and (
            _TOPIC_CHANGE.search(question.question)
            or (
                question.purpose is not None
                and previous_purpose is not None
                and question.purpose != previous_purpose
            )
        ):
            boundary = max(boundary, record.ordinal)
        if question is not None and question.purpose is not None:
            previous_purpose = question.purpose
    return boundary


def select_context(
    conversation: UUID,
    current: ContextRecord,
    recent: list[ContextRecord],
    confirmed: "CurrentFactSelection",
    evidence: list[FactEvidence],
    *,
    boundary: int = 1,
    history_has_more: bool = False,
) -> ContextSelection:
    """Trusted caller authenticates ownership; all supplied record scopes are still checked."""
    if len({r.original.message_id for r in recent}) != len(recent) or any(
        r.original.message_id == current.original.message_id for r in recent
    ):
        raise ValueError("duplicate_context_record")
    if confirmed.status == "limit_exceeded" and confirmed.facts:
        raise ValueError("invalid_context_source_limit")
    records = [*recent, current]
    if current.ordinal < 1 or any(
        r.original.conversation_id != conversation or not 1 <= r.ordinal <= current.ordinal
        for r in records
    ):
        raise ValueError("context_record_scope")
    by_ordinal = {r.ordinal: r.original.message_id for r in records}
    by_id = {r.original.message_id: r.ordinal for r in records}
    if len(by_ordinal) != len(by_id) or any(
        by_ordinal[r.ordinal] != r.original.message_id or by_id[r.original.message_id] != r.ordinal
        for r in records
    ):
        raise ValueError("context_record_identity")
    question = _question(current)
    if question is None or not 1 <= boundary <= current.ordinal:
        raise ValueError("context_current_question")
    purpose = next((f.value for f in confirmed.facts if f.fact_key == "purpose"), None)
    boundary = topic_start(records, confirmed_purpose=purpose, initial=boundary)
    evidence_by_id = {e.memory.memory_id: e for e in evidence}
    if len(evidence_by_id) != len(evidence):
        raise ValueError("duplicate_context_evidence")
    facts = []
    excluded = set(confirmed.ambiguous_fact_keys)
    needs = set(confirmed.ambiguous_fact_keys) & set(CONTEXT_FACT_KEYS)
    for memory in confirmed.facts:
        if memory.conversation_id != conversation:
            raise ValueError("context_memory_scope")
        item = evidence_by_id.get(memory.memory_id)
        if item is None or item.memory != memory:
            raise ValueError("missing_context_evidence")
        verify_original(memory, item.source.original)
        proof = item.confirmation
        if (
            proof.original.conversation_id != conversation
            or proof.original.role != "user"
            or proof.original.message_id != memory.confirmed_by_message_id
            or not 1 <= item.source.ordinal <= proof.ordinal <= current.ordinal
            or memory.status != "confirmed"
            or memory.kind != "confirmed_fact"
        ):
            raise ValueError("context_confirmation_scope")
        if memory.fact_key not in CONTEXT_FACT_KEYS or proof.ordinal < boundary:
            excluded.add(memory.fact_key)
            continue
        explicit = getattr(question, memory.fact_key, None)
        if explicit is not None and str(explicit) != memory.value:
            excluded.add(memory.fact_key)
            needs.add(memory.fact_key)
            continue
        assert memory.confirmed_by_message_id is not None
        facts.append(
            SelectedFact(
                memory_id=memory.memory_id,
                version=memory.version,
                fact_key=memory.fact_key,
                value=memory.value,
                source=memory.source,
                confirmed_by_message_id=memory.confirmed_by_message_id,
            )
        )
    # Keep whole recent user questions, never assistant drafts/claims or arbitrary payload fields.
    utterances = []
    for record in sorted(recent, key=lambda r: r.ordinal):
        previous = _question(record)
        if previous is not None and boundary <= record.ordinal < current.ordinal:
            utterances.append(
                SelectedUtterance(
                    message_id=record.original.message_id,
                    ordinal=record.ordinal,
                    question=previous,
                )
            )
    utterances = utterances[-4:]
    return ContextSelection(
        conversation_id=conversation,
        current_message_id=current.original.message_id,
        through_ordinal=current.ordinal,
        topic_start_ordinal=boundary,
        facts=sorted(facts, key=lambda f: f.fact_key),
        utterances=utterances,
        needs_confirmation=sorted(needs),
        excluded_fact_keys=sorted(excluded),
        history_has_more=history_has_more or len(recent) > len(utterances),
        status="source_limit"
        if confirmed.status == "limit_exceeded"
        else "requires_confirmation"
        if needs
        else "ready",
    )
