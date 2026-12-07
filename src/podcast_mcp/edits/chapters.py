from __future__ import annotations

import math
import unicodedata

from podcast_mcp.edits.chapter_rules import TITLE_REQUIRED, chapter_edit_refusal, chapter_title
from podcast_mcp.models import ChapterMarker, EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError


def _valid_time(at_time: float) -> float:
    if isinstance(at_time, bool) or not isinstance(at_time, int | float):
        raise CodedValueError("chapter time must be a number", code="invalid_chapter")
    t = float(at_time)
    if not math.isfinite(t) or t < 0.0:
        raise CodedValueError("chapter time must be finite and >= 0", code="invalid_chapter")
    return t


def validate_chapter_inputs(
    at_time: float,
    title: str,
    *,
    end: float | None = None,
) -> tuple[float, str]:
    """Validate chapter time, optional end, and non-empty stripped title."""
    t = _valid_time(at_time)
    stripped = chapter_title(str(title))
    if not stripped:
        raise CodedValueError("A chapter needs a title", code=TITLE_REQUIRED)
    if end is not None:
        if isinstance(end, bool) or not isinstance(end, int | float):
            raise CodedValueError("chapter end must be a number", code="invalid_chapter")
        e = float(end)
        if not math.isfinite(e) or e < t:
            raise CodedValueError("chapter end must be finite and >= time", code="invalid_chapter")
    return t, stripped


def add_chapter(
    project: EpisodeProject,
    at_time: float,
    title: str,
    *,
    image_url: str | None = None,
) -> ChapterMarker:
    """Add a chapter marker. ``at_time`` is TIMELINE seconds (the deliverable
    clock): chapters ship beside the mastered audio, so callers using a
    transcript search result must pass ``TranscriptMatch.timeline_start``."""
    t, valid_title = validate_chapter_inputs(at_time, title)
    if refusal := chapter_edit_refusal(project.chapters, t, valid_title):
        raise refusal
    ch = ChapterMarker(time=t, title=valid_title, image_url=image_url)
    project.chapters.append(ch)
    project.chapters.sort(key=lambda c: c.time)
    return ch


# Two chapter times this close are one point: chapter times are written to the millisecond.
_SAME_CHAPTER_SEC = 0.001


def _title_key(title: str) -> str:
    return unicodedata.normalize("NFC", title).strip().casefold()


def has_chapter_at(project: EpisodeProject, title: str, at: float) -> bool:
    """True when a chapter with this title (NFC-normalized, stripped, and compared with ``casefold``) is within 1 ms of ``at``."""
    key = _title_key(title)
    return any(
        _title_key(chapter.title) == key and abs(chapter.time - at) <= _SAME_CHAPTER_SEC
        for chapter in project.chapters
    )


def list_chapters(project: EpisodeProject) -> list[ChapterMarker]:
    return list(project.chapters)


def remove_chapter(project: EpisodeProject, title: str) -> bool:
    before = len(project.chapters)
    project.chapters = [c for c in project.chapters if c.title != title]
    return len(project.chapters) < before


def _find_chapter_index(project: EpisodeProject, time: float, title: str) -> int:
    for i, ch in enumerate(project.chapters):
        if ch.title == title and abs(ch.time - time) < 1e-6:
            return i
    raise CodedValueError(f"chapter not found: {title!r} at {time}", code="chapter_not_found")


def update_chapter(
    project: EpisodeProject,
    old_time: float,
    old_title: str,
    *,
    time: float,
    title: str,
) -> ChapterMarker:
    """Update a chapter matched by ``(old_time, old_title)``."""
    idx = _find_chapter_index(project, old_time, old_title)
    t = _valid_time(time)
    title = str(title)
    if refusal := chapter_edit_refusal(project.chapters, t, title, index=idx):
        raise refusal
    old = project.chapters[idx]
    new_title = old.title if title == old.title else chapter_title(title) or old.title
    updated = old.model_copy(update={"time": t, "title": new_title})
    project.chapters[idx] = updated
    project.chapters.sort(key=lambda c: c.time)
    return updated


def delete_chapter(project: EpisodeProject, time: float, title: str) -> bool:
    """Delete the chapter matched by ``(time, title)``."""
    idx = _find_chapter_index(project, time, title)
    project.chapters.pop(idx)
    return True
