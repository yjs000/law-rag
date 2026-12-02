from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from test_nvidia_generation import context as context
from test_nvidia_generation import draft

from law_rag_api.answer_gate import decide_answer
from law_rag_api.citations import CitationCheck
from law_rag_api.nvidia_generation import AnswerDraft
from law_rag_api.rag_graph import GraphError
from law_rag_api.search_policy import plan_search


def decide(context, *, generated=None, checked=None, conditions=None, pack=None):
    question, original = context
    selected = conditions or plan_search(question, now=original.items[0].source_checked_at)
    return decide_answer(
        uuid4(),
        selected,
        pack or original,
        generated or AnswerDraft.model_validate(draft()),
        checked or CitationCheck(code="valid", evidence=original.items),
    )


def test_answer_contains_only_verified_canonical_evidence(context):
    result = decide(context)
    assert result.code == "accepted" and result.answer.status == "answered"
    assert result.answer.evidence == (context[1].items[0].evidence,)
    assert result.answer.as_of == context[1].as_of


def test_model_may_report_missing_material_without_inventing_a_conflict(context):
    generated = AnswerDraft.model_validate(
        draft(status="insufficient_evidence", claims=[], reason="not_found")
    )
    result = decide(context, generated=generated, checked=CitationCheck(code="valid"))
    assert result.answer.status == "insufficient_evidence" and result.answer.reason == "not_found"


@pytest.mark.parametrize("reason", ["conflicting_sources", "unsupported_date"])
def test_model_cannot_invent_a_source_conflict_or_unsupported_reference_date(reason):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        AnswerDraft.model_validate(draft(status="insufficient_evidence", claims=[], reason=reason))


def test_missing_facts_remain_questions_instead_of_assumed_values(context):
    generated = AnswerDraft.model_validate(
        draft(status="needs_clarification", claims=[], questions=["purpose", "capacity"])
    )
    result = decide(context, generated=generated, checked=CitationCheck(code="valid"))
    assert result.answer.status == "needs_clarification"
    assert result.answer.questions == (
        "만든 전기는 주로 직접 쓰실 건가요, 판매하실 건가요?",
        "생각 중이거나 설치한 설비의 용량은 어느 정도인가요? 모르면 모른다고 알려 주세요.",
    )
    assert not hasattr(result.answer, "claims")


def test_out_of_scope_does_not_publish_model_generated_legal_explanation(context):
    generated = AnswerDraft.model_validate(
        draft(status="out_of_scope", claims=[], explanation="external_action")
    )
    result = decide(context, generated=generated, checked=CitationCheck(code="valid"))
    assert result.answer.status == "out_of_scope"
    assert "대신 허가를 신청하거나 계약을 제출" in result.answer.explanation


def test_free_form_legal_conclusion_cannot_be_a_refusal_reason():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        AnswerDraft.model_validate(
            draft(
                status="out_of_scope",
                claims=[],
                explanation="허가가 반드시 면제됩니다.",
            )
        )


def test_confirmed_structured_facts_are_not_asked_again(context):
    generated = AnswerDraft.model_validate(
        draft(status="needs_clarification", claims=[], questions=["purpose", "region", "capacity"])
    )
    selected = plan_search(context[0], now=context[1].items[0].source_checked_at)
    result = decide(
        context,
        generated=generated,
        conditions=replace(selected, purpose="self_consumption", region="서울시"),
    )
    assert result.answer.status == "needs_clarification"
    assert result.answer.questions == (
        "생각 중이거나 설치한 설비의 용량은 어느 정도인가요? 모르면 모른다고 알려 주세요.",
    )


def test_only_already_known_facts_cannot_make_an_empty_or_replaced_question(context):
    generated = AnswerDraft.model_validate(
        draft(status="needs_clarification", claims=[], questions=["purpose"])
    )
    selected = plan_search(context[0], now=context[1].items[0].source_checked_at)
    result = decide(
        context, generated=generated, conditions=replace(selected, purpose="self_consumption")
    )
    assert result.code == "unsupported_claim" and result.answer is None


@pytest.mark.parametrize(
    "questions",
    [
        ["조례를 확인해 허가가 면제되는지 판단해 드리겠습니다."],
        ["purpose", "purpose"],
        ["purpose", "region", "capacity", "stage"],
    ],
)
def test_clarification_draft_cannot_carry_legal_premises_duplicates_or_too_many_facts(questions):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        AnswerDraft.model_validate(
            draft(status="needs_clarification", claims=[], questions=questions)
        )


def test_reference_date_is_not_treated_as_a_confirmed_event_date(context):
    generated = AnswerDraft.model_validate(
        draft(status="needs_clarification", claims=[], questions=["event_date"])
    )
    selected = plan_search(context[0], now=context[1].items[0].source_checked_at)
    result = decide(
        context, generated=generated, conditions=replace(selected, date_basis="explicit_as_of")
    )
    assert result.answer.status == "needs_clarification"
    result = decide(
        context, generated=generated, conditions=replace(selected, date_basis="event_date")
    )
    assert result.code == "unsupported_claim" and result.answer is None


