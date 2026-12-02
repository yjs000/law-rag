from datetime import UTC, date, datetime

import pytest

from law_rag_api.contracts import QuestionRequest
from law_rag_api.search_policy import (
    ClarificationPlan,
    SearchConditions,
    UnsupportedDatePlan,
    plan_search,
    version_covers_date,
)

NOW = datetime(2026, 11, 30, 14, tzinfo=UTC)


def test_no_date_uses_korean_calendar_day_without_changing_input_or_facts():
    request = QuestionRequest(question="  서울에서 태양광 발전사업을 검토합니다.  ")
    plan = plan_search(request, now=NOW)
    assert isinstance(plan, SearchConditions)
    assert plan.as_of == date(2026, 11, 30) and plan.mode == "current"
    assert plan.query == request.question and plan.date_basis == "current_date"
    assert plan.region is None and plan.purpose is None
    assert "태양광" not in repr(plan)
    midnight = plan_search(request, now=datetime(2026, 11, 30, 15, tzinfo=UTC))
    assert midnight.as_of == date(2026, 12, 1)


@pytest.mark.parametrize(
    "text",
    [
        "작년에 설치했는데 지금 기준으로 판단해도 되나요?",
        "몇 년 전 허가를 받았습니다.",
        "2020년에 설치했습니다.",
        "과거 사건입니다.",
        "2025-03-04의 처분을 확인하고 싶어요.",
    ],
)
def test_ambiguous_historical_question_is_not_silently_answered_with_current_law(text):
    plan = plan_search(QuestionRequest(question=text), now=NOW)
    assert isinstance(plan, ClarificationPlan)
    assert plan.reason == "event_date_required"


@pytest.mark.parametrize("intent", ["past", "uncertain"])
def test_model_may_request_clarification_but_cannot_invent_missing_dates(intent):
    plan = plan_search(
        QuestionRequest(question="설치한 설비가 있는데요."), now=NOW, temporal_intent=intent
    )
    assert isinstance(plan, ClarificationPlan)
    assert plan.reason == "event_date_required"


def test_model_current_label_cannot_override_obvious_historical_hint():
    plan = plan_search(
        QuestionRequest(question="작년에 설치한 설비입니다."), now=NOW, temporal_intent="current"
    )
    assert isinstance(plan, ClarificationPlan)


def test_explicit_event_day_is_preserved_for_historical_lookup():
    request = QuestionRequest(
        question="과거 허가를 확인하고 싶습니다.",
        event_date="2020-06-01",
        purpose="self_consumption",
        region="경기도",
    )
    plan = plan_search(request, now=NOW)
    assert isinstance(plan, SearchConditions)
    assert plan.as_of == date(2020, 6, 1) and plan.mode == "historical"
    assert plan.date_basis == "event_date"
    assert plan.region == request.region and plan.purpose == request.purpose


def test_conflicting_dates_are_a_question_not_arbitrary_precedence():
    request = QuestionRequest(
        question="허가 당시 기준이 궁금해요.", event_date="2020-01-01", as_of="2026-11-30"
    )
    plan = plan_search(request, now=NOW)
    assert isinstance(plan, ClarificationPlan)
    assert plan.reason == "conflicting_dates"


def test_explicit_future_date_is_not_replaced_by_current_sources():
    plan = plan_search(
        QuestionRequest(question="미래 기준이 궁금해요.", as_of="2027-01-01"), now=NOW
    )
    assert isinstance(plan, UnsupportedDatePlan)
    assert plan.as_of == date(2027, 1, 1)


def test_matching_explicit_dates_are_accepted_without_inference():
    plan = plan_search(
        QuestionRequest(question="기준을 확인합니다.", event_date="2026-11-30", as_of="2026-11-30"),
        now=NOW,
    )
    assert isinstance(plan, SearchConditions)
    assert plan.date_basis == "explicit_as_of"


def test_unknown_end_is_not_infinite_validity_and_only_verified_day_is_accepted():
    plan = plan_search(QuestionRequest(question="태양광 정의가 궁금해요."), now=NOW)
    assert isinstance(plan, SearchConditions)
    args = dict(source_id="000299", effective_from=date(2026, 9, 18), effective_until=None)
    assert not version_covers_date(plan, **args, verified_current_on=None)
    assert not version_covers_date(plan, **args, verified_current_on=date(2026, 11, 29))
    assert version_covers_date(plan, **args, verified_current_on=plan.as_of)


def test_known_historical_range_has_inclusive_boundaries_and_no_current_fallback():
    plan = plan_search(QuestionRequest(question="당시 법률", event_date="2020-06-01"), now=NOW)
    assert isinstance(plan, SearchConditions)
    args = dict(source_id="000299", effective_from=date(2020, 1, 1), verified_current_on=None)
    assert version_covers_date(plan, **args, effective_until=date(2020, 6, 1))
    assert not version_covers_date(plan, **args, effective_until=date(2020, 5, 31))
    assert not version_covers_date(plan, **args, effective_until=None)
    assert not version_covers_date(
        plan,
        source_id="000299",
        effective_from=date(2026, 9, 18),
        effective_until=None,
        verified_current_on=plan.as_of,
    )


def test_other_source_or_invalid_range_is_never_authorized_by_model_or_dates():
    plan = plan_search(QuestionRequest(question="태양광 법률"), now=NOW)
    assert isinstance(plan, SearchConditions)
    assert not version_covers_date(
        plan,
        source_id="999999",
        effective_from=date(2020, 1, 1),
        effective_until=date(2027, 1, 1),
        verified_current_on=plan.as_of,
    )
    assert not version_covers_date(
        plan,
        source_id="000299",
        effective_from=date(2020, 1, 1),
        effective_until=date(2019, 1, 1),
        verified_current_on=None,
    )


def test_policy_requires_timezone_aware_clock():
    with pytest.raises(ValueError, match="reference_clock_requires_timezone"):
        plan_search(QuestionRequest(question="질문"), now=datetime(2026, 11, 30))


def test_collected_default_uses_retained_day_without_overriding_explicit_dates():
    collected = date(2026, 11, 29)
    selected = plan_search(
        QuestionRequest(question="태양광 제도가 궁금해요."), now=NOW, collected_on=collected
    )
    assert isinstance(selected, SearchConditions)
    assert selected.as_of == collected and selected.mode == "collected"
    assert selected.date_basis == "collected_data"
    explicit = plan_search(
        QuestionRequest(question="태양광", as_of="2026-11-28"), now=NOW, collected_on=collected
    )
    assert isinstance(explicit, SearchConditions)
    assert explicit.as_of == date(2026, 11, 28) and explicit.mode == "historical"
    past = plan_search(
        QuestionRequest(question="작년에 설치했어요."), now=NOW, collected_on=collected
    )
    assert isinstance(past, ClarificationPlan)
