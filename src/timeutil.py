"""Time rules for service-ops-bi.

Contract: every input timestamp carries an explicit UTC offset.  Values are
stored as naive UTC DATETIME(6).  A business week is Monday 00:00 to the next
Monday 00:00 in Asia/Shanghai (UTC+08:00, left-closed right-open).  Conversion
to Beijing local time happens exactly once, when UTC is converted for display.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

UTC = timezone.utc
BEIJING = timezone(timedelta(hours=8))
TARGET_MINUTES = {"P1": 60, "P2": 240}


class TimeParseError(ValueError):
    """Raised when a timestamp is malformed or missing an explicit offset."""


def parse_offset_datetime(value: str) -> datetime:
    """Parse an ISO-8601 timestamp with explicit offset into naive UTC.

    Accepts 'Z' or +/-HH:MM offsets.  Naive timestamps are rejected because
    they cannot be attributed to a business week unambiguously.
    """
    if not isinstance(value, str) or not value.strip():
        raise TimeParseError("empty timestamp")
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise TimeParseError(f"invalid ISO-8601 timestamp: {value!r}") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise TimeParseError(f"missing explicit UTC offset: {value!r}")
    utc = parsed.astimezone(UTC).replace(tzinfo=None)
    # DATETIME(6) keeps microseconds; ISO input with more than 6 fractional
    # digits is not expected for this project.
    if utc.microsecond % 1:
        utc = utc.replace(microsecond=0)
    return utc


def to_beijing(utc_dt: datetime) -> datetime:
    return utc_dt.replace(tzinfo=UTC).astimezone(BEIJING).replace(tzinfo=None)


def format_beijing(utc_dt: datetime | None, fmt: str = "%Y-%m-%d %H:%M:%S") -> str | None:
    if utc_dt is None:
        return None
    return to_beijing(utc_dt).strftime(fmt)


def beijing_week_start(utc_dt: datetime) -> date:
    """Return the Monday (Beijing date) of the week containing utc_dt."""
    local_date = to_beijing(utc_dt).date()
    return local_date - timedelta(days=local_date.weekday())


def week_bounds_utc(week_start: date) -> tuple[datetime, datetime]:
    """Return (start_utc, end_utc) for a Beijing week starting on week_start."""
    if week_start.weekday() != 0:
        raise ValueError(f"week_start must be a Monday, got {week_start.isoformat()}")
    local_start = datetime.combine(week_start, time(0, 0, 0))
    start_utc = local_start - timedelta(hours=8)
    return start_utc, start_utc + timedelta(days=7)


def due_at(created_utc: datetime, priority: str) -> datetime:
    return created_utc + timedelta(minutes=TARGET_MINUTES[priority])


def week_end_for(week_start: date) -> date:
    return week_start + timedelta(days=7)


def week_label(week_start: date) -> str:
    return f"{week_start.isoformat()}~{(week_start + timedelta(days=6)).isoformat()}"


def local_text(utc_dt: datetime | None, fmt: str = "%Y-%m-%d %H:%M") -> str | None:
    return format_beijing(utc_dt, fmt)