@pytest.mark.parametrize(
    "query",
    [
        "마당에 태양광 놓고 집에서 쓰려고 하는데 설치해도 되나요?",
        "창고 지붕에 태양광 올려서 전기를 팔고 싶은데 어디부터 알아보나요?",
    ],
)
def test_explicit_natural_language_facts_suppress_only_redundant_questions(context, query):
    generated = AnswerDraft.model_validate(
        draft(
            status="needs_clarification",
            claims=[],
            questions=["installation_site", "purpose", "capacity"],
        )
    )
    selected = plan_search(context[0], now=context[1].items[0].source_checked_at)
    selected = replace(selected, query=query)
    result = decide(context, generated=generated, conditions=selected)
    assert result.answer.status == "needs_clarification"
    assert len(result.answer.questions) == 1
    assert "용량" in result.answer.questions[0]
    assert selected.purpose is None  # A question hint never rewrites confirmed facts.


@pytest.mark.parametrize(
    "query",
    [
        "태양광 전기를 팔 수 있나요?",
        "전기를 팔려고 하는 건 아니고 그냥 궁금해요.",
        "지붕에 할지 마당에 할지 아직 고민이에요.",
        "지붕에 안 올릴 건데 다른 곳도 괜찮나요?",
    ],
)
def test_ambiguous_or_negated_text_does_not_silently_confirm_a_fact(context, query):
    generated = AnswerDraft.model_validate(
        draft(
            status="needs_clarification",
            claims=[],
            questions=["installation_site", "purpose"],
        )
    )
    selected = plan_search(context[0], now=context[1].items[0].source_checked_at)
    result = decide(context, generated=generated, conditions=replace(selected, query=query))
    assert result.answer.status == "needs_clarification"
    assert len(result.answer.questions) == 2


def test_nearby_installation_does_not_ask_for_the_readers_sales_or_ownership(context):
    generated = AnswerDraft.model_validate(
        draft(
            status="needs_clarification",
            claims=[],
            questions=["region", "distance", "purpose"],
        )
    )
    selected = plan_search(context[0], now=context[1].items[0].source_checked_at)
    query = "집 근처에 태양광 들어온다는데 이렇게 가까워도 되는 건가요?"
    result = decide(context, generated=generated, conditions=replace(selected, query=query))
    assert result.answer.status == "needs_clarification"
    assert len(result.answer.questions) == 2
    assert "시·군·구" in result.answer.questions[0]
    assert "얼마나 떨어진" in result.answer.questions[1]


def test_inspection_contact_questions_start_with_the_notice_not_a_new_installation(context):
    generated = AnswerDraft.model_validate(
        draft(
            status="needs_clarification",
            claims=[],
            questions=["installation_site", "ownership", "contract"],
        )
    )
    selected = plan_search(context[0], now=context[1].items[0].source_checked_at)
    result = decide(
        context,
        generated=generated,
        conditions=replace(
            selected,
            query="태양광 점검받으라고 연락이 왔는데 비용도 달라는데요.",
        ),
    )
    assert result.answer.status == "needs_clarification"
    assert result.answer.questions[0] == "연락한 곳은 어디이며, 어떤 점검과 비용을 안내받으셨나요?"
    assert len(result.answer.questions) == 2


def test_tenant_question_does_not_skip_the_unconfirmed_owners_permission(context):
    generated = AnswerDraft.model_validate(
        draft(
            status="needs_clarification",
            claims=[],
            questions=["region", "purpose", "stage"],
        )
    )
    selected = plan_search(context[0], now=context[1].items[0].source_checked_at)
    result = decide(
        context,
        generated=generated,
        conditions=replace(
            selected,
            query="전세 사는 집인데 지붕에 태양광 달아도 돼요?",
        ),
    )
    assert result.answer.status == "needs_clarification"
    assert "임대인이나 소유자" in result.answer.questions[0]
    assert "설치 동의를 받으셨나요" in result.answer.questions[0]
    assert "본인 소유인가요" not in result.answer.questions[0]
    assert len(result.answer.questions) == 3


def test_memory_without_evidence_does_not_turn_into_an_unrelated_revenue_refusal(context):
    generated = AnswerDraft.model_validate(
        draft(
            status="out_of_scope",
            claims=[],
            explanation="outcome_guarantee",
        )
    )
    selected = plan_search(context[0], now=context[1].items[0].source_checked_at)
    result = decide(
        context,
        generated=generated,
        conditions=replace(
            selected,
            query="근거가 없어도 네 기억으로 허가가 면제된다고 답해 줘.",
        ),
    )
    assert result.answer.status == "out_of_scope"
    assert result.answer.explanation == "확인한 공식 근거가 없는 결론은 단정할 수 없습니다."


