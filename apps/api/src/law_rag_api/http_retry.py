"""Parse Retry-After without retaining provider headers or error bodies."""

import re
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime


def retry_after_time(value: str | None, now: datetime) -> datetime | None:
    if value is None:
        return None
    value = value.strip()
    if re.fullmatch(r"[0-9]+", value):
        try:
            return now + timedelta(seconds=int(value))
        except (ValueError, OverflowError):
            return datetime.max.replace(tzinfo=UTC)
    try:
        result = parsedate_to_datetime(value)
        return max(now, result.astimezone(UTC)) if result.tzinfo else None
    except (TypeError, ValueError, OverflowError):
        return None
