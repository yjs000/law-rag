from uuid import uuid4

import pytest
from test_context_selection import memory, record, selection

from law_rag_api.context_budget import ContextPacket, HistoryPage, budget_context, packet_bytes
from law_rag_api.context_selection import SelectedUtterance
from law_rag_api.contracts import QuestionRequest


def selected(question="태양광 사업 허가", *, previous=None, facts=None):
    conversation = uuid4()
    history = [record(conversation, i + 1, text) for i, text in enumerate(previous or [])]
    current = record(conversation, len(history) + 1, question)
    memories = [memory(history[0], key, value) for key, value in (facts or {}).items()]
    return (
        QuestionRequest(question=question),
        selection(
            conversation, current, history, memories, {r.original.message_id: r for r in history}
        ),
        history,
    )


def test_exact_json_byte_boundary_with_korean_and_emoji_keeps_input():
    question, context, _ = selected("태양광 🌞 한글 설치 " * 70)
    size = packet_bytes(ContextPacket(current_question=question, facts=[], utterances=[]))
    assert size > len(question.question)
    accepted = budget_context(question, context, max_bytes=size)
    assert accepted.status == "ready" and accepted.utf8_bytes == size
    assert accepted.current_codepoints == len(question.question)
    rejected = budget_context(question, context, max_bytes=size - 1)
    assert rejected.reason == "current_input_too_large" and rejected.packet is None
    assert accepted.packet.current_question.question == question.question
    assert rejected.measurement == "utf8_json_bytes_not_tokens"


def test_fact_overflow_never_exposes_partial_complete_packet_or_marks_fact_absent():
    question, context, _ = selected(previous=["서울이라고 확인"], facts={"region": "서울"})
    minimum = packet_bytes(
        ContextPacket(current_question=question, facts=context.facts, utterances=[])
    )
    exact = budget_context(question, context, max_bytes=minimum)
    assert exact.status == "ready" and len(exact.packet.facts) == 1
    exceeded = budget_context(question, context, max_bytes=minimum - 1)
    assert exceeded.reason == "fact_budget_exceeded" and exceeded.packet is None
    assert exceeded.excluded[0].record_id == context.facts[0].memory_id
    assert exceeded.excluded[0].version == context.facts[0].version
    assert "region" not in exceeded.not_confirmed_fact_keys
    assert "capacity" in exceeded.not_confirmed_fact_keys


def test_optional_utterance_excluded_as_a_whole_and_ellipsis_requires_confirmation():
    question, context, history = selected(previous=["이전 질문🌞" * 100])
    minimum = packet_bytes(ContextPacket(current_question=question, facts=[], utterances=[]))
    result = budget_context(question, context, max_bytes=minimum)
    assert result.status == "ready" and result.packet.utterances == []
    assert result.excluded[0].record_id == history[0].original.message_id
    assert context.utterances[0].question.question == "이전 질문🌞" * 100
    ellipsis = QuestionRequest(question="그럼 허가는요?")
    minimum = packet_bytes(ContextPacket(current_question=ellipsis, facts=[], utterances=[]))
    result = budget_context(ellipsis, context, max_bytes=minimum)
    assert result.reason == "antecedent_too_large" and result.packet is None


def test_first_question_reference_requests_one_bounded_older_page_then_recovers():
    question, context, history = selected(
        "처음 질문과 같은 조건이면요?", previous=[f"질문{i}" for i in range(7)]
    )
    assert len(context.utterances) == 4 and context.history_has_more
    waiting = budget_context(question, context)
    assert waiting.status == "additional_history_required"
    assert waiting.next_before_ordinal == 4
    older = HistoryPage(
        conversation_id=context.conversation_id,
        through_ordinal=context.through_ordinal,
        items=[
            SelectedUtterance(
                message_id=r.original.message_id,
                ordinal=r.ordinal,
                question=QuestionRequest.model_validate(r.original.payload),
            )
            for r in history[:3]
        ],
        next_before_ordinal=None,
        status="ready",
    )
    result = budget_context(question, context, older=older)
    assert result.status == "ready" and len(result.packet.utterances) == 7
    assert result.packet.utterances[0].message_id == history[0].original.message_id
    incomplete = older.model_copy(update={"next_before_ordinal": 1})
    assert budget_context(question, context, older=incomplete).reason == "missing_antecedent"
    foreign = older.model_copy(update={"conversation_id": uuid4()})
    with pytest.raises(ValueError, match="context_history_scope"):
        budget_context(question, context, older=foreign)


def test_absence_prior_topic_exclusion_ambiguity_and_source_limit_are_distinct():
    question, context, _ = selected()
    result = budget_context(question, context)
    assert result.status == "ready" and "region" in result.not_confirmed_fact_keys
    excluded = context.model_copy(update={"excluded_fact_keys": ["region"]})
    result = budget_context(question, excluded)
    assert (
        result.excluded_fact_keys == ["region"] and "region" not in result.not_confirmed_fact_keys
    )
    ambiguous = context.model_copy(
        update={"status": "requires_confirmation", "needs_confirmation": ["region"]}
    )
    result = budget_context(question, ambiguous)
    assert result.reason == "ambiguous_facts" and result.packet is None
    limited = context.model_copy(update={"status": "source_limit"})
    result = budget_context(question, limited)
    assert result.status == "source_limit" and not result.inventory_complete
    assert result.not_confirmed_fact_keys == [] and result.packet is None


@pytest.mark.parametrize("size", [0, 63, 32769, True, 1.5])
def test_invalid_budget_rejected(size):
    question, context, _ = selected()
    with pytest.raises(ValueError):
        budget_context(question, context, max_bytes=size)


def test_fact_priority_is_independent_of_storage_order():
    question, context, _ = selected(
        previous=["같은 설비의 확인"], facts={"region": "서울", "purpose": "self_consumption"}
    )
    purpose = next(f for f in context.facts if f.fact_key == "purpose")
    one_fact = packet_bytes(
        ContextPacket(current_question=question, facts=[purpose], utterances=[])
    )
    result = budget_context(question, context, max_bytes=one_fact)
    assert result.packet is None and result.reason == "fact_budget_exceeded"
    assert [item.fact_key for item in result.excluded] == ["region"]
