"""Collect a complete bounded listing; partial pages never become a successful corpus list."""

import json
import math
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime

from .law_api import LawAPI, LawAPIError
from .law_documents import LawListEntry, LawParseError, law_date, object_rows, required_text


@dataclass(frozen=True)
class LawListPage:
    number: int
    total: int
    entries: tuple[LawListEntry, ...] = field(repr=False)


class LawListingError(Exception):
    def __init__(self, code: str, page: int, *, retry_not_before: datetime | None = None) -> None:
        self.code = code
        self.page = page
        self.retry_not_before = retry_not_before
        super().__init__(f"{code}:page_{page}")


def integer(value: object) -> int:
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
        return int(value)
    raise LawParseError("invalid_page_integer")


def parse_list_page(content: bytes) -> LawListPage:
    try:
        payload = json.loads(content)
    except (ValueError, UnicodeError):
        raise LawParseError("invalid_listing_json") from None
    root = payload.get("LawSearch") if isinstance(payload, dict) else None
    if not isinstance(root, dict) or root.get("resultCode") != "00":
        raise LawParseError("invalid_listing_status")
    total = integer(root.get("totalCnt"))
    page = integer(root.get("page"))
    if page < 1:
        raise LawParseError("invalid_page_number")
    raw = root.get("law")
    if total == 0 and (raw is None or raw == []):
        return LawListPage(number=page, total=total, entries=())
    entries = []
    for row in object_rows(raw):
        law_id = required_text(row, "법령ID")
        master_id = required_text(row, "법령일련번호")
        if not all(re.fullmatch(r"[0-9]{1,20}", key) for key in (law_id, master_id)):
            raise LawParseError("invalid_listing_identifier")
        entries.append(
            LawListEntry(
                law_id=law_id,
                master_id=master_id,
                title=required_text(row, "법령명한글"),
                effective_on=law_date(row.get("시행일자")),
                promulgated_on=law_date(row.get("공포일자")),
            )
        )
    return LawListPage(number=page, total=total, entries=tuple(entries))


def collect_law_list(
    client: LawAPI,
    query: str,
    *,
    history: bool = False,
    page_size: int = 100,
    max_pages: int = 20,
    min_interval_seconds: float = 1,
    clock: Callable[[], float] = time.monotonic,
    pause: Callable[[float], None] = time.sleep,
) -> tuple[LawListEntry, ...]:
    if (
        type(max_pages) is not int
        or not 1 <= max_pages <= 100
        or type(page_size) is not int
        or not 1 <= page_size <= 100
        or not math.isfinite(min_interval_seconds)
        or not 0 < min_interval_seconds <= 60
    ):
        raise ValueError("invalid listing budget")
    result: list[LawListEntry] = []
    seen: set[tuple[str, date]] = set()
    expected_total: int | None = None
    next_allowed = clock()
    for number in range(1, max_pages + 1):
        remaining = next_allowed - clock()
        if remaining > 0:
            pause(remaining)
        next_allowed = clock() + min_interval_seconds
        try:
            payload = client.search(query, page=number, display=page_size, history=history)
            page = parse_list_page(payload.content)
        except LawAPIError as error:
            raise LawListingError(
                error.code, number, retry_not_before=error.retry_not_before
            ) from None
        except LawParseError as error:
            raise LawListingError(str(error), number) from None
        if page.number != number:
            raise LawListingError("unexpected_page", number)
        if expected_total is None:
            expected_total = page.total
            if expected_total > max_pages * page_size:
                raise LawListingError("page_budget_exceeded", number)
        if page.total != expected_total:
            raise LawListingError("total_changed", number)
        expected_rows = min(page_size, expected_total - len(result))
        if len(page.entries) != expected_rows:
            raise LawListingError("missing_or_extra_rows", number)
        for entry in page.entries:
            key = (entry.master_id, entry.effective_on)
            if key in seen:
                raise LawListingError("duplicate_version", number)
            seen.add(key)
            result.append(entry)
        if len(result) == expected_total:
            return tuple(result)
    raise LawListingError("page_budget_exceeded", max_pages)
