from copy import deepcopy
from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from law_rag_api.contracts import QuestionRequest, answer_adapter


@pytest.fixture
def answered() -> dict[str, Any]:
    # Synthetic contract data, not a legal rule or a validated source.
    return {
        "request_id": "00000000-0000-4000-8000-000000000001",
        "as_of": "2026-11-30",
        "status": "answered",
        "claims": [{"text": "계약 검사 예시입니다.", "evidence_ids": ["example:1"]}],
        "evidence": [
            {
                "evidence_id": "example:1",
                "source_id": "example",
                "version": "example-v1",
                "title": "실제 법령이 아닌 계약 검사 예시",
                "source_url": "https://www.law.go.kr/",
                "effective_from": "2026-01-01",
                "location": {"article": "예시", "start": 3, "end": 5},
                "quote": "예시",
            }
        ],
    }


def test_question_preserves_input_and_accepts_explicit_dates() -> None:
    request = QuestionRequest(question="  지붕 태양광 질문  ", event_date=date(2020, 1, 1))
    assert request.question == "  지붕 태양광 질문  "
    assert request.as_of is None
    assert request.event_date == date(2020, 1, 1)
    assert "태양광" not in repr(request)


@pytest.mark.parametrize("question", ["", "   ", "가" * 4001])
def test_question_rejects_blank_and_overlong_input(question: str) -> None:
    with pytest.raises(ValidationError):
        QuestionRequest(question=question)


def test_question_boundary_and_unknown_fields() -> None:
    assert len(QuestionRequest(question="가" * 4000).question) == 4000
    with pytest.raises(ValidationError):
        QuestionRequest.model_validate({"question": "질문", "nvidia_api_key": "private-value"})


def test_answer_round_trip_and_no_quote_in_repr(answered: dict[str, Any]) -> None:
    result = answer_adapter.validate_python(answered)
    assert answer_adapter.validate_json(result.model_dump_json()) == result
    assert "계약 검사" not in repr(result)


@pytest.mark.parametrize(
    "status,fields",
    [
        ("needs_clarification", {"questions": ["사건이 발생한 날짜는 언제인가요?"]}),
        ("insufficient_evidence", {"reason": "not_found"}),
        ("insufficient_evidence", {"reason": "conflicting_sources"}),
        ("insufficient_evidence", {"reason": "unsupported_date"}),
        ("out_of_scope", {"explanation": "지원하는 태양광 법률 질문인지 확인해 주세요."}),
    ],
)
def test_clarification_empty_result_and_abstention_examples(
    status: str, fields: dict[str, Any], answered: dict[str, Any]
) -> None:
    payload = {key: answered[key] for key in ("request_id", "as_of")}
    payload.update(status=status, **fields)
    assert answer_adapter.validate_python(payload).status == status
    payload["claims"] = answered["claims"]
    with pytest.raises(ValidationError):
        answer_adapter.validate_python(payload)


@pytest.mark.parametrize(
    "change",
    [
        "unknown_id",
        "duplicate_id",
        "empty_claims",
        "future",
        "expired",
        "span",
        "reverse_span",
        "secret_url",
        "external_url",
    ],
)
def test_invalid_provenance_is_rejected(answered: dict[str, Any], change: str) -> None:
    payload = deepcopy(answered)
    evidence = payload["evidence"][0]
    match change:
        case "unknown_id":
            payload["claims"][0]["evidence_ids"] = ["missing"]
        case "duplicate_id":
            payload["evidence"].append(deepcopy(evidence))
        case "empty_claims":
            payload["claims"] = []
        case "future":
            evidence["effective_from"] = "2027-01-01"
        case "expired":
            evidence["effective_until"] = "2026-11-29"
        case "span":
            evidence["location"]["end"] = 6
        case "reverse_span":
            evidence["location"]["end"] = 2
        case "secret_url":
            evidence["source_url"] = "https://www.law.go.kr/?OC=private-value"
        case "external_url":
            evidence["source_url"] = "https://example.com/"
    with pytest.raises(ValidationError) as error:
        answer_adapter.validate_python(payload)
    assert "private-value" not in str(error.value)


def test_system_failure_is_not_a_legal_outcome(answered: dict[str, Any]) -> None:
    answered["status"] = "provider_error"
    with pytest.raises(ValidationError):
        answer_adapter.validate_python(answered)
