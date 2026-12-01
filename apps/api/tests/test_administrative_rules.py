import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import SecretStr

from law_rag_api.administrative_rules import (
    AdministrativeRuleError,
    load_administrative_rule,
    parse_administrative_rule,
)
from law_rag_api.law_api import LawAPI, LawAPIError, LawPayload

FIXTURE = Path(__file__).parent / "fixtures" / "administrative_rule_excerpt.json"
NOW = datetime(2026, 12, 1, tzinfo=UTC)


def example():
    return json.loads(FIXTURE.read_bytes())


def parse(payload):
    return parse_administrative_rule(
        json.dumps(payload, ensure_ascii=False).encode(),
        expected_rule_id="33702",
        expected_version_id="2100000274034",
        collected_at=NOW,
    )


def client_for(content):
    opener = MagicMock()
    opener.open.return_value.__enter__.return_value.read.return_value = content
    return LawAPI(SecretStr("private-credential"), opener=opener), opener


def test_pinned_rule_transport_reuses_limits_and_closes_response():
    client, opener = client_for(FIXTURE.read_bytes())
    result = load_administrative_rule(
        client, rule_id="33702", version_id="2100000274034", collected_at=NOW
    )
    url = urlsplit(opener.open.call_args.args[0].full_url)
    params = parse_qs(url.query)
    assert url.scheme == "https" and url.hostname == "www.law.go.kr"
    assert params["target"] == ["admrul"] and params["ID"] == ["2100000274034"]
    assert params["type"] == ["JSON"] and "LID" not in params
    assert opener.open.call_args.kwargs["timeout"] == 15
    opener.open.return_value.__enter__.return_value.read.assert_called_once_with(
        LawAPI.MAX_BYTES + 1
    )
    opener.open.return_value.__exit__.assert_called_once()
    assert result.raw_source == FIXTURE.read_bytes()
    assert result.raw_sha256 == hashlib.sha256(result.raw_source).hexdigest()
    assert "private-credential" not in result.source_url
    assert result.source_key == "administrative_rule:33702"
    assert result.collected_at == NOW


def test_original_field_text_and_unicode_offsets_are_reversible_without_merging():
    payload = example()
    result = parse(payload)
    for section in result.sections:
        text = payload
        for part in section.source_path:
            text = text[part]
        assert section.text == text
        assert section.source_start == 0 and section.source_end == len(text)
    assert result.sections[0].article_number is None and not result.sections[0].indexable
    assert result.sections[1].article_number == "제1조"
    assert result.sections[1].indexable
    assert "  원문" in result.sections[1].text and "😀é\n" in result.sections[1].text
    assert result.sections[2].source_path == ("AdmRulService", "조문내용", 2)
    section = result.sections[2]
    start = section.text.index("⑤")
    assert payload["AdmRulService"]["조문내용"][2][start:] == "⑤ 별도 항의 위치를 보존한다."
    assert ("AdmRulService", "조문내용", 0) in result.unprocessed_paths
    assert ("AdmRulService", "첨부파일") in result.unprocessed_paths
    assert ("AdmRulService", "부칙") in result.unprocessed_paths
    assert ("AdmRulService", "제개정이유") in result.unprocessed_paths
    assert result.sections[1].text not in repr(result)
    assert result.sections[1].text not in repr(result.sections[1])


def test_noncurrent_is_preserved_without_claiming_a_valid_historical_interval():
    payload = example()
    payload["AdmRulService"]["행정규칙기본정보"]["현행여부"] = "N"
    result = parse(payload)
    assert not result.reported_current
    assert not hasattr(result, "effective_until")
    assert result.effective_from.isoformat() == "2025-12-24"


@pytest.mark.parametrize(
    "key,value,code",
    [
        ("행정규칙ID", "1", "rule_identity_mismatch"),
        ("행정규칙일련번호", "1", "rule_identity_mismatch"),
        ("행정규칙ID", True, "invalid_rule_identifier"),
        ("행정규칙ID", "1&OC=private-credential", "invalid_rule_identifier"),
        ("현행여부", "unknown", "invalid_rule_current_flag"),
        ("시행일자", "20250230", "invalid_rule_date"),
        ("발령일자", None, "invalid_rule_date"),
        ("행정규칙명", None, "missing_rule_metadata"),
        ("발령번호", " ", "missing_rule_metadata"),
    ],
)
def test_wrong_or_missing_metadata_is_rejected_without_source_echo(key, value, code):
    payload = example()
    payload["AdmRulService"]["행정규칙기본정보"][key] = value
    with pytest.raises(AdministrativeRuleError, match=code) as error:
        parse(payload)
    assert "private-credential" not in str(error.value)


