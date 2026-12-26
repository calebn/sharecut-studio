"""Close the hole a discarded take leaves, and keep the edits of the takes around it."""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.chapter_rules import collapse_shared_seconds
from podcast_mcp.edits.session_gap import close_session_gap
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.services.record.landing_edits import session_edits
from podcast_mcp.services.record.landing_math import record_source_prefix
from podcast_mcp.services.record.landing_plan import RecordedTakes


@dataclass(frozen=True)
class TakeRange:
    """Where a take plays now, up to where the *later* takes begin."""

    start: float
    end: float
    pause: float
    """Where the take has stopped, so the pause before the next one begins."""
    later: frozenset[int]


def take_range(
    project: EpisodeProject,
    inputs: RecordedTakes,
    session_id: str,
    take: int,
    *,
    defaults: EffectiveConfig,
) -> TakeRange | None:
    """None for the last take, and for a session that isn't at the end of the episode."""
    later = frozenset(other for other in inputs.offsets if other > take)
    if inputs.snap.target.kind != "end" or take not in inputs.offsets or not later:
        return None
    own = _clips(project, session_id, {take})
    pause = max((clip.timeline_end for clip in own), default=0.0)
    edits = session_edits(project, inputs, session_id, (), defaults=defaults)
    if edits is not None:
        start, end = edits.places([inputs.offsets[take], inputs.offsets[min(later)]])
        if start is not None and end is not None:
            return TakeRange(start, end, pause, later)
    # Somebody moved the takes, or their clocks were corrected: go by the clips.
    after = _clips(project, session_id, later)
    if not own or not after:
        return None
    return TakeRange(_begin(own), _begin(after), pause, later)


def close_take_range(
    project: EpisodeProject, session_id: str, gone: TakeRange, *, defaults: EffectiveConfig
) -> bool:
    """Move what comes after the dropped take up to where that began.

    Other audio in the range, like music, keeps everything in its place.
    """
    after = _clips(project, session_id, gone.later)
    # Line up can have moved one person up a little: the pause before the take gives that back.
    end = _begin(clip for clip in after if clip.timeline_start >= gone.start)
    ahead = [
        c.timeline_end
        for c in project.clips
        if c.timeline_start < gone.start and c.timeline_end <= gone.start + SPAN_EPS_S
    ]
    # A pause that was cut out has nothing to give.
    start = max(gone.start - max(0.0, gone.end - end), max(ahead, default=0.0))
    end = min(end, gone.end)
    before = project.editorial.chapters
    pause = min(gone.pause, end)  # A copy of the take can play later on.
    tracks = [track.id for track in project.tracks]
    if not close_session_gap(project, start, end, tracks, defaults=defaults):
        return False
    chapters = project.editorial.chapters
    times = [
        None if start <= old.time < pause else new.time
        for old, new in zip(before, chapters, strict=True)
    ]
    gone_too = collapse_shared_seconds(before, times)
    project.editorial.chapters = [
        chapter
        for index, chapter in enumerate(chapters)
        if times[index] is not None and index not in gone_too
    ]
    return True


def _clips(project: EpisodeProject, session_id: str, takes: Collection[int]) -> list[Clip]:
    prefixes = tuple(f"{record_source_prefix(session_id)}{take}-" for take in takes)
    return [clip for clip in project.clips if (clip.source_id or "").startswith(prefixes)]


def _begin(clips: Iterable[Clip]) -> float:
    return min((clip.timeline_start for clip in clips), default=math.inf)
