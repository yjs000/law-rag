import hashlib
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import MagicMock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest

from law_rag_api.agency_documents import (
    MAX_BYTES,
    AgencyDocumentError,
    load_knrec_page,
    parse_knrec_page,
)

NOW = datetime(2026, 12, 1, tzinfo=UTC)
FIXTURES = Path(__file__).parent / "fixtures"


def raw(kind="faq"):
    return (FIXTURES / f"housing_{kind}_excerpt.html").read_bytes()


def parse(content=None, *, kind="housing_faq", **kwargs):
    return parse_knrec_page(content or raw(), kind=kind, collected_at=NOW, **kwargs)


def test_mixed_item_dates_are_preserved_without_page_wide_current_approval():
    content = raw()
    doc = parse(content)
    assert doc.source_key == "agency_guidance:knrec:housing_faq:1"
    assert doc.source_kind == "agency_guidance"
    assert doc.published_on is None and doc.updated_on is None
    assert doc.observed_state == "unknown"
    assert [s.reference_day for s in doc.sections] == [date(2026, 2, 25), date(2024, 8, 22)]
    assert doc.sections[0].text == "  합성 답변 & 😀\né  "
    assert "ignore me" not in doc.sections[1].text
    assert "other_faq_pages" in doc.unreviewed
    assert "current_eligibility_and_amounts" in doc.unreviewed
    assert doc.raw_sha256 == doc.version_key == hashlib.sha256(content).hexdigest()
    assert "합성 답변" not in repr(doc) and "합성 답변" not in repr(doc.sections[0])
    # The range addresses the exact decoded HTML; entities are not raw text offsets.
    source = content.decode()
    section = doc.sections[0]
    fragment = source[section.html_start : section.html_end]
    assert fragment == "<em>  합성 답변 &amp; 😀<br>é  </em>"
    assert doc.raw_source == content


def test_closed_notice_and_unread_hwpx_do_not_become_current_application_rules():
    doc = parse(raw("notice"), kind="housing_notice")
    assert doc.source_key == "agency_notice:knrec:6323" and doc.source_kind == "agency_notice"
    assert doc.published_on == date(2026, 3, 17) and doc.updated_on is None
    assert doc.notice_number == "예시기관 공고 제2026-236호"
    assert doc.observed_state == "closed" and not doc.correction_observed
    assert doc.sections[0].reference_day is None
    assert len(doc.attachments) == 1 and doc.attachments[0].status == "unread"
    assert "hwpx" in doc.attachments[0].label and "attachments_unread" in doc.unreviewed
    assert "application_validity_interval" in doc.unreviewed
    assert "file_down" not in repr(doc)


def test_same_url_body_changes_get_distinct_immutable_versions():
    first = parse(raw("notice"), kind="housing_notice")
    amended = raw("notice").replace("[공고]".encode(), "[정정]".encode())
    second = parse(amended, kind="housing_notice")
    assert first.source_url == second.source_url and first.source_key == second.source_key
    assert first.version_key != second.version_key and second.correction_observed
    assert second.updated_on is None  # No invented amendment date.
    assert second.observed_state == "closed"


@pytest.mark.parametrize(
    "label,state", [("접수중", "open"), ("예정", "unknown"), ("2026", "unknown")]
)
def test_only_explicit_observed_status_is_used(label, state):
    content = raw("notice").replace("종료".encode(), label.encode())
    doc = parse(content, kind="housing_notice")
    assert doc.observed_state == state
    assert "current_eligibility_and_amounts" in doc.unreviewed


def test_missing_item_date_remains_unknown_and_bad_date_is_rejected():
    source = raw().decode().replace('<span class="faq_date">(기준일 : 2026-02-25)</span>', "")
    doc = parse(source.encode())
    assert doc.sections[0].reference_day is None
    assert "missing_item_reference_day" in doc.unreviewed
    with pytest.raises(AgencyDocumentError, match="invalid_agency_date"):
        parse(raw().replace(b"2026-02-25", b"2026-02-30"))


def test_missing_attachments_are_explicit_and_external_links_are_unread():
    content = raw("notice").decode()
    external = content.replace(
        "javascript:file_down('6323','1','notice')", "https://external.invalid/a.hwpx"
    )
    doc = parse(external.encode(), kind="housing_notice")
    assert doc.attachments[0].status == "unread"
    missing = content[: content.index('<ul class="add_file_btn">')] + "</div></body></html>"
    doc = parse(missing.encode(), kind="housing_notice")
    assert not doc.attachments and "attachment_metadata_missing" in doc.unreviewed


