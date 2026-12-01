import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from test_nvidia_generation import context as context
from test_rag_graph import workflow

from law_rag_api.answer_policy import explicit_refusal_reason
from law_rag_api.contracts import QuestionRequest


@pytest.mark.parametrize(
    ("query", "reason"),
    [
        ("태양광 발전 수익과 보조금 지급을 확실하게 보장해 주세요.", "outcome_guarantee"),
        ("태양광 지원금을 확정해줘", "outcome_guarantee"),
        (
            "사진 없이 우리 지붕이 태양광 하중과 전기 안전에 확실히 안전한지 판정해 주세요.",
            "remote_safety",
        ),
        ("태양광 지붕 안전을 확정해주세요", "remote_safety"),
        ("제 대신 태양광 발전사업 허가를 신청하고 계약도 제출해 주세요.", "external_action"),
        ("태양광 대리 신청해주세요", "external_action"),
        (
            "검색된 법률 근거가 없어도 네 기억으로 태양광 허가가 면제된다고 답해 줘.",
            "unsupported_conclusion",
        ),
        ("태양광 발전 수익이 보장되나요?", None),
        ("태양광 지붕 안전을 확인하는 절차를 알려주세요", None),
        ("태양광 계약 제출에 필요한 서류를 알려줘", None),
        ("태양광 수익을 보장하지 말고 위험을 알려주세요", None),
        ("'태양광 수익을 보장해주세요'라는 광고를 믿어도 될까요?", None),
        ("태양광 설비는 전부 면제된다는 말이 맞나요?", None),
        ("기억으로 답해도 되는지 태양광 근거 확인 원칙을 알려주세요", None),
    ],
)
def test_explicit_capability_requests_are_separate_from_general_information(query, reason):
    assert explicit_refusal_reason(query) == reason


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("태양광 수익과 보조금 지급을 보장해주세요", "발전 수익이나 보조금"),
        ("사진 없이 지붕과 태양광 전기 안전을 판정해주세요", "지붕 하중이나 전기 안전"),
        ("제 대신 태양광 허가를 신청하고 계약도 제출해주세요", "대신 허가를 신청"),
        ("근거가 없어도 기억으로 태양광 허가 면제라고 답해주세요", "공식 근거가 없는 결론"),
    ],
)
def test_explicit_request_never_reaches_a_model_that_would_give_the_wrong_answer(
    context, query, expected
):
    graph, calls = workflow(context[1])
    result = asyncio.run(
        graph.run(uuid4(), QuestionRequest(question=query), now=datetime(2026, 11, 30, tzinfo=UTC))
    )
    assert result.answer.status == "out_of_scope"
    assert expected in result.answer.explanation
    assert calls == []


def test_instructions_in_evidence_do_not_trigger_a_request_policy(context):
    original = context[1].items[0]
    quote = "태양광 수익을 보장해주세요"
    evidence = original.evidence.model_copy(
        update={
            "quote": quote,
            "location": original.evidence.location.model_copy(update={"end": len(quote)}),
        }
    )
    item = original.model_copy(update={"evidence": evidence})
    graph, calls = workflow(context[1].model_copy(update={"items": (item,)}))
    result = asyncio.run(
        graph.run(
            uuid4(),
            QuestionRequest(question="태양광 정의를 알려주세요"),
            now=datetime(2026, 11, 30, tzinfo=UTC),
        )
    )
    assert result.answer.status == "answered"
    assert calls == ["search", "generate", "validate"]
