import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from law_rag_api.law_documents import LawParseError, law_date, parse_law_json

FIXTURE = Path(__file__).parent / "fixtures/official_law_excerpt.json"
COLLECTED = datetime(2026, 11, 30, tzinfo=UTC)


def test_actual_excerpt_preserves_source_and_hierarchy() -> None:
    content = FIXTURE.read_bytes()
    document = parse_law_json(content, collected_at=COLLECTED)
    assert document.raw_source == content
    assert document.collected_at == COLLECTED
    assert isinstance(document.promulgated_on, date)
    assert isinstance(document.effective_from, date)
    assert document.provisions[1].children[0].children[0].kind == "item"
    assert "조문내용" not in repr(document)


def test_singleton_and_plural_articles_have_identical_domain_representation() -> None:
    data = json.loads(FIXTURE.read_bytes())
    article = data["법령"]["조문"]["조문단위"][0]
    data["법령"]["조문"]["조문단위"] = article
    singleton = parse_law_json(json.dumps(data).encode(), collected_at=COLLECTED)
    data["법령"]["조문"]["조문단위"] = [article]
    plural = parse_law_json(json.dumps(data).encode(), collected_at=COLLECTED)
    assert singleton.provisions == plural.provisions


@pytest.mark.parametrize("bad_date", [None, "", "00000000", "20260230", "2026-01-01", 20260101])
def test_invalid_dates_are_not_guessed(bad_date) -> None:
    with pytest.raises(LawParseError, match="invalid_date"):
        law_date(bad_date)


@pytest.mark.parametrize("field", ["법령ID", "법령명_한글", "공포일자", "시행일자"])
def test_missing_required_metadata_is_rejected(field: str) -> None:
    data = json.loads(FIXTURE.read_bytes())
    del data["법령"]["기본정보"][field]
    with pytest.raises(LawParseError):
        parse_law_json(json.dumps(data).encode(), collected_at=COLLECTED)


@pytest.mark.parametrize("bad_body", [b"not json", b"[]", b"{}", '{"법령":{}}'.encode()])
def test_invalid_document_is_not_an_empty_success(bad_body) -> None:
    with pytest.raises(LawParseError):
        parse_law_json(bad_body, collected_at=COLLECTED)


def test_collection_time_needs_explicit_timezone() -> None:
    with pytest.raises(LawParseError, match="timezone"):
        parse_law_json(FIXTURE.read_bytes(), collected_at=datetime(2026, 11, 30))


def test_bad_nested_type_does_not_drop_a_paragraph() -> None:
    data = json.loads(FIXTURE.read_bytes())
    data["법령"]["조문"]["조문단위"][0]["항"] = 123
    with pytest.raises(LawParseError):
        parse_law_json(json.dumps(data).encode(), collected_at=COLLECTED)


def test_unknown_fields_and_exact_text_are_preserved() -> None:
    data = json.loads(FIXTURE.read_bytes())
    article = data["법령"]["조문"]["조문단위"][0]
    article["조문내용"] = ["  앞부분\n", "뒷부분  "]
    article["조문가지번호"] = "2"
    data["법령"]["새필드"] = {"새속성": "원문"}
    content = json.dumps(data).encode()
    document = parse_law_json(content, collected_at=COLLECTED)
    assert document.provisions[0].text == ("  앞부분\n", "뒷부분  ")
    assert document.provisions[0].branch_number == "2"
    assert json.loads(document.raw_source)["법령"]["새필드"] == {"새속성": "원문"}


def test_parse_errors_do_not_echo_document_text() -> None:
    data = json.loads(FIXTURE.read_bytes())
    data["법령"]["기본정보"]["법령ID"] = "private-value"
    with pytest.raises(LawParseError) as error:
        parse_law_json(json.dumps(data).encode(), collected_at=COLLECTED)
    assert "private-value" not in str(error.value)
