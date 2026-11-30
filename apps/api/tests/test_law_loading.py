from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from law_rag_api.law_api import LawAPIError, LawPayload
from law_rag_api.law_documents import LawParseError, parse_law_json
from law_rag_api.law_loading import LawLoadError, load_law, parse_law_xml

FIXTURES = Path(__file__).parent / "fixtures"
JSON = (FIXTURES / "official_law_excerpt.json").read_bytes()
XML = (FIXTURES / "official_law_excerpt.xml").read_bytes()
COLLECTED = datetime(2026, 11, 30, tzinfo=UTC)


def test_real_excerpt_json_and_xml_use_same_domain_contract() -> None:
    j = parse_law_json(JSON, collected_at=COLLECTED)
    x = parse_law_xml(XML, collected_at=COLLECTED)
    assert (j.law_id, j.version_key, j.effective_from, j.promulgated_on) == (
        x.law_id,
        x.version_key,
        x.effective_from,
        x.promulgated_on,
    )

    def comparable(node):
        return (
            node.kind,
            node.number,
            node.branch_number,
            node.title,
            node.effective_from,
            tuple(part.strip() for part in node.text),
            tuple(comparable(c) for c in node.children),
        )

    assert tuple(comparable(p) for p in j.provisions) == tuple(comparable(p) for p in x.provisions)
    assert x.raw_source == XML and x.source_format == "XML"
    assert j.raw_source == JSON and j.source_format == "JSON"


def test_valid_json_never_fetches_xml() -> None:
    client = MagicMock()
    client.get_law.return_value = LawPayload(content=JSON, format="JSON")
    result = load_law(client, collected_at=COLLECTED)
    assert result.fallback_reason is None
    assert result.document.source_format == "JSON"
    assert client.get_law.call_count == 1


def test_only_schema_failure_retries_same_reference_once_as_xml() -> None:
    client = MagicMock()
    client.get_law.side_effect = [
        LawPayload(content=b'{"unexpected":{}}', format="JSON"),
        LawPayload(content=XML, format="XML"),
    ]
    law_id = parse_law_json(JSON, collected_at=COLLECTED).law_id
    result = load_law(client, collected_at=COLLECTED, law_id=law_id)
    assert result.document.source_format == "XML"
    assert result.fallback_reason == "json_schema:missing_law"
    calls = [call.kwargs for call in client.get_law.call_args_list]
    assert [call.pop("output") for call in calls] == ["JSON", "XML"]
    assert calls[0] == calls[1]


@pytest.mark.parametrize(
    "code", ["authentication_failed", "domain_validation_failed", "timeout", "unavailable"]
)
def test_transport_errors_do_not_bypass_with_xml(code) -> None:
    client = MagicMock()
    client.get_law.side_effect = LawAPIError(code)
    with pytest.raises(LawLoadError) as error:
        load_law(client, collected_at=COLLECTED)
    assert error.value.code == code
    assert error.value.stage == "json_transport"
    assert client.get_law.call_count == 1


def test_failed_xml_preserves_failure_stage_and_fallback_reason() -> None:
    client = MagicMock()
    client.get_law.side_effect = [
        LawPayload(content=b"{}", format="JSON"),
        LawPayload(content=b"<html/>", format="XML"),
    ]
    with pytest.raises(LawLoadError) as error:
        load_law(client, collected_at=COLLECTED)
    assert error.value.stage == "xml_schema"
    assert error.value.fallback_reason == "json_schema:missing_law"
    assert client.get_law.call_count == 2


@pytest.mark.parametrize(
    "xml",
    [
        b'<!DOCTYPE law [<!ENTITY e "private-value">]><law>&e;</law>',
        b'<!DOCTYPE law SYSTEM "https://example.com/private"><law/>',
        b"<invalid",
        b"<html/>",
    ],
)
def test_unsafe_or_invalid_xml_is_rejected_without_echo(xml) -> None:
    with pytest.raises(LawParseError) as error:
        parse_law_xml(xml, collected_at=COLLECTED)
    assert "private-value" not in str(error.value)


def test_wrong_law_is_not_accepted_after_fallback() -> None:
    client = MagicMock()
    client.get_law.side_effect = [LawPayload(JSON, "JSON"), LawPayload(XML, "XML")]
    with pytest.raises(LawLoadError) as error:
        load_law(client, collected_at=COLLECTED, law_id="000000000000")
    assert error.value.code == "law_id_mismatch"
