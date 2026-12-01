"""Measure exact UTF-8 context JSON; whole records fit or require explicit recovery."""

import re
from typing import Literal
from uuid import UUID

from pydantic import Field

from .context_selection import CONTEXT_FACT_KEYS, ContextSelection, SelectedFact, SelectedUtterance
from .contracts import Contract, QuestionRequest

MAX_CONTEXT_BYTES = 32 * 1024
FACT_PRIORITY = (
    "purpose",
    "event_date",
    "region",
    "capacity",
    "installation_site",
    "stage",
    "ownership",
    "contract",
)
_ELLIPSIS = re.compile(r"그럼|그[ ]|그것|그때|거기|해당|말한|앞서|처음|첫[ ]*질문")
_OLDER = re.compile(r"처음|첫[ ]*질문|앞서[ ]*말한")


class HistoryPage(Contract):
    conversation_id: UUID
    through_ordinal: int
    items: list[SelectedUtterance] = Field(max_length=4)
    next_before_ordinal: int | None
    status: Literal["ready", "source_limit"]


class ContextPacket(Contract):
    current_question: QuestionRequest = Field(repr=False)
    facts: list[SelectedFact] = Field(repr=False)
    utterances: list[SelectedUtterance] = Field(repr=False)
    authority: Literal["context_not_legal_evidence"] = "context_not_legal_evidence"


class BudgetExclusion(Contract):
    kind: Literal["fact", "utterance"]
    record_id: UUID
    version: int | None = None
    fact_key: str | None = None
    reason: Literal["byte_budget"] = "byte_budget"


type BudgetStatus = Literal[
    "ready", "requires_confirmation", "additional_history_required", "source_limit"
]
type BudgetReason = Literal[
    "ready",
    "source_limit",
    "ambiguous_facts",
    "current_input_too_large",
    "fact_budget_exceeded",
    "missing_antecedent",
    "antecedent_too_large",
    "older_history",
]


class ContextBudgetResult(Contract):
    status: BudgetStatus
    reason: BudgetReason
    packet: ContextPacket | None = Field(repr=False)
    utf8_bytes: int
    current_codepoints: int
    max_utf8_bytes: int
    excluded: list[BudgetExclusion]
    excluded_fact_keys: list[str]
    not_confirmed_fact_keys: list[str]
    inventory_complete: bool
    next_before_ordinal: int | None = None
    measurement: Literal["utf8_json_bytes_not_tokens"] = "utf8_json_bytes_not_tokens"


def packet_bytes(packet: ContextPacket) -> int:
    return len(packet.model_dump_json().encode("utf-8"))


def budget_context(
    question: QuestionRequest,
    selection: ContextSelection,
    *,
    max_bytes: int = MAX_CONTEXT_BYTES,
    older: HistoryPage | None = None,
) -> ContextBudgetResult:
    if type(max_bytes) is not int or not 64 <= max_bytes <= MAX_CONTEXT_BYTES:
        raise ValueError("invalid_context_budget")
    if older is not None and (
        older.conversation_id != selection.conversation_id
        or older.through_ordinal != selection.through_ordinal
    ):
        raise ValueError("context_history_scope")
    packet = ContextPacket(current_question=question, facts=[], utterances=[])
    excluded: list[BudgetExclusion] = []
    known = (
        {f.fact_key for f in selection.facts}
        | set(selection.excluded_fact_keys)
        | set(selection.needs_confirmation)
    )
    known |= {key for key in CONTEXT_FACT_KEYS if getattr(question, key, None) is not None}
    complete = selection.status != "source_limit"
    missing = sorted(set(CONTEXT_FACT_KEYS) - known) if complete else []

    def result(
        status: BudgetStatus, reason: BudgetReason, *, before: int | None = None
    ) -> ContextBudgetResult:
        return ContextBudgetResult(
            status=status,
            reason=reason,
            packet=packet if status == "ready" else None,
            utf8_bytes=packet_bytes(packet) if status == "ready" else 0,
            current_codepoints=len(question.question),
            max_utf8_bytes=max_bytes,
            excluded=excluded,
            excluded_fact_keys=selection.excluded_fact_keys,
            not_confirmed_fact_keys=missing,
            inventory_complete=complete,
            next_before_ordinal=before,
        )

    if not complete or (older is not None and older.status == "source_limit"):
        return result("source_limit", "source_limit")
    if selection.status == "requires_confirmation":
        return result("requires_confirmation", "ambiguous_facts")
    if packet_bytes(packet) > max_bytes:
        return result("requires_confirmation", "current_input_too_large")
    facts = sorted(selection.facts, key=lambda f: FACT_PRIORITY.index(f.fact_key))
    for fact in facts:
        candidate = packet.model_copy(update={"facts": [*packet.facts, fact]})
        if packet_bytes(candidate) <= max_bytes:
            packet = candidate
        else:
            excluded.append(
                BudgetExclusion(
                    kind="fact",
                    record_id=fact.memory_id,
                    version=fact.version,
                    fact_key=fact.fact_key,
                )
            )
    if excluded:
        return result("requires_confirmation", "fact_budget_exceeded")
    utterances = list(selection.utterances)
    if older is not None:
        if (
            older.conversation_id != selection.conversation_id
            or older.through_ordinal != selection.through_ordinal
        ):
            raise ValueError("context_history_scope")
        if any(
            not selection.topic_start_ordinal <= u.ordinal < selection.through_ordinal
            for u in older.items
        ):
            raise ValueError("context_history_position")
        utterances += older.items
    if len({u.message_id for u in utterances}) != len(utterances) or len(
        {u.ordinal for u in utterances}
    ) != len(utterances):
        raise ValueError("duplicate_context_history")
    needs_antecedent = bool(_ELLIPSIS.search(question.question))
    if _OLDER.search(question.question) and selection.history_has_more:
        if older is None:
            before = min((u.ordinal for u in utterances), default=selection.through_ordinal)
            return result("additional_history_required", "older_history", before=before)
        if older.next_before_ordinal is not None:
            return result("requires_confirmation", "missing_antecedent")
    # Newest whole utterances first; an explicit first-question reference requires the oldest too.
    ordered = sorted(utterances, key=lambda u: u.ordinal, reverse=True)
    required = {ordered[0].message_id} if needs_antecedent and ordered else set()
    if _OLDER.search(question.question) and ordered:
        required.add(ordered[-1].message_id)
    for utterance in ordered:
        candidate = packet.model_copy(
            update={"utterances": sorted([*packet.utterances, utterance], key=lambda u: u.ordinal)}
        )
        if packet_bytes(candidate) <= max_bytes:
            packet = candidate
        else:
            excluded.append(BudgetExclusion(kind="utterance", record_id=utterance.message_id))
    if any(item.record_id in required for item in excluded):
        return result("requires_confirmation", "antecedent_too_large")
    if needs_antecedent and not packet.utterances:
        if selection.history_has_more and older is None:
            return result(
                "additional_history_required",
                "missing_antecedent",
                before=selection.through_ordinal,
            )
        return result("requires_confirmation", "missing_antecedent")
    return result("ready", "ready")