@pytest.mark.parametrize(
    "content", [b"{}", '{"법령":{}}'.encode(), b"<html>private</html>", b'{"AdmRulService":']
)
def test_missing_wrong_kind_and_truncated_json_never_fall_back(content):
    client, opener = client_for(content)
    with pytest.raises((AdministrativeRuleError, LawAPIError)):
        load_administrative_rule(
            client, rule_id="33702", version_id="2100000274034", collected_at=NOW
        )
    assert opener.open.call_count == 1


@pytest.mark.parametrize(
    "body", [None, [], {}, [None], ["제1장 총칙"], ["임의 안내"], ['제1조(표) <img src="private">']]
)
def test_unsupported_body_cannot_become_usable_articles(body):
    payload = example()
    payload["AdmRulService"]["조문내용"] = body
    with pytest.raises(AdministrativeRuleError):
        parse(payload)


def test_singleton_field_and_branched_article_keep_exact_source_paths():
    payload = example()
    payload["AdmRulService"]["조문내용"] = "  제18조의2(범위)  내용"
    result = parse(payload)
    assert result.sections[0].article_number == "제18조의2"
    assert result.sections[0].source_path == ("AdmRulService", "조문내용")
    assert result.sections[0].text == "  제18조의2(범위)  내용"


@pytest.mark.parametrize("version", [None, 0, "0", "private", "1?OC=private-credential"])
def test_bad_identifier_is_rejected_before_io(version):
    client, opener = client_for(FIXTURE.read_bytes())
    with pytest.raises((LawAPIError, AdministrativeRuleError)):
        load_administrative_rule(client, rule_id="33702", version_id=version, collected_at=NOW)
    opener.open.assert_not_called()


def test_naive_clock_and_size_limits_do_not_make_partial_documents():
    client, opener = client_for(FIXTURE.read_bytes())
    with pytest.raises(AdministrativeRuleError, match="rule_clock_requires_timezone"):
        load_administrative_rule(
            client, rule_id="33702", version_id="2100000274034", collected_at=datetime(2026, 12, 1)
        )
    opener.open.assert_not_called()
    with pytest.raises(AdministrativeRuleError, match="rule_source_too_large"):
        parse_administrative_rule(
            b"x" * (LawAPI.MAX_BYTES + 1),
            expected_rule_id="33702",
            expected_version_id="2100000274034",
            collected_at=NOW,
        )


@pytest.mark.parametrize(
    "error,code",
    [
        (TimeoutError("private-credential"), "timeout"),
        (
            HTTPError(
                "private-credential", 429, "private-credential", {"Retry-After": "120"}, None
            ),
            "rate_limited",
        ),
    ],
)
def test_transport_failures_have_no_fallback_or_hidden_retries(error, code):
    client, opener = client_for(FIXTURE.read_bytes())
    opener.open.side_effect = error
    with pytest.raises(LawAPIError, match=code) as caught:
        load_administrative_rule(
            client, rule_id="33702", version_id="2100000274034", collected_at=NOW
        )
    assert opener.open.call_count == 1
    assert "private-credential" not in str(caught.value)
    if code == "rate_limited":
        assert caught.value.retry_not_before is not None


def test_interrupt_propagates_and_closes_the_open_body():
    client, opener = client_for(FIXTURE.read_bytes())
    opener.open.return_value.__enter__.return_value.read.side_effect = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        load_administrative_rule(
            client, rule_id="33702", version_id="2100000274034", collected_at=NOW
        )
    opener.open.return_value.__exit__.assert_called_once()


def test_injected_non_json_payload_cannot_be_treated_as_a_rule():
    client = MagicMock()
    client.get_administrative_rule.return_value = LawPayload(b"<rule/>", "XML")
    with pytest.raises(AdministrativeRuleError, match="unsupported_rule_format"):
        load_administrative_rule(
            client, rule_id="33702", version_id="2100000274034", collected_at=NOW
        )
