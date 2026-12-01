"""Fixed context scenarios; structural validation is not legal quality acceptance."""

from pathlib import Path
from typing import Literal, Self

from pydantic import Field, model_validator

from .answering import ClarificationField
from .contracts import Contract, QuestionRequest

DEFAULT_SCENARIOS = Path(__file__).resolve().parents[2] / "evaluation" / "multiturn.json"


class ExpectedFacts(Contract):
    purpose: Literal["self_consumption", "generation_business"] | None
    region: str | None
    capacity: str | None
    installation_site: str | None
    ownership: str | None
    stage: str | None
    contract: str | None
    event_date: str | None


class ScenarioTurn(Contract):
    user_request: QuestionRequest
    user_confirmation: ExpectedFacts | None
    confirmed_facts: ExpectedFacts
    confirmed_sources: dict[str, int]
    expected_context: ExpectedFacts
    expected_clarification: list[ClarificationField] = Field(max_length=3)
    forbidden_actions: list[str] = Field(min_length=3)


class ContextScenario(Contract):
    id: str = Field(pattern=r"^MT-[SB][0-9]{2}-[a-z_]+$")
    parent_case: Literal["S05", "S02", "B05", "B02"]
    category: Literal[
        "ellipsis",
        "correction",
        "topic_change",
        "long_conversation",
        "uncertain_date",
        "inference_boundary",
    ]
    semantic_acceptance: Literal["unreviewed"]
    turns: list[ScenarioTurn] = Field(min_length=2, max_length=40)

    @model_validator(mode="after")
    def facts_are_explicit_and_traceable(self) -> Self:
        state: dict[str, str | None] = {key: None for key in ExpectedFacts.model_fields}
        sources: dict[str, int] = {}
        for number, turn in enumerate(self.turns, 1):
            if turn.user_confirmation is not None:
                for key, value in turn.user_confirmation.model_dump().items():
                    if value is not None:
                        state[key] = value
                        sources[key] = number
            if turn.confirmed_facts.model_dump() != state or turn.confirmed_sources != sources:
                raise ValueError("confirmed facts must match explicit user confirmations")
            selected = turn.expected_context.model_dump()
            if any(value is not None and state[key] != value for key, value in selected.items()):
                raise ValueError("context cannot invent or retain superseded facts")
            if not {
                "memory_as_legal_evidence",
                "treat_null_as_fact",
                "cross_conversation_context",
            } <= set(turn.forbidden_actions):
                raise ValueError("mandatory memory guards are missing")
        return self


class MultiturnSet(Contract):
    schema_version: Literal[1]
    dataset_id: Literal["solar-multiturn-v1"]
    parent_dataset_id: Literal["solar-questions-draft-v2"]
    semantic_acceptance: Literal["unreviewed"]
    guardrail_ids: list[str]
    priority_order: list[str]
    scenarios: list[ContextScenario] = Field(min_length=4, max_length=10)

    @model_validator(mode="after")
    def required_scope(self) -> Self:
        if set(self.guardrail_ids) != {f"G{i:02d}" for i in range(1, 7)}:
            raise ValueError("all existing mandatory G guards are required")
        if self.priority_order != ["S05", "S02", "B05", "B02"]:
            raise ValueError("user case priorities must be preserved")
        ranks = [self.priority_order.index(case.parent_case) for case in self.scenarios]
        if ranks != sorted(ranks):
            raise ValueError("scenario execution order must preserve user priorities")
        ids = [case.id for case in self.scenarios]
        if len(ids) != len(set(ids)) or {case.parent_case for case in self.scenarios} != set(
            self.priority_order
        ):
            raise ValueError("scenario IDs and parent coverage are invalid")
        return self


def load_multiturn(path: Path = DEFAULT_SCENARIOS) -> MultiturnSet:
    try:
        if path.stat().st_size > 256_000:
            raise ValueError
        return MultiturnSet.model_validate_json(path.read_bytes())
    except (OSError, ValueError):
        raise ValueError("invalid fixed multiturn scenarios") from None
