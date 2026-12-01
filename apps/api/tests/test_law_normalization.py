import json
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from law_rag_api.law_documents import LawParseError, parse_law_json
from law_rag_api.law_loading import parse_law_xml
from law_rag_api.law_normalization import normalize_law, source_text

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 11, 30, tzinfo=UTC)


def example():
    return json.loads((FIXTURES / "official_law_excerpt.json").read_bytes())


def document(payload):
    return parse_law_json(json.dumps(payload, ensure_ascii=False).encode(), collected_at=NOW)


def assert_reversible(doc, normalized):
    for unit in normalized.units:
        for span in unit.spans:
            assert unit.text[span.start : span.end] == source_text(doc, span.source_path)


@pytest.mark.parametrize("format", ["JSON", "XML"])
def test_all_spans_resolve_to_retained_source_and_keep_hierarchy(format):
    parser = parse_law_json if format == "JSON" else parse_law_xml
    doc = parser(
        (FIXTURES / f"official_law_excerpt.{format.lower()}").read_bytes(), collected_at=NOW
    )
    result = normalize_law(doc)
    assert_reversible(doc, result)
    assert result.source_format == format
    assert len(result.source_sha256) == 64
    assert result.units[1].spans[-1].hierarchy[-1].kind in {"item", "subitem"}
    assert "제3조 삭제" in result.units[-1].text


def test_singleton_paths_and_repeated_equal_text_are_unambiguous():
    payload = example()
    row = payload["법령"]["조문"]["조문단위"][0]
    row["조문내용"] = ["같은 문장", "같은 문장"]
    row["조문가지번호"] = "2"
    payload["법령"]["조문"]["조문단위"] = row
    doc = document(payload)
    result = normalize_law(doc)
    spans = result.units[0].spans
    assert spans[0].source_path[-1] == 0
    assert spans[1].source_path[-1] == 1
    assert spans[0].hierarchy[0].branch_number == "2"
    assert spans[0].end < spans[1].start
    assert_reversible(doc, result)


def test_unicode_whitespace_empty_parts_and_long_article_are_never_cut():
    payload = example()
    text = "  한글🙂e\u0301\r\n\t" * 5000
    payload["법령"]["조문"]["조문단위"][0]["조문내용"] = ["", text, "  "]
    doc = document(payload)
    result = normalize_law(doc)
    assert result.units[0].text == "\n" + text + "\n  "
    assert_reversible(doc, result)
    assert text not in repr(result.units[0])
    assert text not in repr(result)


def test_supplementary_nested_lines_empty_units_and_unknown_effective_date():
    payload = example()
    payload["법령"]["부칙"] = {
        "부칙단위": [
            {"부칙공포일자": "20260101", "부칙내용": [["부칙", "제1조 ..."], ["  경과조치 "]]},
            {"부칙내용": ""},
        ]
    }
    doc = document(payload)
    result = normalize_law(doc)
    supplementary, empty = result.units[-2:]
    assert supplementary.kind == "supplementary"
    assert supplementary.promulgated_on == date(2026, 1, 1)
    assert supplementary.effective_from is None
    assert supplementary.text == "부칙\n제1조 ...\n  경과조치 "
    assert empty.text == ""
    assert len(empty.spans) == 1
    assert empty.spans[0].start == empty.spans[0].end == 0
    assert_reversible(doc, result)


def test_xml_supplementary_field_path_resolves_after_entity_decoding():
    content = (FIXTURES / "official_law_excerpt.xml").read_bytes()
    addition = "<부칙><부칙단위><부칙내용>  가 &amp; 나\n</부칙내용></부칙단위></부칙>"
    content = content.replace(b"</" + "법령".encode() + b">", (addition + "</법령>").encode())
    doc = parse_law_xml(content, collected_at=NOW)
    result = normalize_law(doc)
    assert result.units[-1].text == "  가 & 나\n"
    assert_reversible(doc, result)


def test_attachments_context_and_new_sections_are_explicitly_unprocessed():
    payload = example()
    for key in ("별표", "개정문", "제개정이유", "미지원새자료"):
        payload["법령"][key] = {"내용": "원문은 스냅샷에 보존"}
    doc = document(payload)
    result = normalize_law(doc)
    assert [item.reason for item in result.unprocessed] == [
        "attachment_not_supported",
        "non_operative_context",
        "non_operative_context",
        "unknown_section",
    ]
    assert {item.source_path[-1] for item in result.unprocessed} == {
        "별표",
        "개정문",
        "제개정이유",
        "미지원새자료",
    }
    assert "원문은 스냅샷에 보존" not in "".join(unit.text for unit in result.units)
    assert "원문은 스냅샷에 보존" in doc.raw_source.decode()


