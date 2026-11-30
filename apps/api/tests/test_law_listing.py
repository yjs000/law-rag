import json
from unittest.mock import MagicMock

import pytest

from law_rag_api.law_api import LawAPIError, LawPayload
from law_rag_api.law_listing import LawListingError, collect_law_list


def page(number: int, total: int, ids: list[str]) -> LawPayload:
    rows = [
        {
            "법령ID": identifier,
            "법령일련번호": identifier,
            "법령명한글": "구조 검사용 예시",
            "시행일자": "20260101",
            "공포일자": "20251231",
        }
        for identifier in ids
    ]
    root = {"resultCode": "00", "page": str(number), "totalCnt": str(total)}
    if rows:
        root["law"] = rows[0] if len(rows) == 1 else rows
    return LawPayload(json.dumps({"LawSearch": root}).encode(), "JSON")


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.waits = []

    def read(self) -> float:
        return self.now

    def pause(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds


def test_complete_multi_page_listing_observes_spacing() -> None:
    client = MagicMock()
    client.search.side_effect = [page(1, 3, ["1", "2"]), page(2, 3, ["3"])]
    clock = Clock()
    result = collect_law_list(client, "태양광", page_size=2, clock=clock.read, pause=clock.pause)
    assert [row.master_id for row in result] == ["1", "2", "3"]
    assert client.search.call_count == 2
    assert clock.waits == [1]


def test_empty_result_needs_no_second_call() -> None:
    client = MagicMock()
    client.search.return_value = page(1, 0, [])
    assert collect_law_list(client, "없는 검색어") == ()
    assert client.search.call_count == 1


@pytest.mark.parametrize(
    "second,code",
    [
        (page(2, 3, ["2"]), "duplicate_version"),
        (page(2, 3, []), "invalid_rows"),
        (page(2, 4, ["3", "4"]), "total_changed"),
        (page(1, 3, ["3"]), "unexpected_page"),
        (page(2, 3, ["3", "4"]), "missing_or_extra_rows"),
        (LawAPIError("rate_limited"), "rate_limited"),
        (LawAPIError("timeout"), "timeout"),
    ],
)
def test_incomplete_or_inconsistent_listing_is_never_success(second, code) -> None:
    client = MagicMock()
    client.search.side_effect = [page(1, 3, ["1", "2"]), second]
    clock = Clock()
    with pytest.raises(LawListingError) as error:
        collect_law_list(client, "태양광", page_size=2, clock=clock.read, pause=clock.pause)
    assert error.value.code == code
    assert error.value.page == 2
    assert client.search.call_count == 2


def test_page_budget_fails_before_unbounded_collection() -> None:
    client = MagicMock()
    client.search.return_value = page(1, 1000, ["1"])
    with pytest.raises(LawListingError, match="page_budget_exceeded"):
        collect_law_list(client, "태양광", page_size=1, max_pages=2)
    assert client.search.call_count == 1


@pytest.mark.parametrize(
    "budget",
    [
        {"max_pages": 0},
        {"max_pages": True},
        {"page_size": 101},
        {"min_interval_seconds": 0},
        {"min_interval_seconds": float("nan")},
    ],
)
def test_invalid_budgets_do_not_call_network(budget) -> None:
    client = MagicMock()
    with pytest.raises(ValueError):
        collect_law_list(client, "태양광", **budget)
    client.search.assert_not_called()
