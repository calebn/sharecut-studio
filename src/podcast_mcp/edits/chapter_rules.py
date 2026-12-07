from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from podcast_mcp.models import ChapterMarker
from podcast_mcp.util.chapter_clock import chapter_clock, chapter_second
from podcast_mcp.util.coded_error import CodedValueError

TITLE_REQUIRED = "chapter_title_required"
TIME_TAKEN = "chapter_time_taken"
NOT_FOUND = "chapter_not_found"
AMBIGUOUS = "chapter_ambiguous"
SAME_TIME_SEC = 0.0005


def chapter_name(chapter: ChapterMarker) -> str:
    return chapter.title.strip() or "A chapter"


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
    if not title.strip():
        if old is None:
            return CodedValueError("A chapter needs a title", code=TITLE_REQUIRED)
        kept = old.title.strip()
        if kept:
            return CodedValueError(f"A chapter needs a title. Kept {kept}", code=TITLE_REQUIRED)
    if old is not None and chapter_second(at) == chapter_second(old.time):
        return None
    holder = chapter_in_second(chapters, at, except_index=index)
    if holder is None:
        return None
    return CodedValueError(
        f"{chapter_name(holder)} already starts at {chapter_clock(holder.time)}",
        code=TIME_TAKEN,
    )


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
    if len(matches) > 1:
        raise CodedValueError(
            f"{len(matches)} chapters are titled {title}. Pass the time of the one to change.",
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
