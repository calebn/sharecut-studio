from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from itertools import pairwise
from typing import Any

from podcast_mcp.models import ChapterMarker
from podcast_mcp.util.chapter_clock import chapter_clock, chapter_second
from podcast_mcp.util.chapter_title import chapter_title as chapter_title
from podcast_mcp.util.coded_error import CodedValueError

TITLE_REQUIRED = "chapter_title_required"
TIME_TAKEN = "chapter_time_taken"
NOT_FOUND = "chapter_not_found"
AMBIGUOUS = "chapter_ambiguous"
SAME_TIME_SEC = 0.0005
_SQUEEZE_TOLERANCE = 1e-6


def chapter_name(chapter: ChapterMarker) -> str:
    return chapter_title(chapter.title) or "A chapter"


def chapter_in_second(
    chapters: Sequence[ChapterMarker], at: float, *, except_index: int | None = None
) -> ChapterMarker | None:
    second = chapter_second(at)
    for index, chapter in enumerate(chapters):
        if index != except_index and chapter_second(chapter.time) == second:
            return chapter
    return None


def chapter_edit_refusal(
    chapters: Sequence[ChapterMarker], at: float, title: str, *, index: int | None = None
) -> CodedValueError | None:
    old = chapters[index] if index is not None else None
    if not chapter_title(title):
        if old is None:
            return CodedValueError("A chapter needs a title", code=TITLE_REQUIRED)
        kept = chapter_title(old.title)
        if kept:
            return CodedValueError(f"A chapter needs a title. Kept {kept}", code=TITLE_REQUIRED)
    if old is not None and chapter_second(at) == chapter_second(old.time):
        return None
    holder = chapter_in_second(chapters, at, except_index=index)
    if holder is None:
        return None
    return CodedValueError(time_taken_message(holder), code=TIME_TAKEN)


def time_taken_message(holder: ChapterMarker) -> str:
    return f"{chapter_name(holder)} already starts at {chapter_clock(holder.time)}"


def _squeezed(before: Sequence[ChapterMarker], moved: dict[int, float], group: list[int]) -> bool:
    return any(
        moved[j] - moved[i] < (before[j].time - before[i].time) - _SQUEEZE_TOLERANCE
        for i, j in pairwise(group)
    )


def collapse_shared_seconds(
    before: Sequence[ChapterMarker], after: Sequence[float | None]
) -> set[int]:
    moved = {index: at for index, at in enumerate(after) if at is not None}
    groups: dict[int, list[int]] = {}
    for index, at in sorted(moved.items(), key=lambda item: (before[item[0]].time, item[0])):
        groups.setdefault(chapter_second(at), []).append(index)
    drop: set[int] = set()
    for group in groups.values():
        if len(group) < 2 or len({chapter_second(before[i].time) for i in group}) == 1:
            continue
        if _squeezed(before, moved, group):
            keep = max(group, key=lambda i: (moved[i], before[i].time, i))
            drop.update(i for i in group if i != keep)
    return drop


def find_chapter(
    chapters: Sequence[ChapterMarker], title: str, at_time: float | None = None
) -> int:
    matches = [
        index
        for index, chapter in enumerate(chapters)
        if chapter.title == title
        and (at_time is None or abs(chapter.time - at_time) <= SAME_TIME_SEC)
    ]
    if not matches:
        raise CodedValueError(f"No chapter is titled {title}", code=NOT_FOUND)
    if at_time is not None and len(matches) > 1:
        closest = min(abs(chapters[index].time - at_time) for index in matches)
        matches = [index for index in matches if abs(chapters[index].time - at_time) == closest]
    first = chapters[matches[0]].time
    if any(chapters[index].time != first for index in matches):
        clocks = [chapter_clock(chapters[index].time) for index in matches]
        if len(set(clocks)) < len(clocks):
            clocks = [f"{chapters[index].time!r} s" for index in matches]
        raise CodedValueError(
            f"{len(matches)} chapters are titled {title}, at {', '.join(clocks)}. "
            "Pass the time of the one to change.",
            code=AMBIGUOUS,
        )
    return matches[0]


def chapter_update_payload(
    chapters: Sequence[ChapterMarker],
    title: str,
    at_time: float | None,
    new_title: str | None,
    new_time: float | None,
) -> dict[str, Any]:
    if new_title is None and new_time is None:
        raise CodedValueError("Pass new_title, new_time or both", code="invalid_chapter")
    old = chapters[find_chapter(chapters, title, at_time)]
    return {
        "old_time": old.time,
        "old_title": old.title,
        "time": old.time if new_time is None else new_time,
        "title": old.title if new_title is None else new_title,
    }


def dropped_chapter_titles(
    before: Sequence[ChapterMarker], after: Sequence[ChapterMarker]
) -> list[str]:
    """Return raw chapter titles dropped between ``before`` and ``after`` in ``before`` order."""
    remaining = Counter(chapter.title for chapter in before) - Counter(
        chapter.title for chapter in after
    )
    dropped: list[str] = []
    for chapter in before:
        if remaining[chapter.title] > 0:
            dropped.append(chapter.title)
            remaining[chapter.title] -= 1
    return dropped
