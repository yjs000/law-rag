"""Compile verified user context into existing search fields without promoting utterances."""

from dataclasses import dataclass, field
from datetime import datetime

from pydantic import TypeAdapter, ValidationError

from .answering import ClarificationField
from .context_budget import ContextBudgetResult, ContextPacket
from .contracts import NeedsClarification, QuestionRequest
from .events import Completed
from .search_policy import ClarificationPlan, plan_search


@dataclass(frozen=True)
class QuestionContext:
    original_question: QuestionRequest = field(repr=False)
    effective_question: QuestionRequest = field(repr=False)
    packet: ContextPacket = field(repr=False)
    retrieval_query: str = field(repr=False)
    confirmed_fact_keys: frozenset[ClarificationField]
    utf8_bytes: int


class ContextClarification(ValueError):
    def __init__(self, question: str) -> None:
        self.question = question
        super().__init__("context_confirmation_required")


def compile_question_context(
    question: QuestionRequest, budget: ContextBudgetResult, *, now: datetime
) -> QuestionContext:
    packet = budget.packet
    if budget.status != "ready" or packet is None:
        if budget.reason == "source_limit":
            raise ContextClarification(
                "확인할 대화 자료가 너무 많습니다. 필요한 조건을 적어 새 대화에서 질문해 주세요."
            )
        if budget.reason == "current_input_too_large":
            raise ContextClarification(
                "질문이 너무 깁니다. 입력은 보존했습니다. 확인할 내용을 나누어 질문해 주세요."
            )
        if budget.reason == "fact_budget_exceeded":
            raise ContextClarification(
                "확인한 조건이 너무 많습니다. 이번 조건을 적어 새 대화에서 질문해 주세요."
            )
        raise ContextClarification("이번 설치 조건과 확인할 내용을 한 질문으로 정리해 주세요.")
    if packet.current_question != question:
        raise ValueError("context_question_mismatch")
    values = {fact.fact_key: fact.value for fact in packet.facts}
    fields = question.model_dump(mode="json")
    for key in ("purpose", "region", "event_date"):
        if fields[key] is None and key in values:
            fields[key] = values[key]
    try:
        effective = QuestionRequest.model_validate(fields)
    except ValidationError:
        raise ContextClarification("확인한 지역·사용 목적·사건 날짜를 다시 알려주세요.") from None
    if (
        effective.as_of is None
        and effective.event_date is None
        and any(
            isinstance(plan_search(item.question, now=now), ClarificationPlan)
            or item.question.as_of is not None
            or item.question.event_date is not None
            for item in packet.utterances
        )
    ):
        raise ContextClarification(
            "설치·허가·행위가 있었던 날짜는 언제인가요? 정확하지 않으면 알려주세요."
        )
    # Only retrieval receives older utterances. The publication gate keeps the current question
    # and the typed confirmed facts, so an old unconfirmed phrase cannot suppress clarification.
    query = "\n".join(
        [
            *(item.question.question for item in packet.utterances),
            *(f"{fact.fact_key}: {fact.value}" for fact in packet.facts),
            question.question,
        ]
    )
    if len(query) > 4000:
        raise ContextClarification("이번 설치 조건과 확인할 내용을 한 질문으로 정리해 주세요.")
    keys = frozenset(TypeAdapter(ClarificationField).validate_python(key) for key in values)
    return QuestionContext(question, effective, packet, query, keys, budget.utf8_bytes)


def reconfirm_changed_context(terminal: Completed) -> Completed:
    return Completed(
        request_id=terminal.request_id,
        sequence=terminal.sequence,
        event="completed",
        answer=NeedsClarification(
            request_id=terminal.request_id,
            as_of=terminal.answer.as_of,
            status="needs_clarification",
            questions=("확인한 설치 조건이 바뀌었습니다. 이번 질문의 조건을 다시 확인해 주세요.",),
        ),
    )