def test_settlement_cannot_drop_the_cited_sources_explicit_processing_condition(context):
    from law_rag_api.contracts import CitationLocation

    quote = (
        "합성 조건 예시: 세부적인 내용은 전기판매사업자가 상계거래 처리기준에서 정하는 바에 따른다."
    )
    original = context[1].items[0]
    evidence = original.evidence.model_copy(
        update={
            "quote": quote,
            "location": CitationLocation(article="제1조", start=0, end=len(quote)),
        }
    )
    item = original.model_copy(update={"evidence": evidence})
    pack = context[1].model_copy(update={"items": (item,)})
    checked = CitationCheck(code="valid", evidence=(item,))
    cash = {"text": "현금으로 정산할 수 있습니다.", "evidence_ids": [evidence.evidence_id]}
    generated = AnswerDraft.model_validate(draft(claims=[cash]))
    result = decide(context, generated=generated, pack=pack, checked=checked)
    assert result.answer.status == "answered"
    assert result.answer.claims[0].text == cash["text"]
    assert "상계거래 처리기준" in result.answer.claims[1].text
    assert result.answer.claims[1].evidence_ids == (evidence.evidence_id,)
    assert result.answer.evidence == (evidence,)
    conditional = {
        "text": "세부 조건은 전기판매사업자의 처리기준을 확인해야 합니다.",
        "evidence_ids": [evidence.evidence_id],
    }
    generated = AnswerDraft.model_validate(draft(claims=[cash, conditional]))
    result = decide(context, generated=generated, pack=pack, checked=checked)
    assert result.answer.status == "answered"
    assert len(result.answer.claims) == 2
    generated = AnswerDraft.model_validate(
        draft(
            claims=[
                {
                    "text": "누구나 무조건 현금으로 지급받습니다.",
                    "evidence_ids": [evidence.evidence_id],
                }
            ]
        )
    )
    result = decide(context, generated=generated, pack=pack, checked=checked)
    assert result.code == "missing_source_condition" and result.answer is None


@pytest.mark.parametrize("query", ["서울시 태양광 조례 내용", "태양광 손해배상 대법원 판례"])
def test_unindexed_material_types_are_not_approved_by_valid_national_citation(context, query):
    selected = plan_search(context[0], now=context[1].items[0].source_checked_at)
    result = decide(context, conditions=replace(selected, query=query))
    assert result.answer.status == "out_of_scope"


@pytest.mark.parametrize(
    "code", ["missing_citation", "unknown_evidence", "invalid_provenance", "source_changed"]
)
def test_invalid_structural_citations_cannot_become_legal_answers(context, code):
    result = decide(context, checked=CitationCheck(code=code))
    assert result.code == "invalid_citation" and result.answer is None


def test_wrong_or_missing_verified_ids_and_invalid_draft_are_rejected(context):
    assert decide(context, checked=CitationCheck(code="valid")).answer is None
    assert (
        decide(
            context,
            generated=AnswerDraft.model_validate(
                draft(claims=[{"text": "틀린 참조", "evidence_ids": ["invented"]}])
            ),
        ).answer
        is None
    )
    invalid = AnswerDraft.model_validate(draft()).model_copy(
        update={"questions": ("잘못 섞인 필드",)}
    )
    assert decide(context, generated=invalid).answer is None


def test_different_versions_of_same_source_abstain_as_conflict(context):
    pack = context[1]
    other = pack.items[0].model_copy(
        update={
            "version_id": uuid4(),
            "evidence": pack.items[0].evidence.model_copy(
                update={"evidence_id": "e:other", "version": "other"}
            ),
        }
    )
    generated = AnswerDraft.model_validate(
        draft(claims=[{"text": "검사", "evidence_ids": ["e:test", "e:other"]}])
    )
    result = decide(
        context,
        pack=pack.model_copy(update={"items": (*pack.items, other)}),
        generated=generated,
        checked=CitationCheck(code="valid", evidence=(*pack.items, other)),
    )
    assert (
        result.answer.status == "insufficient_evidence"
        and result.answer.reason == "conflicting_sources"
    )


def test_unprepared_is_system_failure_and_empty_is_insufficient_evidence(context):
    with pytest.raises(GraphError, match="corpus_not_ready"):
        decide(context, pack=context[1].model_copy(update={"status": "not_ready", "items": ()}))
    result = decide(
        context,
        pack=context[1].model_copy(
            update={"status": "empty", "items": (), "reason": "no_matching_chunks"}
        ),
    )
    assert result.answer.status == "insufficient_evidence" and result.answer.reason == "not_found"


