"""An ephemeral LangGraph workflow; no HTTP, memory, tools or approval persistence."""

from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from langgraph.graph import END, START, StateGraph
from langsmith import tracing_context
from pydantic import Field, model_validator

from .contracts import Answer, Contract, InsufficientEvidence, NeedsClarification, QuestionRequest
from .evidence_pack import EvidencePack
from .nvidia_generation import AnswerDraft, GenerationResult
from .search_policy import (
    ClarificationPlan,
    SearchConditions,
    SearchPlan,
    UnsupportedDatePlan,
    plan_search,
)

type Search = Callable[[SearchConditions], Awaitable[EvidencePack]]
type Generate = Callable[[QuestionRequest, EvidencePack], Awaitable[GenerationResult]]


type ValidationCode = Literal[
    "accepted",
    "invalid_citation",
    "unsupported_claim",
    "conflicting_evidence",
    "insufficient_evidence",
    "validation_not_configured",
]


class ValidationDecision(Contract):
    code: ValidationCode
    answer: Answer | None = Field(repr=False)

    @model_validator(mode="after")
    def matching_decision(self) -> Self:
        if (self.code == "accepted") != (self.answer is not None):
            raise ValueError("only an accepted decision may contain an answer")
        return self


type Validate = Callable[
    [UUID, SearchConditions, EvidencePack, AnswerDraft], Awaitable[ValidationDecision]
]


class RunResult(Contract):
    status: Literal["completed", "abstained", "validation_rejected"]
    answer: Answer | None = Field(repr=False)
    validation_code: ValidationCode | None


class GraphError(Exception):
    pass


class _State(Contract):
    request_id: UUID
    question: QuestionRequest = Field(repr=False)
    now: datetime
    plan: SearchPlan | None = Field(default=None, repr=False)
    evidence: EvidencePack | None = Field(default=None, repr=False)
    generation: GenerationResult | None = Field(default=None, repr=False)
    validation: ValidationDecision | None = Field(default=None, repr=False)
    result: RunResult | None = Field(default=None, repr=False)


class _Output(Contract):
    result: RunResult


def _terminal(answer: Answer, validation: ValidationDecision | None = None) -> RunResult:
    return RunResult(
        status="completed" if answer.status == "answered" else "abstained",
        answer=answer,
        validation_code=validation.code if validation else None,
    )


class RAGWorkflow:
    def __init__(self, *, search: Search, generate: Generate, validate: Validate) -> None:
        # A verifier is required. There is deliberately no permissive default.
        async def plan(state: _State) -> dict[str, object]:
            selected = plan_search(state.question, now=state.now)
            if isinstance(selected, ClarificationPlan):
                answer = NeedsClarification(
                    request_id=state.request_id,
                    as_of=selected.as_of,
                    status="needs_clarification",
                    questions=(selected.question,),
                )
                return {"plan": selected, "result": _terminal(answer)}
            if isinstance(selected, UnsupportedDatePlan):
                unavailable = InsufficientEvidence(
                    request_id=state.request_id,
                    as_of=selected.as_of,
                    status="insufficient_evidence",
                    reason="unsupported_date",
                )
                return {"plan": selected, "result": _terminal(unavailable)}
            return {"plan": selected}

        async def retrieve(state: _State) -> dict[str, object]:
            assert isinstance(state.plan, SearchConditions)
            pack = await search(state.plan)
            if pack.as_of != state.plan.as_of:
                raise GraphError("evidence_date_mismatch")
            return {"evidence": pack}

        async def assess(state: _State) -> dict[str, object]:
            assert isinstance(state.plan, SearchConditions) and state.evidence is not None
            pack = state.evidence
            if pack.status == "not_ready":
                raise GraphError("corpus_not_ready")
            if pack.status == "empty":
                answer = InsufficientEvidence(
                    request_id=state.request_id,
                    as_of=state.plan.as_of,
                    status="insufficient_evidence",
                    reason="unsupported_date" if pack.reason == "unsupported_date" else "not_found",
                )
                return {"result": _terminal(answer)}
            if pack.status != "ready" or not pack.items:
                raise GraphError("invalid_evidence_pack")
            return {}

        async def draft(state: _State) -> dict[str, object]:
            assert state.evidence is not None
            return {"generation": await generate(state.question, state.evidence)}

        async def verify(state: _State) -> dict[str, object]:
            assert (
                isinstance(state.plan, SearchConditions)
                and state.evidence is not None
                and state.generation is not None
            )
            decision = await validate(
                state.request_id, state.plan, state.evidence, state.generation.draft
            )
            # Validate injected results too; SDK objects never decide publication.
            decision = ValidationDecision.model_validate(decision)
            if decision.answer is not None and (
                decision.answer.request_id != state.request_id
                or decision.answer.as_of != state.plan.as_of
            ):
                raise GraphError("validation_context_mismatch")
            return {"validation": decision}

        async def finish(state: _State) -> dict[str, object]:
            assert state.validation is not None
            decision = state.validation
            result = (
                _terminal(decision.answer, decision)
                if decision.answer is not None
                else RunResult(
                    status="validation_rejected", answer=None, validation_code=decision.code
                )
            )
            return {"result": result}

        def route(state: _State) -> Literal["next", "stop"]:
            return "stop" if state.result is not None else "next"

        workflow = StateGraph(_State, output_schema=_Output)
        workflow.add_node("plan_search", plan)
        workflow.add_node("retrieve", retrieve)
        workflow.add_node("assess", assess)
        workflow.add_node("generate", draft)
        workflow.add_node("validate", verify)
        workflow.add_node("finish", finish)
        workflow.add_edge(START, "plan_search")
        workflow.add_conditional_edges("plan_search", route, {"next": "retrieve", "stop": END})
        workflow.add_edge("retrieve", "assess")
        workflow.add_conditional_edges("assess", route, {"next": "generate", "stop": END})
        workflow.add_edge("generate", "validate")
        workflow.add_edge("validate", "finish")
        workflow.add_edge("finish", END)
        self._graph = workflow.compile()  # No checkpointer, cache, store or retry policy.

    async def run(self, request_id: UUID, question: QuestionRequest, *, now: datetime) -> RunResult:
        state = _State(request_id=request_id, question=question, now=now)
        # LangGraph callbacks otherwise inherit global LangSmith tracing settings.
        # Legal questions, evidence and drafts must not become exported run traces.
        with tracing_context(enabled=False):
            output = await self._graph.ainvoke(
                state, config={"recursion_limit": 8, "callbacks": []}
            )
        return _Output.model_validate(output).result
