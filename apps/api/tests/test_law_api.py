from datetime import UTC, date, datetime, timedelta
from unittest.mock import MagicMock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import pytest
from pydantic import SecretStr

from law_rag_api.law_api import LawAPI, LawAPIError, NoRedirect, retry_after_time


@pytest.fixture
def opener():
    mock = MagicMock()
    mock.open.return_value.__enter__.return_value.read.return_value = b'{"LawSearch":{}}'
    return mock


def test_official_search_is_bounded_and_response_is_closed(opener) -> None:
    client = LawAPI(SecretStr("private-value"), timeout_seconds=3, opener=opener)
    response = client.search("태양광", display=1)
    request = opener.open.call_args.args[0]
    url = urlsplit(request.full_url)
    assert url.scheme == "https" and url.hostname == "www.law.go.kr"
    assert url.path == "/DRF/lawSearch.do"
    assert parse_qs(url.query)["OC"] == ["private-value"]
    assert parse_qs(url.query)["nw"] == ["3"]
    assert opener.open.call_args.kwargs["timeout"] == 3
    body = opener.open.return_value.__enter__.return_value
    body.read.assert_called_once_with(client.MAX_BYTES + 1)
    opener.open.return_value.__exit__.assert_called_once()
    assert "LawSearch" not in repr(response)


def test_historical_lookup_requires_master_and_date(opener) -> None:
    client = LawAPI(SecretStr("private-value"), opener=opener)
    client.get_law(master_id="123", effective_on=date(2020, 1, 2))
    params = parse_qs(urlsplit(opener.open.call_args.args[0].full_url).query)
    assert params["MST"] == ["123"] and params["efYd"] == ["20200102"]
    assert "ID" not in params


@pytest.mark.parametrize(
    "params,code",
    [
        ({}, "invalid_identifier"),
        ({"law_id": "x?OC=private-value"}, "invalid_identifier"),
        ({"law_id": "1", "master_id": "2"}, "invalid_identifier"),
        ({"master_id": "1"}, "invalid_request"),
        ({"law_id": "1", "effective_on": date(2020, 1, 1)}, "invalid_request"),
    ],
)
def test_invalid_identifiers_and_ignored_historical_dates_do_not_call_network(opener, params, code):
    with pytest.raises(LawAPIError) as error:
        LawAPI(SecretStr("private-value"), opener=opener).get_law(**params)
    assert error.value.code == code
    assert "private-value" not in str(error.value)
    opener.open.assert_not_called()


@pytest.mark.parametrize(
    "exception,code",
    [
        (HTTPError("private-value", 401, "private-value", {}, None), "authentication_failed"),
        (HTTPError("private-value", 404, "private-value", {}, None), "invalid_identifier"),
        (HTTPError("private-value", 302, "private-value", {}, None), "unavailable"),
        (HTTPError("private-value", 503, "private-value", {}, None), "unavailable"),
        (HTTPError("private-value", 429, "private-value", {}, None), "rate_limited"),
        (TimeoutError("private-value"), "timeout"),
        (URLError(TimeoutError("private-value")), "timeout"),
        (URLError("private-value"), "unavailable"),
    ],
)
def test_provider_errors_are_distinct_and_redacted(opener, exception, code):
    opener.open.side_effect = exception
    with pytest.raises(LawAPIError) as error:
        LawAPI(SecretStr("private-value"), opener=opener).search("태양광")
    assert error.value.code == code
    assert "private-value" not in str(error.value)
    assert error.value.__suppress_context__
    assert opener.open.call_count == 1


@pytest.mark.parametrize("content", [b"", b"<html>unavailable</html>", b"[]", b"{}"])
def test_empty_or_unexpected_json_is_not_success(opener, content) -> None:
    opener.open.return_value.__enter__.return_value.read.return_value = content
    with pytest.raises(LawAPIError, match="invalid_response"):
        LawAPI(SecretStr("private-value"), opener=opener).search("태양광")


def test_size_limit_does_not_return_partial_document(opener) -> None:
    opener.open.return_value.__enter__.return_value.read.return_value = b"x" * (
        LawAPI.MAX_BYTES + 1
    )
    with pytest.raises(LawAPIError, match="response_too_large"):
        LawAPI(SecretStr("private-value"), opener=opener).search("태양광")


def test_redirect_does_not_forward_authentication() -> None:
    assert NoRedirect().redirect_request(None, None, 302, "", {}, "https://example.com") is None


def test_search_and_body_share_serial_request_spacing(opener) -> None:
    now, waits = [0.0], []

    def pause(seconds):
        waits.append(seconds)
        now[0] += seconds

    client = LawAPI(SecretStr("private-value"), opener=opener, clock=lambda: now[0], pause=pause)
    client.search("태양광")
    client.get_law(law_id="1")
    assert waits == [1]


@pytest.mark.parametrize("options", [{"display": 101}, {"page": 0}, {"page": True}])
def test_bad_page_limits_are_rejected_before_network(opener, options) -> None:
    with pytest.raises(LawAPIError, match="invalid_request"):
        LawAPI(SecretStr("private-value"), opener=opener).search("태양광", **options)
    opener.open.assert_not_called()


@pytest.mark.parametrize(
    "message,code",
    [
        ("인증값을 확인하세요", "authentication_failed"),
        ("도메인 검증 실패", "domain_validation_failed"),
        ("알 수 없는 오류", "invalid_response"),
    ],
)
def test_http_200_service_error_is_not_a_document(opener, message, code) -> None:
    import json

    opener.open.return_value.__enter__.return_value.read.return_value = json.dumps(
        {
            "result": "fail",
            "msg": message,
        }
    ).encode()
    with pytest.raises(LawAPIError) as error:
        LawAPI(SecretStr("private-value"), opener=opener).search("태양광")
    assert error.value.code == code


def test_retry_after_accepts_seconds_and_http_date_without_shortening_delay() -> None:
    now = datetime(2026, 11, 30, tzinfo=UTC)
    assert retry_after_time("120", now) == now + timedelta(seconds=120)
    assert retry_after_time("Mon, 30 Nov 2026 01:00:00 GMT", now) == now + timedelta(hours=1)
    assert retry_after_time("invalid-private-value", now) is None
    assert retry_after_time("9" * 2000, now) == datetime.max.replace(tzinfo=UTC)


def test_http_429_keeps_retry_after_time(opener) -> None:
    opener.open.side_effect = HTTPError(
        "private-value", 429, "private-value", {"Retry-After": "120"}, None
    )
    now = datetime.now(UTC)
    with pytest.raises(LawAPIError) as error:
        LawAPI(SecretStr("private-value"), opener=opener).search("태양광")
    assert error.value.retry_not_before >= now + timedelta(seconds=120)
    assert "private-value" not in str(error.value)