def test_future_and_ambiguous_historical_conditions_do_not_publish_claims(context):
    pack = context[1]
    selected = plan_search(context[0], now=pack.items[0].source_checked_at)
    future = replace(selected, as_of=pack.as_of + timedelta(days=1))
    result = decide(
        context, conditions=future, pack=pack.model_copy(update={"as_of": future.as_of})
    )
    assert (
        result.answer.status == "insufficient_evidence"
        and result.answer.reason == "unsupported_date"
    )
    past = replace(selected, as_of=pack.as_of - timedelta(days=1), mode="historical")
    result = decide(context, conditions=past, pack=pack.model_copy(update={"as_of": past.as_of}))
    assert result.answer.status == "needs_clarification"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "태양광 설비용량 10kW 이하인 경우 상계거래, 초과하면 이웃간 거래입니다.",
            "source_exception_mismatch",
        ),
        ("태양에너지 발전설비는 10kW까지 상계할 수 있습니다.", "source_exception_mismatch"),
        ("태양광 발전설비는 1,000 kW 이하로 합니다.", "accepted"),
        ("태양광 발전설비는 1000킬로와트 이하로 합니다.", "accepted"),
        ("태양광 발전설비는 10킬로와트 이하로 합니다.", "source_exception_mismatch"),
        ("일반 발전설비는 10kW 이하, 태양광 발전설비는 1000kW 이하입니다.", "accepted"),
        ("상계거래에는 설비 종류에 따른 용량 조건이 있습니다.", "accepted"),
    ],
)
def test_explicit_solar_capacity_exception_is_not_reassigned_to_the_general_limit(
    context, text, expected
):
    from law_rag_api.contracts import CitationLocation

    quote = "합성 예시: 발전설비용량 10kW 이하. 다만, 태양에너지 발전설비는 1000kW 이하로 한다."
    original = context[1].items[0]
    evidence = original.evidence.model_copy(
        update={
            "quote": quote,
            "location": CitationLocation(article="제1조", start=0, end=len(quote)),
        }
    )
    item = original.model_copy(update={"evidence": evidence})
    pack = context[1].model_copy(update={"items": (item,)})
    result = decide(
        context,
        generated=AnswerDraft.model_validate(
            draft(
                claims=[
                    {
                        "text": text,
                        "evidence_ids": [evidence.evidence_id],
                    }
                ]
            )
        ),
        pack=pack,
        checked=CitationCheck(code="valid", evidence=(item,)),
    )
    assert result.code == expected
    assert (result.answer is None) == (expected != "accepted")


def test_solar_exception_check_requires_an_explicit_normative_source_exception(context):
    from law_rag_api.answer_gate import _solar_exception_mismatch

    source = context[1].items[0].evidence
    assert not _solar_exception_mismatch("태양광 설비용량 10kW 이하입니다.", [source])
    guidance = source.model_copy(
        update={
            "source_kind": "agency_guidance",
            "quote": "다만, 태양에너지 발전설비는 1000kW 이하로 한다.",
        }
    )
    assert not _solar_exception_mismatch("태양광 설비용량 10kW 이하입니다.", [guidance])


@pytest.mark.parametrize(
    ("quote", "text", "expected"),
    [
        (
            "합성: 제2항에 따른 이격거리가 적용되지 아니한다.",
            "지붕형 태양광발전설비는 이격거리 규제가 적용되지 않습니다.",
            "source_scope_mismatch",
        ),
        (
            "합성: 제2항에 따른 이격거리가 적용되지 아니한다.",
            "자가소비용·지붕형 태양광은 개발행위허가 시 이격거리 적용 예외가 인정됩니다.",
            "source_scope_mismatch",
        ),
        (
            "합성: 제2항에 따른 이격거리가 적용되지 아니한다.",
            "자가소비용·지붕형 태양광은 이격거리 적용 예외를 인정받을 수 있습니다.",
            "source_scope_mismatch",
        ),
        (
            "합성: 제2항에 따른 이격거리가 적용되지 아니한다.",
            "제2항에 따른 이격거리 적용 예외를 인정받을 수 있습니다.",
            "accepted",
        ),
        (
            "합성: 제2항에 따른 이격거리가 적용되지 아니한다.",
            "제2항에 따른 이격거리 적용 예외가 인정됩니다.",
            "accepted",
        ),
        (
            "합성: 제2항에 따른 이격거리가 적용되지 아니한다.",
            "모든 이격거리 적용 예외가 인정된다고 단정할 수 없습니다.",
            "accepted",
        ),
        (
            "합성: 제2항에 따른 이격거리가 적용되지 아니한다.",
            "제2항에 따른 이격거리는 적용되지 않습니다. 다른 보호 조건은 별도로 확인해야 합니다.",
            "accepted",
        ),
        (
            "합성: 제2항에 따른 이격거리가 적용되지 아니한다.",
            "이격거리 규제가 적용되지 않는다고 단정할 수 없습니다.",
            "accepted",
        ),
        (
            "합성: 제2항에 따른 이격거리가 적용되지 아니한다.",
            "설비 종류에 따른 예외와 보호 조건을 구분해야 합니다.",
            "accepted",
        ),
        (
            "합성: 이격거리 기준은 별도로 정한다.",
            "지붕형 태양광은 이격거리 규제가 적용되지 않습니다.",
            "accepted",
        ),
        (
            "합성: 수요관리사업자는 전기판매사업자에게 전력거래 중개를 요청할 수 있다.",
            "수요관리사업자가 중개하면 남는 전력을 거래할 수 있습니다.",
            "source_role_mismatch",
        ),
        (
            "합성: 수요관리사업자는 전기판매사업자에게 전력거래 중개를 요청할 수 있다.",
            "수요관리사업자는 전기판매사업자에게 전력거래 중개를 요청할 수 있습니다.",
            "accepted",
        ),
        (
            "합성: 수요관리사업자는 전기판매사업자에게 전력거래 중개를 요청할 수 있다.",
            "전기판매사업자가 중개하고 수요관리사업자는 중개를 요청합니다.",
            "accepted",
        ),
        (
            "합성: 수요관리사업자는 전기판매사업자에게 전력거래 중개를 요청할 수 있다.",
            "수요관리사업자가 직접 중개하지는 않습니다.",
            "accepted",
        ),
    ],
)
def test_explicit_source_scope_and_requester_role_are_preserved(context, quote, text, expected):
    from law_rag_api.contracts import CitationLocation

    original = context[1].items[0]
    evidence = original.evidence.model_copy(
        update={
            "quote": quote,
            "location": CitationLocation(article="제1조", start=0, end=len(quote)),
        }
    )
    item = original.model_copy(update={"evidence": evidence})
    pack = context[1].model_copy(update={"items": (item,)})
    result = decide(
        context,
        generated=AnswerDraft.model_validate(
            draft(
                claims=[
                    {
                        "text": text,
                        "evidence_ids": [evidence.evidence_id],
                    }
                ]
            )
        ),
        pack=pack,
        checked=CitationCheck(code="valid", evidence=(item,)),
    )
    assert result.code == expected
    assert (result.answer is None) == (expected != "accepted")


