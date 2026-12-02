"""Reference-date policy without database/provider access or inferred user facts."""

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal
from zoneinfo import ZoneInfo

from .contracts import QuestionRequest

# Verified official source IDs of the initial solar corpus. Additional sources
# require collection/validation; arbitrary user/model source lists are not accepted.
SOLAR_SOURCE_IDS = ("000299", "003325", "009474", "001854", "004692", "008038", "002118", "013718")
TemporalIntent = Literal["current", "past", "uncertain"]
DateBasis = Literal["explicit_as_of", "event_date", "current_date", "collected_data"]

_PAST_OR_DATE_HINT = re.compile(
    r"과거|예전|당시|작년|재작년|지난\s*(?:해|달|월)|수년\s*전|몇\s*년\s*전|"
    r"[0-9]+\s*(?:년|개월|달|일)\s*전|(?:19|20)[0-9]{2}\s*년|"
    r"[12][0-9]{3}[-./][0-9]{1,2}[-./][0-9]{1,2}"
)


@dataclass(frozen=True)
class SearchConditions:
    query: str = field(repr=False)
    as_of: date
    reference_day: date
    mode: Literal["current", "historical", "collected"]
    date_basis: DateBasis
    purpose: Literal["self_consumption", "generation_business"] | None
    region: str | None = field(repr=False)
    source_ids: tuple[str, ...] = SOLAR_SOURCE_IDS
    reference_source_keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class ClarificationPlan:
    as_of: date
    reason: Literal["event_date_required", "conflicting_dates"]
    question: str


@dataclass(frozen=True)
class UnsupportedDatePlan:
    as_of: date
    reason: Literal["future_date"] = "future_date"


type SearchPlan = SearchConditions | ClarificationPlan | UnsupportedDatePlan


def plan_search(
    request: QuestionRequest,
    *,
    now: datetime,
    temporal_intent: TemporalIntent | None = None,
    collected_on: date | None = None,
) -> SearchPlan:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("reference_clock_requires_timezone")
    if temporal_intent not in {None, "current", "past", "uncertain"}:
        raise ValueError("invalid_temporal_intent")
    today = now.astimezone(ZoneInfo("Asia/Seoul")).date()
    basis: DateBasis
    if request.as_of and request.event_date and request.as_of != request.event_date:
        return ClarificationPlan(
            request.as_of,
            "conflicting_dates",
            "사건이 있었던 날짜와 입력한 기준일이 다릅니다. 어느 시점의 법률을 확인할까요?",
        )
    if request.as_of is not None:
        target, basis = request.as_of, "explicit_as_of"
    elif request.event_date is not None:
        target, basis = request.event_date, "event_date"
    else:
        # This is a conservative guard, not a complete language/date parser.
        # A later model assessment may request clarification but cannot invent dates.
        if temporal_intent in {"past", "uncertain"} or _PAST_OR_DATE_HINT.search(request.question):
            return ClarificationPlan(
                today,
                "event_date_required",
                "설치·허가·행위가 있었던 날짜는 언제인가요? "
                "정확한 날짜를 모르면 그 점도 알려 주세요.",
            )
        target, basis = (
            (collected_on, "collected_data") if collected_on else (today, "current_date")
        )
    if target > today:
        return UnsupportedDatePlan(target)
    return SearchConditions(
        request.question,
        target,
        today,
        "collected"
        if basis == "collected_data"
        else "current"
        if target == today
        else "historical",
        basis,
        request.purpose,
        request.region,
    )


def version_covers_date(
    conditions: SearchConditions,
    *,
    source_id: str,
    effective_from: date,
    effective_until: date | None,
    verified_current_on: date | None,
) -> bool:
    """Collected snapshots do not assert continuing real-world applicability."""
    if source_id not in conditions.source_ids or effective_from > conditions.as_of:
        return False
    if effective_until is not None:
        return effective_from <= effective_until and conditions.as_of <= effective_until
    return observation_covers_date(conditions, verified_current_on)


def observation_covers_date(conditions: SearchConditions, observed_on: date | None) -> bool:
    if conditions.mode == "collected":
        return observed_on is not None and observed_on <= conditions.as_of
    return observed_on == conditions.as_of
