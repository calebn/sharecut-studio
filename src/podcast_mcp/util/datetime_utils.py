"""Shared UTC timestamp formatting for persisted records."""

from datetime import UTC, datetime


def now_iso() -> str:
    """Return the current UTC time in the project's ISO 8601 form."""
    return datetime.now(UTC).isoformat()


def file_time_iso(mtime_ns: int) -> str:
    """A file time as an ISO 8601 UTC moment, to the second."""
    return datetime.fromtimestamp(mtime_ns // 10**9, UTC).isoformat().replace("+00:00", "Z")