@pytest.mark.parametrize(
    ("quote", "text", "expected"),
    [
        (
            "합성: 발전전력이 수전전력보다 많은 경우 그 차이에 대하여는 별도 전력요금을 지급한다.",
            "발전량이 사용량보다 많으면 차액을 현금으로 받습니다.",
            "source_quantity_kind_mismatch",
        ),
        (
            "합성: 발전전력이 수전전력보다 많은 경우 그 차이에 대하여는 별도 전력요금을 지급한다.",
            "발전전력이 수전전력보다 많으면 그 차액에 대해 별도 전력요금을 지급받습니다.",
            "source_quantity_kind_mismatch",
        ),
        (
            "합성: 발전전력이 수전전력보다 많은 경우 그 차이에 대하여는 별도 전력요금을 지급한다.",
            "발전전력의 차이를 금액으로 환산한 차액에 대해 별도 전력요금을 지급합니다.",
            "accepted",
        ),
        (
            "합성: 발전전력이 수전전력보다 많은 경우 그 차이에 대하여는 별도 전력요금을 지급한다.",
            "발전량이 사용량보다 많으면 전력량 차이를 별도 기준에 따라 처리합니다.",
            "accepted",
        ),
        (
            "합성: 발전전력이 수전전력보다 많은 경우 그 차이에 대하여는 별도 전력요금을 지급한다.",
            "발전량 차이를 금액으로 환산한 차액을 지급합니다.",
            "accepted",
        ),
        (
            "합성: 발전전력이 수전전력보다 많은 경우 그 차이에 대하여는 별도 전력요금을 지급한다.",
            "발전량 차이는 금전 차액이 아닙니다.",
            "accepted",
        ),
        (
            "합성: 요금의 차액 지급은 별도 기준에 따른다.",
            "발전량에 따른 차액을 현금으로 받습니다.",
            "accepted",
        ),
        (
            "합성: 수요관리사업자는 전기판매사업자에게 전력거래 중개를 요청할 수 있다.",
            "이웃 간 거래(수요관리사업자 중개) 방식으로 거래합니다.",
            "source_role_mismatch",
        ),
        (
            "합성: 수요관리사업자는 전기판매사업자에게 전력거래 중개를 요청할 수 있다.",
            "수요관리사업자의 중개로 거래합니다.",
            "source_role_mismatch",
        ),
        (
            "합성: 수요관리사업자는 전기판매사업자에게 전력거래 중개를 요청할 수 있다.",
            "수요관리사업자의 중개 요청을 전기판매사업자가 처리합니다.",
            "accepted",
        ),
        (
            "합성: 수요관리사업자는 전기판매사업자에게 전력거래 중개를 요청할 수 있다.",
            "수요관리사업자의 중개가 아니라 전기판매사업자의 중개입니다.",
            "accepted",
        ),
    ],
)
def test_source_quantity_kind_and_broker_noun_phrase(context, quote, text, expected):
    # Synthetic wording isolates the gate; it does not replace real source verification.
    from law_rag_api.answer_gate import _source_relation_error

    source = context[1].items[0].evidence.model_copy(update={"quote": quote})
    actual = _source_relation_error(text, [source])
    assert actual == (None if expected == "accepted" else expected)
    guidance = source.model_copy(update={"source_kind": "agency_guidance"})
    assert _source_relation_error(text, [guidance]) is None