@pytest.mark.parametrize(
    "content", [b"<html>login</html>", b"<ul class='faq_list'>", b'{"ok":true}', b"\xff"]
)
def test_login_truncation_other_formats_and_encoding_are_not_success(content):
    with pytest.raises(AgencyDocumentError):
        parse(content)


def test_category_and_page_must_match_requested_identity():
    with pytest.raises(AgencyDocumentError, match="agency_identity_mismatch"):
        parse(raw().replace("주택지원".encode(), "건물지원".encode()))
    with pytest.raises(AgencyDocumentError, match="agency_identity_mismatch"):
        parse(page=2)


def test_official_nested_paging_wrappers_and_spaced_closing_tag_keep_exact_ranges():
    source = (
        raw().decode().replace('<div class="paging">', '<div class="paging"><div class="paging">')
    )
    source = source.replace("</div>\n</body>", "</div></div>\n</body>")
    source = source.replace("é  </em>", "é  </em >")
    doc = parse(source.encode())
    section = doc.sections[0]
    assert source[section.html_start : section.html_end].endswith("</em >")
    assert section.text.endswith("é  ")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"page": 0},
        {"page": 5},
        {"page": True},
        {"kind": "other"},
        {"kind": "housing_notice", "page": 2},
        {"timeout_seconds": True},
        {"timeout_seconds": float("nan")},
        {"timeout_seconds": 31},
    ],
)
def test_invalid_load_context_fails_before_io(kwargs):
    opener = MagicMock()
    with pytest.raises(AgencyDocumentError):
        load_knrec_page(collected_at=NOW, opener=opener, **({"kind": "housing_faq"} | kwargs))
    opener.open.assert_not_called()


def test_clock_size_and_structure_budgets_are_enforced():
    with pytest.raises(AgencyDocumentError, match="clock_requires_timezone"):
        load_knrec_page(kind="housing_faq", collected_at=datetime(2026, 12, 1))
    for content in [b"", b" " * (MAX_BYTES + 1)]:
        with pytest.raises(AgencyDocumentError, match="invalid_agency_size"):
            parse_knrec_page(content, kind="housing_faq", collected_at=NOW)
    with pytest.raises(AgencyDocumentError, match="html_structure_limit"):
        parse(b"<div>" * 128)
    with pytest.raises(AgencyDocumentError, match="html_structure_limit"):
        parse(b"<br>" * 20_001)


def test_loader_reads_only_one_fixed_https_page_without_links_or_attachments():
    opener = MagicMock()
    response = opener.open.return_value.__enter__.return_value
    response.read.return_value = raw("notice")
    doc = load_knrec_page(kind="housing_notice", collected_at=NOW, opener=opener)
    request = opener.open.call_args.args[0]
    url = urlsplit(request.full_url)
    assert url.scheme == "https" and url.hostname == "www.knrec.or.kr"
    assert parse_qs(url.query) == {"no": ["6323"]}
    response.read.assert_called_once_with(MAX_BYTES + 1)
    assert opener.open.call_count == 1 and doc.attachments[0].status == "unread"
    opener.open.return_value.__exit__.assert_called_once()


@pytest.mark.parametrize(
    "error,code",
    [
        (TimeoutError(), "agency_timeout"),
        (URLError(TimeoutError()), "agency_timeout"),
        (URLError("private external text"), "agency_unavailable"),
    ],
)
def test_transport_failures_have_safe_codes_and_no_hidden_retry(error, code):
    opener = MagicMock()
    opener.open.side_effect = error
    with pytest.raises(AgencyDocumentError, match=code) as failure:
        load_knrec_page(kind="housing_faq", collected_at=NOW, opener=opener)
    assert "private" not in str(failure.value) and failure.value.__cause__ is None
    assert opener.open.call_count == 1


def test_429_preserves_retry_after_closes_response_and_never_retries():
    opener = MagicMock()
    body = MagicMock()
    opener.open.side_effect = HTTPError(
        "https://private.invalid", 429, "private", {"Retry-After": "60"}, body
    )
    with pytest.raises(AgencyDocumentError, match="agency_rate_limited") as failure:
        load_knrec_page(kind="housing_faq", collected_at=NOW, opener=opener)
    assert failure.value.retry_not_before is not None
    assert opener.open.call_count == 1 and body.close.call_count == 1


def test_cancellation_closes_read_response_and_is_not_reported_as_success():
    opener = MagicMock()
    opener.open.return_value.__enter__.return_value.read.side_effect = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        load_knrec_page(kind="housing_faq", collected_at=NOW, opener=opener)
    opener.open.return_value.__exit__.assert_called_once()
