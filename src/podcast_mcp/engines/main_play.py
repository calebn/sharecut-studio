"""The one place that plays a source span, for an episode that repeats or reorders a part."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Collection
from dataclasses import dataclass, field
from itertools import pairwise

from podcast_mcp.engines.camera_frame import PAD_SOURCE_PREFIXES
from podcast_mcp.engines.room_tone_pads import logged_pad_spans, plays_logged_pad
from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    TimelineSourceSpan,
    clip_plays_lane,
    map_timeline_spans_over_clips,
)
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.models.transcript import TranscriptWord

# Clips cut at one point can overlap by a rounding error; more than this is a repeat.
_REPLAY_SEC = 0.005
# A wordless piece up to this long is a pad or the air of a cut. A longer one can be this
# person listening while somebody else talks.
_AIR_SEC = 1.0


@dataclass(slots=True)
class _Play:
    first: float
    last: float
    heard: float = 0.0
    # The pieces that moved the play on in the source, each further than the one before.
    steps: list[TimelineSourceSpan] = field(default_factory=list)

    def add(self, piece: TimelineSourceSpan) -> None:
        self.last = max(self.last, piece.timeline_end)
        self.heard += piece.source_end - piece.source_start
        if not self.steps or piece.source_end > self.steps[-1].source_end:
            self.steps.append(piece)


def source_span_timeline_bounds(
    timeline: SessionTimeline,
    track_id: str,
    source_start: float,
    source_end: float,
    *,
    default: tuple[float | None, float | None] = (None, None),
) -> tuple[float | None, float | None]:
    """Bounds of the place that plays a source span, with the caller's empty fallback."""
    bounds = main_play(timeline, track_id, source_start, source_end)
    return default if bounds is None else bounds


def main_play(
    timeline: SessionTimeline,
    track_id: str,
    start: float,
    end: float,
    *,
    source_ids: Collection[str | None] | None = None,
    selected: bool = False,
) -> tuple[float, float] | None:
    """The first to the last surviving second of a source span, in one place.

    A copied or moved part makes a span play in several places. These are then the bounds of the
    place that plays most of it, the first of equals, and never reach from one place to the next
    over what plays between them. Room tone and other short pieces without a word never tell two
    places apart: they belong to the sentence around them. So does a retake inside it, when
    ``source_ids`` name the recording.
    """
    project = timeline.project

    def plays_span(clip: Clip) -> bool:
        if source_ids is not None and clip.source_id not in source_ids:
            return False
        if selected:
            return clip.track_id == track_id
        return clip_plays_lane(project, clip, track_id)

    def counts(lo: float, hi: float) -> bool:
        """Whether anything but air plays on the track from ``lo`` to ``hi``."""
        return hi > lo + _REPLAY_SEC and any(
            plays_word(project, track_id, clip, lo, hi)
            or (
                min(hi, clip.timeline_end) - max(lo, clip.timeline_start) > _AIR_SEC
                and not is_room_tone(project, clip)
            )
            for clip in timeline.clips_near(lo, hi)
            if clip.timeline_start < hi and clip.timeline_end > lo and plays_span(clip)
        )

    def goes_back(play: _Play, piece: TimelineSourceSpan) -> bool:
        """Whether ``piece`` says again what ``play`` said, or something from before it."""
        behind = [s for s in play.steps if s.source_end > piece.source_start + _REPLAY_SEC]
        return (
            bool(behind)
            and counts(piece.timeline_start, piece.timeline_end)
            and any(counts(step.timeline_start, step.timeline_end) for step in behind)
        )

    plays: list[_Play] = []
    for piece in timeline.source_pieces(
        track_id, start, end, source_ids=source_ids, selected=selected
    ):
        if not plays or counts(plays[-1].last, piece.timeline_start) or goes_back(plays[-1], piece):
            plays.append(_Play(piece.timeline_start, piece.timeline_end))
        plays[-1].add(piece)
    if not plays:
        return None
    best = max(plays, key=lambda play: round(play.heard, 6))
    return float(best.first), float(best.last)


def is_room_tone(project: EpisodeProject, clip: Clip) -> bool:
    """Whether ``clip`` is a pad, by its source or by the edit that logged it."""
    return (clip.source_id or "").startswith(PAD_SOURCE_PREFIXES) or plays_logged_pad(
        clip, logged_pad_spans(project, clip.track_id)
    )


def plays_word(project: EpisodeProject, track_id: str, clip: Clip, lo: float, hi: float) -> bool:
    """Whether the middle of a kept word of ``clip`` plays from ``lo`` to ``hi``."""

    def middle(word: TranscriptWord) -> float:
        return float(word.start + word.end) / 2

    transcript = project.transcript_for_source(track_id, clip.source_id)
    if transcript is None:
        return False
    words = transcript.words
    for start, end in map_timeline_spans_over_clips([clip], [(lo, hi)]):
        for index in range(bisect_left(words, float(start), key=middle), len(words)):
            if middle(words[index]) >= end:
                break
            if not words[index].suppressed:
                return True
    return False


def main_line(
    timeline: SessionTimeline, track_id: str, *, source_ids: Collection[str | None]
) -> SessionTimeline | None:
    """The episode with only the clips that play a recording forwards, or ``None`` if all do.

    Of a track that repeats a part or plays it out of order, this is the chain of clips that
    never goes back in the recording and plays the most of it: the episode without its teaser.
    ``source_ids`` name one recording, since another one counts its own seconds.
    """
    project = timeline.project
    lane = sorted(
        (
            clip
            for clip in project.clips
            if clip.source_id in source_ids and clip_plays_lane(project, clip, track_id)
        ),
        key=lambda clip: (clip.timeline_start, clip.source_start),
    )
    if all(b.source_start >= a.source_end - _REPLAY_SEC for a, b in pairwise(lane)):
        return None
    # The best chain up to each source second: `ends` rise, and so do the seconds they play.
    ends: list[float] = []
    chains: list[tuple[float, int]] = []
    before: list[int] = []
    for index, clip in enumerate(lane):
        at = bisect_right(ends, clip.source_start + _REPLAY_SEC)
        heard, previous = chains[at - 1] if at else (0.0, -1)
        heard += clip.source_end - clip.source_start
        before.append(previous)
        at = bisect_left(ends, clip.source_end)
        if at < len(ends) and ends[at] == clip.source_end and chains[at][0] >= heard:
            continue
        if at and chains[at - 1][0] >= heard:
            continue
        last = at
        while last < len(ends) and chains[last][0] <= heard:
            last += 1
        ends[at:last] = [clip.source_end]
        chains[at:last] = [(heard, index)]
    kept, index = set(), chains[-1][1]
    while index >= 0:
        kept.add(id(lane[index]))
        index = before[index]
    return SessionTimeline(
        project.model_copy(
            update={
                "timeline": project.timeline.model_copy(
                    update={"clips": [clip for clip in lane if id(clip) in kept]}
                )
            }
        )
    )