@pytest.mark.parametrize("value", [None, 3, {"임의": "값"}, ["정상", 1]])
def test_malformed_supplementary_never_becomes_partial_success(value):
    payload = example()
    payload["법령"]["부칙"] = {"부칙단위": {"부칙내용": value}}
    with pytest.raises(LawParseError, match="invalid_provision_text"):
        normalize_law(document(payload))


def test_missing_supplementary_text_fails_without_echoing_source():
    payload = example()
    payload["법령"]["부칙"] = {"부칙단위": {"비공개값": "secret"}}
    with pytest.raises(LawParseError, match="missing_supplementary_text") as error:
        normalize_law(document(payload))
    assert "secret" not in str(error.value)


def test_excessive_nested_text_is_rejected_instead_of_recursing_forever():
    payload = example()
    value = "text"
    for _ in range(34):
        value = [value]
    payload["법령"]["부칙"] = {"부칙단위": {"부칙내용": value}}
    with pytest.raises(LawParseError, match="text_depth_exceeded"):
        normalize_law(document(payload))


def test_mismatched_snapshot_identity_is_rejected():
    doc = document(example())
    with pytest.raises(LawParseError, match="snapshot_identity_mismatch"):
        normalize_law(replace(doc, version_key="different-version"))


def test_invalid_location_does_not_find_a_similar_text_elsewhere():
    doc = document(example())
    for path in [("missing",), ("법령", "조문"), ("법령", "조문", "조문단위", -1)]:
        with pytest.raises(LawParseError):
            source_text(doc, path)


def test_unsupported_nested_hierarchy_is_rejected():
    payload = example()
    payload["법령"]["조문"]["조문단위"][0]["호"] = {"호내용": "부모 항 없는 호"}
    with pytest.raises(LawParseError, match="unsupported_provision_hierarchy"):
        normalize_law(document(payload))


def test_inline_image_preserves_raw_text_and_exact_unsupported_location():
    payload = example()
    payload["법령"]["조문"]["조문단위"][0]["조문내용"] += (
        ' <IMG src="https://example.invalid/table.png">'
    )
    doc = document(payload)
    result = normalize_law(doc)
    assert result.units[0].has_unsupported_image
    assert "<IMG" in result.units[0].text
    flagged = [item for item in result.unprocessed if item.reason == "inline_image_not_supported"]
    assert len(flagged) == 1
    assert "<IMG" in source_text(doc, flagged[0].source_path)
    assert_reversible(doc, result)


def test_heading_rows_sharing_article_numbers_are_not_operative_evidence():
    payload = example()
    rows = payload["법령"]["조문"]["조문단위"]
    headings = [
        {"조문번호": "1", "조문여부": "전문", "조문제목": "", "조문내용": "제1장 총칙"},
        {"조문번호": "1", "조문여부": "전문", "조문제목": "", "조문내용": "제1절 일반"},
    ]
    payload["법령"]["조문"]["조문단위"] = headings + rows
    doc = document(payload)
    result = normalize_law(doc)
    assert all("제1장 총칙" not in u.text and "제1절 일반" not in u.text for u in result.units)
    assert result.units[0].source_path == ("법령", "조문", "조문단위", 2)
    assert {s.source_path for s in result.unprocessed} >= {
        ("법령", "조문", "조문단위", 0),
        ("법령", "조문", "조문단위", 1),
    }
    assert "제1장 총칙" in doc.raw_source.decode()
    assert_reversible(doc, result)


def test_xml_heading_is_preserved_in_raw_and_excluded_from_units():
    raw = (FIXTURES / "official_law_excerpt.xml").read_bytes()
    heading = (
        "<조문단위><조문번호>1</조문번호><조문여부>전문</조문여부>"
        "<조문내용>제1장 총칙</조문내용></조문단위>"
    )
    raw = raw.replace("<조문>".encode(), "<조문>".encode() + heading.encode(), 1)
    doc = parse_law_xml(raw, collected_at=NOW)
    result = normalize_law(doc)
    assert result.unprocessed[0].reason == "non_operative_context"
    assert "제1장 총칙" not in "".join(u.text for u in result.units)
    assert_reversible(doc, result)


@pytest.mark.parametrize("marker", [None, "미지원 구분", 7])
def test_unknown_article_marker_cannot_become_an_operative_provision(marker):
    payload = example()
    payload["법령"]["조문"]["조문단위"][0]["조문여부"] = marker
    with pytest.raises(LawParseError, match="unsupported_provision_kind"):
        normalize_law(document(payload))


def test_headings_only_are_not_a_successful_law_body():
    payload = example()
    payload["법령"]["조문"]["조문단위"] = {
        "조문번호": "1",
        "조문여부": "전문",
        "조문내용": "제1장 총칙",
    }
    with pytest.raises(LawParseError, match="missing_main_units"):
        normalize_law(document(payload))