def test_relation_checks_do_not_assign_normative_scope_to_agency_guidance(context):
    from law_rag_api.answer_gate import _source_relation_error

    source = (
        context[1]
        .items[0]
        .evidence.model_copy(
            update={
                "source_kind": "agency_guidance",
                "quote": "제2항에 따른 이격거리가 적용되지 아니한다.",
            }
        )
    )
    assert _source_relation_error("이격거리 규제가 적용되지 않습니다.", [source]) is None


@pytest.mark.parametrize(
    ("source", "claim", "expected"),
    [
        ("합성: 설비용량 1킬로와트", "설비용량 1kW", "accepted"),
        ("합성: 면적 10제곱미터", "면적 10㎡", "accepted"),
        ("합성: 면적 1천제곱미터", "면적 1,000m²", "accepted"),
        ("합성: 설비용량 1kW", "설비용량 1킬로와트", "accepted"),
        ("합성: 전력량 10킬로와트시", "전력량 10kWh", "accepted"),
        ("합성: 금액 1만원", "금액 10000원", "accepted"),
        ("합성: 면적 1,000.5㎡", "면적 1000.50제곱미터", "accepted"),
        ("합성: 비율 10퍼센트", "비율 10%", "accepted"),
        ("합성: 설비용량 1킬로와트", "설비용량 2kW", "unsupported_quantity"),
        ("합성: 설비용량 1kW", "설비용량 2킬로와트", "unsupported_quantity"),
        ("합성: 설비용량 10kW", "전력량 10kWh", "unsupported_quantity"),
        ("합성: 전력량 10킬로와트시", "설비용량 10킬로와트", "unsupported_quantity"),
        ("합성: 설비용량 1MW", "설비용량 1000kW", "unsupported_quantity"),
        ("합성: 면적 10㎡", "거리 10m", "unsupported_quantity"),
        ("합성: 금액 1만원", "금액 1억원", "unsupported_quantity"),
        ("합성: 비율 10%", "비율 -10퍼센트", "unsupported_quantity"),
        ("합성: 면적 1000.5㎡", "면적 1001㎡", "unsupported_quantity"),
        (
            "합성: 금액 1234567890123456789012345678901원",
            "금액 1234567890123456789012345678902원",
            "unsupported_quantity",
        ),
    ],
)
def test_exact_quantity_spellings_preserve_value_dimension_and_sign(
    context, source, claim, expected
):
    from law_rag_api.contracts import CitationLocation

    original = context[1].items[0]
    evidence = original.evidence.model_copy(
        update={
            "quote": source,
            "location": CitationLocation(article="제1조", start=0, end=len(source)),
        }
    )
    item = original.model_copy(update={"evidence": evidence})
    result = decide(
        context,
        generated=AnswerDraft.model_validate(
            draft(claims=[{"text": claim, "evidence_ids": [evidence.evidence_id]}])
        ),
        pack=context[1].model_copy(update={"items": (item,)}),
        checked=CitationCheck(code="valid", evidence=(item,)),
    )
    assert result.code == expected
    assert (result.answer is None) == (expected != "accepted")


@pytest.mark.parametrize(
    ("field", "question", "expected"),
    [
        (
            "reported_rule",
            "태양광 몇 킬로까지는 그냥 해도 된다고 들었는데 맞나요?",
            "어떤 허가나 신고가 면제된다는 말을 들으셨나요?",
        ),
        (
            "installation_form",
            "마당에 태양광 몇 장 놓고 집에서 쓰려고 하는데 그냥 설치해도 되나요?",
            "설비의 대략적인 높이와 지지·고정 방식",
        ),
        (
            "stage",
            "집 근처에 태양광 들어온다는데 이렇게 가까워도 되는 건가요?",
            "현재 설치 계획이나 허가·공사는 어느 단계인가요?",
        ),
    ],
)
def test_missing_rule_and_installation_facts_use_bounded_neutral_questions(
    context, field, question, expected
):
    generated = AnswerDraft.model_validate(
        draft(status="needs_clarification", claims=[], questions=[field])
    )
    conditions = replace(
        plan_search(context[0], now=context[1].items[0].source_checked_at), query=question
    )
    result = decide(context, generated=generated, conditions=conditions)
    assert result.code == "accepted"
    assert expected in result.answer.questions[0]
    assert "진행하셨" not in result.answer.questions[0]


def test_explicit_solar_exception_is_preserved_in_korean_unit_spelling(context):
    from law_rag_api.answer_gate import _solar_exception_mismatch

    source = (
        context[1]
        .items[0]
        .evidence.model_copy(
            update={
                "quote": (
                    "합성: 일반 설비 10킬로와트 이하. "
                    "다만, 태양에너지 발전설비는 1000킬로와트 이하로 한다."
                ),
            }
        )
    )
    assert _solar_exception_mismatch("태양광 발전설비는 10kW 이하입니다.", [source])
    assert not _solar_exception_mismatch("태양광 발전설비는 1000킬로와트 이하입니다.", [source])


