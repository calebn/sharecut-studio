"""Whether the times of a part to move, copy or paste are times of the show."""

from __future__ import annotations

import math

from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError

_ROUNDING_SEC = 1e-3


def check_starts_in_the_show(project: EpisodeProject, start: float, end: float) -> None:
    """Refuse a part that begins where nothing plays any more."""
    show_end = _show_end(project)
    if start >= show_end - _ROUNDING_SEC:
        raise _not_in_the_show(start, end, show_end)


def _show_end(project: EpisodeProject) -> float:
    with_clips = {clip.track_id for clip in project.clips}
    # A track without clips plays its whole recording.
    whole = (
        track.media.duration_sec or 0.0
        for track in project.tracks
        if track.media is not None and track.id not in with_clips and not track.timeline_empty
    )
    return max([0.0, *(clip.timeline_end for clip in project.clips), *whole])


def _not_in_the_show(start: float, end: float, show_end: float) -> CodedValueError:
    return CodedValueError(
        f"{_sec(start)} to {_sec(end)} s is not in the show, which runs from 0 to "
        f"{_sec(show_end)} s. Pick a part inside it.",
        code="out_of_range",
    )


def part_of_the_show(
    project: EpisodeProject, start: float, end: float, insert_at: float
) -> tuple[float, float, float]:
    """``start``, ``end`` and ``insert_at`` of a part to move or copy, cut off at the show's end.

    Outside the show there is nothing to take, and a part put there would leave silence before it.
    """
    show_end = _show_end(project)
    if not (math.isfinite(start) and math.isfinite(end)):
        raise CodedValueError(
            "source_start and source_end must be numbers of seconds.", code="out_of_range"
        )
    if end <= start:
        raise CodedValueError(
            "source_end must be after source_start. Pick a source_end later than source_start.",
            code="range_end_before_start",
        )
    if start < 0:
        raise _not_in_the_show(start, end, show_end)
    check_starts_in_the_show(project, start, end)
    check_insert_time(insert_at)
    if insert_at > show_end + _ROUNDING_SEC:
        raise CodedValueError(
            f"insert_at is {_sec(insert_at)} s, after the show ends at {_sec(show_end)} s. "
            "Pick a time up to the end.",
            code="out_of_range",
        )
    return start, min(end, show_end), min(insert_at, show_end)


def check_gap_time(project: EpisodeProject, at: float) -> None:
    """Refuse a gap after the end, which would move nothing."""
    show_end = _show_end(project)
    if not 0 <= at <= show_end + _ROUNDING_SEC:
        raise CodedValueError(
            f"at_time is {_sec(at)} s, and the show runs from 0 to {_sec(show_end)} s. "
            "Pick a time in it.",
            code="out_of_range",
        )


def check_insert_time(at: float) -> None:
    if not math.isfinite(at) or at < 0:
        raise CodedValueError(
            f"insert_at is {_sec(at)}. Pick a time of 0 seconds or later.", code="out_of_range"
        )


def _sec(value: float) -> str:
    """As exact as the check, so the time it names is accepted."""
    return f"{round(value, 3)}".removesuffix(".0")
