"""Bind human decisions to exact content and context; never authorize external writes."""

import hashlib
import hmac
import json
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from .contracts import CalendarDate, Contract, Identifier, Text
from .memory_contracts import FactKey, MemoryValue

StateVersion = Annotated[int, Field(ge=1, le=2**31 - 1, strict=True)]
ConfirmationKind = Literal["fact_check", "important_judgment", "investigation_direction"]
NextAction = Literal[
    "apply_confirmed_facts", "continue_legal_research", "choose_research_direction"
]
Decision = Literal["confirm", "edit", "reject"]


Fingerprint = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
DirectionID = Literal["official_legal_sources", "agency_guidance", "clarify_user_facts"]
_NEXT_ACTIONS: dict[ConfirmationKind, NextAction] = {
    "fact_check": "apply_confirmed_facts",
    "important_judgment": "continue_legal_research",
    "investigation_direction": "choose_research_direction",
}

_ACTION_LABELS: dict[NextAction, str] = {
    "apply_confirmed_facts": "확인한 내용을 대화에 반영",
    "continue_legal_research": "확인한 범위로 법률자료 추가 조사",
    "choose_research_direction": "선택한 방향으로 자료 조사",
}


class SourceBinding(Contract):
    version_id: UUID
    snapshot_id: UUID
    raw_sha256: Fingerprint


class ConfirmationSnapshot(Contract):
    as_of: CalendarDate
    fact_versions: dict[UUID, StateVersion] = Field(max_length=100)
    source_versions: dict[Identifier, SourceBinding] = Field(max_length=30)


class CandidateFact(Contract):
    fact_key: FactKey
    label: Text = Field(max_length=120)
    value: MemoryValue = Field(repr=False)
    memory_id: UUID | None = None
    memory_version: StateVersion | None = None

    @model_validator(mode="after")
    def paired_memory(self) -> Self:
        if (self.memory_id is None) != (self.memory_version is None):
            raise ValueError("memory identity and version must be paired")
        return self


class ResearchDirection(Contract):
    id: DirectionID
    label: Text = Field(max_length=160)


class ConfirmationRequest(Contract):
    contract_version: Literal["human-confirmation-v1"] = "human-confirmation-v1"
    confirmation_id: UUID
    owner_id: UUID
    conversation_id: UUID
    execution_id: UUID
    state_version: StateVersion
    kind: ConfirmationKind
    summary: Text = Field(max_length=1200, repr=False)
    facts: tuple[CandidateFact, ...] = Field(default=(), max_length=10)
    directions: tuple[ResearchDirection, ...] = Field(default=(), max_length=5)
    proposed_direction_id: DirectionID | None = None
    snapshot: ConfirmationSnapshot
    created_at: AwareDatetime
    expires_at: AwareDatetime | None = None
    state: Literal[
        "pending", "confirmed", "edited", "rejected", "expired", "superseded", "cancelled"
    ] = "pending"

    @model_validator(mode="after")
    def coherent_target(self) -> Self:
        if self.expires_at is not None and self.expires_at <= self.created_at:
            raise ValueError("confirmation expiry must follow creation")
        fact_keys = [item.fact_key for item in self.facts]
        direction_ids = [item.id for item in self.directions]
        if len(fact_keys) != len(set(fact_keys)) or len(direction_ids) != len(set(direction_ids)):
            raise ValueError("confirmation choices must be unique")
        if self.kind == "investigation_direction":
            if self.facts or not self.directions or self.proposed_direction_id not in direction_ids:
                raise ValueError("research direction must be one of the offered choices")
        elif self.directions or self.proposed_direction_id is not None:
            raise ValueError("only a direction request can offer research choices")
        if self.kind == "fact_check" and not self.facts:
            raise ValueError("fact confirmation needs an explicit target")
        for item in self.facts:
            if (
                item.memory_id is not None
                and self.snapshot.fact_versions.get(item.memory_id) != item.memory_version
            ):
                raise ValueError("fact confirmation must bind the memory version")
        return self

    @property
    def next_action(self) -> NextAction:
        return _NEXT_ACTIONS[self.kind]

    @property
    def allowed_decisions(self) -> tuple[Decision, ...]:
        if self.state != "pending":
            return ()
        return (
            ("confirm", "edit", "reject")
            if self.facts or self.directions
            else ("confirm", "reject")
        )

    def binding_hash(self) -> str:
        payload = json.dumps(
            self.model_dump(mode="json")
            | {
                "next_action": self.next_action,
                "next_action_label": _ACTION_LABELS[self.next_action],
            },
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode()).hexdigest()


