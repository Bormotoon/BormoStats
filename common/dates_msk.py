"""Moscow calendar date and Wildberries timestamp helpers.

Russian marketplaces (WB, Ozon, Yandex Market) report business dates and naive
wall-clock timestamps in Europe/Moscow (UTC+03:00). Converting ISO strings with
``+03:00`` to UTC before calling ``.date()`` shifts midnight ``YYYY-MM-DDT00:00:00+03:00``
back to the previous day (including rolling the 1st of a month into the previous month).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from dateutil import parser as dateutil_parser

MOSCOW_TZ = ZoneInfo("Europe/Moscow")


def moscow_today() -> date:
    """Return the current calendar date in Europe/Moscow."""
    return datetime.now(MOSCOW_TZ).date()


def to_moscow_date(value: Any) -> date | None:
    """Extract the calendar date in Europe/Moscow without shifting ``+03:00`` to UTC.

    Accepts ``date``, ``datetime``, or ISO-8601 strings (``YYYY-MM-DD``,
    ``2026-12-01T00:00:00+03:00``, ``2026-11-30T21:00:00Z``). Naive timestamps are
    interpreted as Europe/Moscow wall-clock time.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.date()
        return value.astimezone(MOSCOW_TZ).date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        # Fast path for plain YYYY-MM-DD
        if len(cleaned) == 10 and cleaned[4] == "-" and cleaned[7] == "-":
            try:
                return date.fromisoformat(cleaned)
            except ValueError:
                return None
        try:
            dt = dateutil_parser.isoparse(cleaned)
        except ValueError:
            try:
                return date.fromisoformat(cleaned[:10])
            except ValueError:
                return None
        if dt.tzinfo is None:
            return dt.date()
        return dt.astimezone(MOSCOW_TZ).date()
    return None


def parse_wb_moscow_ts(value: str | datetime | None) -> datetime | None:
    """Parse a WB timestamp (naive = Europe/Moscow wall-clock) and convert to aware UTC."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        cleaned = value.strip()
        if not cleaned:
            return None
        dt = dateutil_parser.isoparse(cleaned)
    else:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=MOSCOW_TZ)
    return dt.astimezone(UTC)


def next_updated_at(existing_updated_at: datetime | None) -> datetime:
    """Return a strictly increasing UTC DateTime (1s granularity) for ReplacingMergeTree."""
    now = datetime.now(UTC).replace(microsecond=0)
    if existing_updated_at is not None:
        base = existing_updated_at.replace(microsecond=0)
        if base.tzinfo is None:
            base = base.replace(tzinfo=UTC)
        if now <= base:
            return base + timedelta(seconds=1)
    return now
