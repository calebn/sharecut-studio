"""When a link or an approval stops working, from what the host typed.

Decided once, when it is made: the registry stores a UTC moment, so what the page shows and what
the server enforces are the same one, wherever either runs.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime, time, timedelta
from typing import Any

from podcast_mcp.services.collaboration.share_registry import parse_iso, utc_now
from podcast_mcp.util.coded_error import CodedValueError


def _moment(text: str) -> datetime:
    try:
        day = date.fromisoformat(text)
    except ValueError:
        # No zone means this computer's local time, for a time as for a date.
        return datetime.fromisoformat(text).astimezone(UTC)
    if day.year == date.max.year:  # "never": the next midnight can be past what a date holds
        return datetime.combine(day, time.min, UTC)
    return datetime.combine(day + timedelta(days=1), time.min).astimezone(UTC)


def _utc_z(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def resolve_expires_at(expires_at: str | None, *, now: datetime | None = None) -> str | None:
    """The moment *expires_at* means, as UTC with a ``Z``; None when there is none.

    A time with a zone is that moment. A time without one is this computer's local time, and a
    date alone lasts through that day here. A moment that has passed is refused.
    """
    if expires_at is None:
        return None
    try:
        moment = _moment(expires_at.strip())
    except (ValueError, OverflowError, OSError) as exc:
        raise CodedValueError(
            f"expires_at must be ISO 8601, got {expires_at!r}. Pass a date such as 2031-12-31, "
            "which lasts through that day, or a time such as 2031-12-31T18:00:00-07:00.",
            code="expires_at_invalid",
        ) from exc
    if moment <= (now or utc_now()):
        raise CodedValueError(
            f"expires_at has already passed: {expires_at!r} is {_utc_z(moment)}. "
            "Pass a later time, or leave it out for no expiry.",
            code="expires_at_passed",
        )
    return _utc_z(moment)


def kept_expires_at(row: Mapping[str, Any]) -> str | None:
    """The expiry of a stored link, for a link made in its place.

    A link stored before expiries were resolved can lack a zone, and has always ended at that time
    in UTC, so it must not be read as local time now.
    """
    moment = parse_iso(row.get("expires_at"))
    return None if moment is None else _utc_z(moment.astimezone(UTC))
