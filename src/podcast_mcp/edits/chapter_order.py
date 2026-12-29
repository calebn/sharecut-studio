"""The order of chapters that come back with a restored cut."""

from __future__ import annotations

from collections.abc import Sequence

from podcast_mcp.models import ChapterMarker

_ANCHOR_EPS = 1e-6


def _index_by_time(chapters: Sequence[ChapterMarker], at_time: float) -> int:
    return next((i for i, ch in enumerate(chapters) if ch.time > at_time), len(chapters))


def chapter_insert_index(chapters: Sequence[ChapterMarker], preferred: int, at_time: float) -> int:
    idx = min(preferred, len(chapters))
    left_ok = idx == 0 or chapters[idx - 1].time <= at_time + _ANCHOR_EPS
    right_ok = idx == len(chapters) or at_time <= chapters[idx].time + _ANCHOR_EPS
    return idx if left_ok and right_ok else _index_by_time(chapters, at_time)


def reposition_moved_chapters(
    chapters: list[ChapterMarker],
    moved_indices_list: Sequence[int],
    before_times: Sequence[float],
) -> None:
    """Reorder only moved chapters that crossed an untouched neighbour during restore."""
    moved_indices = set(moved_indices_list)
    untouched = [
        (idx, before_times[idx], ch.time)
        for idx, ch in enumerate(chapters)
        if idx not in moved_indices
    ]
    crossed: list[ChapterMarker] = []
    drop_indices: list[int] = []
    for i in moved_indices_list:
        ch = chapters[i]
        ch_before = before_times[i]
        crossed_untouched = any(
            (idx < i and ut_before <= ch_before + _ANCHOR_EPS and ut > ch.time + _ANCHOR_EPS)
            or (idx > i and ut_before >= ch_before - _ANCHOR_EPS and ut < ch.time - _ANCHOR_EPS)
            for idx, ut_before, ut in untouched
        )
        if crossed_untouched:
            crossed.append(ch)
            drop_indices.append(i)
    for i in sorted(drop_indices, reverse=True):
        chapters.pop(i)
    for ch in crossed:
        chapters.insert(_index_by_time(chapters, ch.time), ch)
