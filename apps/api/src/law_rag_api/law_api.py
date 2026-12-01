"""Bounded transport for the official law API; no corpus writes or automatic retries."""

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, OpenerDirector, Request, build_opener

from pydantic import SecretStr

from .http_retry import retry_after_time as retry_after_time

LawErrorCode = Literal[
    "authentication_failed",
    "invalid_identifier",
    "invalid_request",
    "timeout",
    "unavailable",
    "invalid_response",
    "response_too_large",
    "domain_validation_failed",
    "rate_limited",
]


class LawAPIError(Exception):
    def __init__(self, code: LawErrorCode, *, retry_not_before: datetime | None = None) -> None:
        self.code = code
        self.retry_not_before = retry_not_before
        super().__init__(code)


class NoRedirect(HTTPRedirectHandler):
    # OC is in the required query string. Never forward it to redirect destinations.
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


@dataclass(frozen=True)
class LawPayload:
    content: bytes = field(repr=False)
    format: Literal["JSON", "XML"]


class LawAPI:
    BASE_URL = "https://www.law.go.kr/DRF/"
    MAX_BYTES = 8 * 1024 * 1024

    def __init__(
        self,
        oc: SecretStr,
        *,
        timeout_seconds: float = 15,
        opener: OpenerDirector | None = None,
        min_interval_seconds: float = 1,
        clock: Callable[[], float] = time.monotonic,
        pause: Callable[[float], None] = time.sleep,
    ) -> None:
        if not oc.get_secret_value().strip():
            raise LawAPIError("authentication_failed")
        if not 0 < timeout_seconds <= 30:
            raise ValueError("timeout must be between zero and thirty seconds")
        if not 0 < min_interval_seconds <= 60:
            raise ValueError("invalid request interval")
        self._clock, self._pause = clock, pause
        self._interval = min_interval_seconds
        self._next_request = clock()
        self._oc = oc
        self._timeout = timeout_seconds
        self._opener = opener if opener is not None else build_opener(NoRedirect())

    def search(
        self,
        query: str,
        *,
        page: int = 1,
        display: int = 20,
        history: bool = False,
        output: Literal["JSON", "XML"] = "JSON",
    ) -> LawPayload:
        if (
            not query.strip()
            or len(query) > 200
            or type(page) is not int
            or page < 1
            or type(display) is not int
            or not 1 <= display <= 100
        ):
            raise LawAPIError("invalid_request")
        return self._fetch(
            "lawSearch.do",
            {
                "query": query,
                "page": str(page),
                "display": str(display),
                "nw": "1" if history else "3",
                "sort": "lasc",
            },
            output,
        )

    def get_law(
        self,
        *,
        law_id: str | None = None,
        master_id: str | None = None,
        effective_on: date | None = None,
        output: Literal["JSON", "XML"] = "JSON",
    ) -> LawPayload:
        if (law_id is None) == (master_id is None):
            raise LawAPIError("invalid_identifier")
        identifier = law_id if law_id is not None else master_id
        if identifier is None or re.fullmatch(r"[0-9]{1,20}", identifier) is None:
            raise LawAPIError("invalid_identifier")
        if master_id is not None and effective_on is None:
            raise LawAPIError("invalid_request")
        if law_id is not None and effective_on is not None:
            # ID always means the current law. Do not silently ignore a requested past date.
            raise LawAPIError("invalid_request")
        params = {"ID" if law_id is not None else "MST": identifier}
        if effective_on is not None:
            params["efYd"] = effective_on.strftime("%Y%m%d")
        return self._fetch("lawService.do", params, output)

    def get_administrative_rule(self, version_id: str) -> LawPayload:
        """A pinned administrative-rule version, never a law/HTML fallback."""
        if (
            not isinstance(version_id, str)
            or re.fullmatch(r"[0-9]{1,20}", version_id) is None
            or int(version_id) == 0
        ):
            raise LawAPIError("invalid_identifier")
        return self._fetch("lawService.do", {"ID": version_id}, "JSON", target="admrul")

    def _fetch(
        self,
        path: Literal["lawSearch.do", "lawService.do"],
        params: dict[str, str],
        output: Literal["JSON", "XML"],
        *,
        target: Literal["eflaw", "admrul"] = "eflaw",
    ) -> LawPayload:
        if output not in {"JSON", "XML"} or target not in {"eflaw", "admrul"}:
            raise LawAPIError("invalid_request")
        url = (
            self.BASE_URL
            + path
            + "?"
            + urlencode(
                {
                    **params,
                    "OC": self._oc.get_secret_value(),
                    "target": target,
                    "type": output,
                }
            )
        )
        request = Request(
            url, headers={"Accept": "application/json" if output == "JSON" else "application/xml"}
        )
        remaining = self._next_request - self._clock()
        if remaining > 0:
            self._pause(remaining)
        self._next_request = self._clock() + self._interval
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                content = response.read(self.MAX_BYTES + 1)
        except HTTPError as error:
            status = error.code
            now = datetime.now(UTC)
            retry_time = (
                retry_after_time(error.headers.get("Retry-After"), now) if error.headers else None
            )
            error.close()
            if status in {401, 403}:
                raise LawAPIError("authentication_failed") from None
            if status == 404:
                raise LawAPIError("invalid_identifier") from None
            if status == 429:
                raise LawAPIError(
                    "rate_limited", retry_not_before=retry_time or now + timedelta(seconds=60)
                ) from None
            raise LawAPIError("unavailable", retry_not_before=retry_time) from None
        except (TimeoutError, URLError) as error:
            timeout = isinstance(error, TimeoutError) or (
                isinstance(error, URLError) and isinstance(error.reason, TimeoutError)
            )
            raise LawAPIError("timeout" if timeout else "unavailable") from None
        except OSError:
            raise LawAPIError("unavailable") from None
        if len(content) > self.MAX_BYTES:
            raise LawAPIError("response_too_large")
        if not content.strip():
            raise LawAPIError("invalid_response")
        if output == "JSON":
            try:
                payload = json.loads(content)
            except (ValueError, UnicodeError, RecursionError):
                raise LawAPIError("invalid_response") from None
            if not isinstance(payload, dict) or not payload:
                raise LawAPIError("invalid_response")
            if "result" in payload and "msg" in payload:
                message = str(payload["msg"])
                if "도메인" in message or "domain" in message.lower():
                    raise LawAPIError("domain_validation_failed")
                if "인증" in message or "신청" in message or "사용자" in message:
                    raise LawAPIError("authentication_failed")
                raise LawAPIError("invalid_response")
        return LawPayload(content=content, format=output)