class ConfirmationResponse(Contract):
    confirmation_id: UUID
    expected_state_version: StateVersion
    request_hash: Fingerprint
    decision: Decision
    edits: dict[FactKey, MemoryValue] = Field(default_factory=dict, max_length=10, repr=False)
    chosen_direction_id: DirectionID | None = None


class ConfirmationResolution(Contract):
    confirmation_id: UUID
    state: Literal["confirmed", "edited", "rejected"]
    next_action: NextAction | None
    revalidation_required: bool
    edits: dict[FactKey, MemoryValue] = Field(default_factory=dict, repr=False)
    chosen_direction_id: DirectionID | None = None


def resolve_confirmation(
    request: ConfirmationRequest,
    response: ConfirmationResponse,
    *,
    actor_owner: UUID,
    current_state_version: int,
    current_snapshot: ConfirmationSnapshot,
    now: datetime,
) -> ConfirmationResolution:
    if actor_owner != request.owner_id:
        raise ValueError("confirmation_not_found")
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("invalid_confirmation_clock")
    if request.state != "pending":
        raise ValueError("confirmation_already_resolved")
    if response.confirmation_id != request.confirmation_id or not hmac.compare_digest(
        response.request_hash, request.binding_hash()
    ):
        raise ValueError("confirmation_binding_mismatch")
    if (
        request.state_version != current_state_version
        or response.expected_state_version != current_state_version
        or request.snapshot != current_snapshot
    ):
        raise ValueError("confirmation_stale")
    if now < request.created_at:
        raise ValueError("invalid_confirmation_clock")
    if request.expires_at is not None and now >= request.expires_at:
        raise ValueError("confirmation_expired")
    if response.decision not in request.allowed_decisions:
        raise ValueError("confirmation_edit_not_allowed")
    if response.decision in {"confirm", "reject"}:
        if response.edits or response.chosen_direction_id is not None:
            raise ValueError("confirmation_unexpected_edits")
        return ConfirmationResolution(
            confirmation_id=request.confirmation_id,
            state="confirmed" if response.decision == "confirm" else "rejected",
            next_action=request.next_action if response.decision == "confirm" else None,
            revalidation_required=False,
            chosen_direction_id=request.proposed_direction_id
            if response.decision == "confirm"
            else None,
        )
    if request.kind == "investigation_direction":
        if response.edits or response.chosen_direction_id not in {
            item.id for item in request.directions
        }:
            raise ValueError("confirmation_unknown_direction")
    elif (
        not response.edits
        or not set(response.edits) <= {item.fact_key for item in request.facts}
        or response.chosen_direction_id is not None
    ):
        raise ValueError("confirmation_unknown_fact_edit")
    # Edits invalidate the old approval. Persist/revalidate the new facts and issue a fresh request.
    return ConfirmationResolution(
        confirmation_id=request.confirmation_id,
        state="edited",
        next_action=None,
        revalidation_required=True,
        edits=response.edits,
        chosen_direction_id=response.chosen_direction_id,
    )


def confirmation_view(request: ConfirmationRequest) -> dict[str, object]:
    """An example DTO for API/native dialog; opaque IDs remain hidden from visible labels."""

    return {
        "contract_version": request.contract_version,
        "confirmation_id": str(request.confirmation_id),
        "state_version": request.state_version,
        "request_hash": request.binding_hash(),
        "kind": request.kind,
        "state": request.state,
        "summary": request.summary,
        "facts": [
            {"key": item.fact_key, "label": item.label, "value": item.value}
            for item in request.facts
        ],
        "directions": [item.model_dump() for item in request.directions],
        "selected_direction_id": request.proposed_direction_id,
        "next_action_label": _ACTION_LABELS[request.next_action],
        "allowed_decisions": list(request.allowed_decisions),
        "expires_at": request.expires_at.isoformat() if request.expires_at else None,
    }
