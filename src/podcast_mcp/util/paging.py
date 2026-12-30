"""One way to give a long list in parts, for every tool that answers an assistant."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TypeVar

from typing_extensions import TypedDict

from podcast_mcp.util.coded_error import CodedValueError

_T = TypeVar("_T")


class Page(TypedDict):
    """Where a part of a list stands: ``next_offset`` goes on, and is null on the last part."""

    total: int
    truncated: bool
    next_offset: int | None


def page_of(
    rows: Sequence[_T], *, offset: int, limit: int, limit_name: str = "limit"
) -> tuple[Sequence[_T], Page]:
    """``limit`` of ``rows`` from ``offset`` on, and where that leaves the reader."""
    for name, value in (("offset", offset), (limit_name, limit)):
        if value < 0:
            raise CodedValueError(f"{name} must be 0 or more, got {value}.", code="out_of_range")
    end = offset + limit
    more = end < len(rows)
    return rows[offset:end], {
        "total": len(rows),
        "truncated": more,
        "next_offset": end if more and limit else None,
    }


def rows_that_fit(
    rows: Iterable[tuple[float, int]], *, since: float, budget: int
) -> tuple[int, float | None]:
    """How many ``rows`` (start and size, sorted by start) fit, and the second to go on from.

    That second is always after ``since``, so a reader who follows it gets to the end, however
    many rows start or overlap there.
    """
    used = fits = 0
    for start, size in rows:
        used += size
        if used > budget and fits and (go_on := _whole_ms(start)) > since:
            return fits, go_on
        fits += 1
    return fits, None


def _whole_ms(second: float) -> float:
    return int(second * 1000) / 1000
