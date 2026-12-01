from datetime import UTC, datetime
from uuid import uuid4

import pytest
from test_context_budget import selected
from test_nvidia_generation import context as context

from law_rag_api.answer_gate import decide_answer
from law_rag_api.citations import CitationCheck
from law_rag_api.context_budget import budget_context
from law_rag_api.nvidia_generation import AnswerDraft
from law_rag_api.question_context import ContextClarification, compile_question_context
from law_rag_api.search_policy import plan_search

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def test_confirmed_dates_purpose_capacity_and_units_are_preserved_without_changing_original():
    original, selection, _ = selected(
        "그럼 신청 조건은요?",
        previous=["설비 조건 확인"],
        facts={
            "purpose": "self_consumption",
            "region": "충남 서산",
            "capacity": "3 kW",
            "event_date": "2026-11-30",
        },
    )
    plan = compile_question_context(original, budget_context(original, selection), now=NOW)
    assert plan.effective_question.purpose == "self_consumption"
    assert plan.effective_question.region == "충남 서산"
    assert plan.effective_question.event_date.isoformat() == "2026-11-30"
    assert original.purpose is None and original.event_date is None
    assert plan.effective_question.question == original.question
    assert "capacity: 3 kW" in plan.retrieval_query
    assert {f.fact_key: f.value for f in plan.packet.facts}["capacity"] == "3 kW"
    assert len(plan.confirmed_fact_keys) == 4
    assert plan_search(plan.effective_question, now=NOW).as_of.isoformat() == "2026-11-30"


def test_uncertain_past_date_in_prior_utterance_does_not_turn_into_current_law_query():
    original, selection, _ = selected(
        "그럼 계속해도 돼요?", previous=["2024년쯤 허가받았어요. 정확한 날짜는 몰라요."]
    )
    with pytest.raises(ContextClarification, match="context_confirmation_required") as failure:
        compile_question_context(original, budget_context(original, selection), now=NOW)
    assert "날짜" in failure.value.question
    assert original.event_date is None


def test_unsupported_confirmed_purpose_is_not_guessed_and_long_query_is_not_clipped():
    original, selection, _ = selected(previous=["설비 조건"], facts={"purpose": "모르겠어요"})
    with pytest.raises(ContextClarification):
        compile_question_context(original, budget_context(original, selection), now=NOW)
    original, selection, _ = selected("태양광" * 1000, previous=["이전문의" * 500])
    with pytest.raises(ContextClarification):
        compile_question_context(original, budget_context(original, selection), now=NOW)
    assert original.question == "태양광" * 1000


def test_confirmed_capacity_is_not_asked_again_but_missing_region_still_is(context):
    question, pack = context
    conditions = plan_search(question, now=pack.items[0].source_checked_at)
    draft = AnswerDraft(
        status="needs_clarification",
        claims=(),
        questions=("capacity", "region"),
        reason=None,
        explanation=None,
    )
    decision = decide_answer(
        uuid4(),
        conditions,
        pack,
        draft,
        CitationCheck(code="valid"),
        confirmed_fact_keys=frozenset({"capacity"}),
    )
    assert decision.answer.questions == ("설치 장소가 있는 시·군·구는 어디인가요?",)
    assert decision.answer.status == "needs_clarification"