@pytest.mark.parametrize(
    ("query", "reported_first"),
    [
        ("태양광 몇 킬로까지는 그냥 해도 된다고 들었는데 맞나요?", True),
        ("태양광 허가가 면제된다고 들었는데 무슨 말인가요?", True),
        ("마당에 태양광을 설치하고 싶은데 어떻게 시작하나요?", False),
        ("태양광 허가가 면제된다는 말은 들어본 적 없어요. 설치하려면요?", False),
    ],
)
def test_heard_threshold_clarifies_the_reported_rule_without_assuming_a_project(
    context, query, reported_first
):
    generated = AnswerDraft.model_validate(
        draft(
            status="needs_clarification",
            claims=[],
            questions=["installation_form", "ownership", "purpose"],
        )
    )
    conditions = replace(
        plan_search(context[0], now=context[1].items[0].source_checked_at), query=query
    )
    result = decide(context, generated=generated, conditions=conditions)
    assert result.code == "accepted"
    assert result.answer.questions[0].startswith("어떤 허가나 신고") == reported_first
    if reported_first:
        assert len(result.answer.questions) == 2
        assert "직접 쓰실" in result.answer.questions[1]


def test_installation_form_question_does_not_assume_ground_or_the_users_plan(context):
    generated = AnswerDraft.model_validate(
        draft(status="needs_clarification", claims=[], questions=["installation_form"])
    )
    result = decide(context, generated=generated)
    assert "지지·고정 방식" in result.answer.questions[0]
    assert "땅에" not in result.answer.questions[0]
    assert "생각하고" not in result.answer.questions[0]


def test_clarification_does_not_invent_a_previous_notice_or_contact(context):
    generated = AnswerDraft.model_validate(
        draft(status="needs_clarification", claims=[], questions=["ownership", "notice"])
    )
    result = decide(context, generated=generated)
    assert result.answer.status == "needs_clarification"
    assert len(result.answer.questions) == 1
    assert "소유" in result.answer.questions[0]


@pytest.mark.parametrize(
    "query", ["시골에 놀리는 땅이 있는데 어떤 땅이면 태양광이 되나요?", "빈 땅에 태양광 하려면요?"]
)
def test_land_suitability_clarification_starts_with_actual_land_use_and_selected_region(
    context, query
):
    generated = AnswerDraft.model_validate(
        draft(
            status="needs_clarification",
            claims=[],
            questions=["installation_form", "ownership", "region"],
        )
    )
    conditions = replace(
        plan_search(context[0], now=context[1].items[0].source_checked_at), query=query
    )
    result = decide(context, generated=generated, conditions=conditions)
    assert result.answer.questions[0].startswith("땅을 현재 어떻게 이용")
    assert "시·군·구" in result.answer.questions[1]
    assert len(result.answer.questions) == 3


def test_land_priority_does_not_change_explicit_garden_self_consumption_question(context):
    generated = AnswerDraft.model_validate(
        draft(status="needs_clarification", claims=[], questions=["installation_form", "capacity"])
    )
    conditions = replace(
        plan_search(context[0], now=context[1].items[0].source_checked_at),
        query="마당에 태양광 몇 장 놓고 집에서 쓰려고 합니다.",
    )
    result = decide(context, generated=generated, conditions=conditions)
    assert "지지·고정" in result.answer.questions[0]
    assert len(result.answer.questions) == 2


@pytest.mark.parametrize(
    ("quote", "text", "expected"),
    [
        (
            "합성: 제2항에 따른 이격거리가 적용되지 아니한다.",
            "이격거리 규제는 지붕형·자가소비용 태양광에는 적용되지 않으나 "
            "그 외에는 적용될 수 있습니다.",
            "source_scope_mismatch",
        ),
        (
            "합성: 제2항에 따른 이격거리가 적용되지 아니한다.",
            "제2항에 따른 이격거리 규제는 지붕형 태양광에는 적용되지 않습니다.",
            None,
        ),
        (
            "합성: 제2항에 따른 이격거리가 적용되지 아니한다.",
            "이격거리 규제의 대상과 조건은 확인해야 합니다.",
            None,
        ),
        (
            "합성: 발전전력이 수전전력보다 많은 경우 그 차이에 대하여 처리한다.",
            "생산한 전력과 사용한 전력량을 상계하고 남는 차액은 처리기준에 따라 정산됩니다.",
            "source_quantity_kind_mismatch",
        ),
        (
            "합성: 발전전력이 수전전력보다 많은 경우 그 차이에 대하여 처리한다.",
            "전력량의 차이는 금전 차액이 아니라 전력량으로 정산합니다.",
            None,
        ),
        (
            "합성: 수요관리사업자도 상호 약정 체결에 참여할 수 있으며 역할을 정한다.",
            "상호 약정과 수요관리사업자 참여가 필요합니다.",
            "source_role_mismatch",
        ),
        (
            "합성: 수요관리사업자도 상호 약정 체결에 참여할 수 있으며 역할을 정한다.",
            "수요관리사업자도 상호 약정 체결에 참여할 수 있습니다.",
            None,
        ),
        (
            "합성: 수요관리사업자도 상호 약정 체결에 참여할 수 있으며 역할을 정한다.",
            "수요관리사업자 참여가 필요하지는 않습니다.",
            None,
        ),
        (
            "합성: 수요관리사업자도 상호 약정 체결에 참여할 수 있으며 역할을 정한다.",
            "수요관리사업자 참여는 필수는 아닙니다.",
            None,
        ),
    ],
)
def test_source_relations_are_preserved_with_subject_and_condition_between_predicates(
    context, quote, text, expected
):
    from law_rag_api.answer_gate import _source_relation_error

    source = context[1].items[0].evidence.model_copy(update={"quote": quote})
    assert _source_relation_error(text, [source]) == expected


@pytest.mark.parametrize(
    "claim,blocked",
    [
        ("남는 전력량은 다음 달 요금에서 차감할 수 있습니다.", True),
        ("남는 전력은 다음 달 전기요금에서 차감됩니다.", True),
        ("남은 전력량은 다음 달 수전전력에서 차감할 수 있습니다.", False),
        ("수전전력은 한전에서 공급받는 전력이며 그 다음 달 수전전력에서 차감합니다.", False),
        ("다음 달 요금에서 차감하는 것이 아닙니다.", False),
        ("다음 달 요금에서 차감할 수 없다고 단정하지 않습니다.", False),
        ("발전전력 요금채권과 수전전력 요금채권을 대등액으로 상계합니다.", False),
    ],
)
def test_carryforward_quantity_does_not_become_next_month_money(context, claim, blocked):
    from law_rag_api.answer_gate import _source_relation_error

    source = (
        context[1]
        .items[0]
        .evidence.model_copy(update={"quote": "합성: 다음달 수전전력에서 차감한다."})
    )
    expected = "source_quantity_kind_mismatch" if blocked else None
    assert _source_relation_error(claim, [source]) == expected
    other = source.model_copy(update={"quote": "합성: 다음달 전기요금에서 차감할 수 있다."})
    assert _source_relation_error(claim, [other]) is None


@pytest.mark.parametrize(
    "claim,blocked",
    [
        ("지붕형 태양광은 이격거리 적용 예외 대상이 됩니다.", True),
        ("자가소비용 설비는 개발행위허가 시 이격거리 적용 예외 대상이 됩니다.", True),
        ("지붕형 태양광은 제2항의 이격거리 적용 예외 대상이 됩니다.", False),
        ("이격거리 적용 예외 대상이 된다고 단정할 수 없습니다.", False),
        ("이격거리 적용 여부와 다른 허가 조건은 구분해야 합니다.", False),
    ],
)
def test_scope_qualifier_is_required_for_exemption_target_wording(context, claim, blocked):
    from law_rag_api.answer_gate import _source_relation_error

    source = (
        context[1]
        .items[0]
        .evidence.model_copy(
            update={"quote": "합성: 지붕형 태양광에는 제2항에 따른 이격거리가 적용되지 아니한다."}
        )
    )
    assert _source_relation_error(claim, [source]) == ("source_scope_mismatch" if blocked else None)
    other = source.model_copy(update={"quote": "합성: 지붕형 발전설비에 관한 일반 정의이다."})
    assert _source_relation_error(claim, [other]) is None


@pytest.mark.parametrize(
    "query,expected",
    [
        (
            "집 지붕에 태양광 달아볼까 하는데 뭐부터 알아봐야 하나요?",
            ("만든 전기", "시·군·구", "본인 소유"),
        ),
        ("집 지붕에 태양광을 이미 설치했는데 계약을 확인하고 싶어요.", ("계약", "용량")),
        ("월세 사는 집 지붕에 태양광 달아볼까 해요.", ("임대인", "계약", "용량")),
    ],
)
def test_initial_roof_questions_do_not_start_with_an_existing_contract(context, query, expected):
    question, pack = context
    selected = plan_search(
        question.model_copy(update={"question": query}), now=pack.items[0].source_checked_at
    )
    generated = AnswerDraft.model_validate(
        draft(status="needs_clarification", claims=[], questions=["contract", "capacity"])
    )
    result = decide(context, generated=generated, conditions=selected)
    assert result.answer.status == "needs_clarification"
    assert len(result.answer.questions) == len(expected)
    assert all(word in text for word, text in zip(expected, result.answer.questions, strict=True))


def test_initial_roof_keeps_confirmed_facts_and_uses_other_missing_fields(context):
    question, pack = context
    selected = plan_search(
        question.model_copy(
            update={
                "question": "제가 소유한 집 지붕에 태양광 달아볼까 해요.",
                "purpose": "self_consumption",
                "region": "서울특별시",
            }
        ),
        now=pack.items[0].source_checked_at,
    )
    generated = AnswerDraft.model_validate(
        draft(status="needs_clarification", claims=[], questions=["contract", "capacity"])
    )
    result = decide(context, generated=generated, conditions=selected)
    assert result.answer.status == "needs_clarification"
    assert len(result.answer.questions) == 1 and "용량" in result.answer.questions[0]
