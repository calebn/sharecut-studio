"""The one place that plays a source span, for an episode that repeats or reorders a part."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field
from itertools import accumulate, pairwise

from podcast_mcp.engines.camera_frame import PAD_SOURCE_PREFIXES
from podcast_mcp.engines.room_tone_pads import logged_pad_spans, plays_logged_pad
from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    TimelineSourceSpan,
    map_timeline_spans_over_clips,
    word_source_span,
)
from podcast_mcp.models import Clip, EpisodeProject, ReinsertClips
from podcast_mcp.models.transcript import TranscriptWord
from podcast_mcp.util.batch_scope import frozen
from podcast_mcp.util.intervals import merge_intervals

# Clips cut at one point can overlap by a rounding error; more than this is a repeat.
_REPLAY_SEC = 0.005
# Clips cut at one point can also leave a hole this small.
_HOLE_SEC = 0.0001
# A clip that plays less than this besides what was cut is all cut.
_LEFT_SEC = 0.0005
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
    pieces: list[TimelineSourceSpan] = field(default_factory=list)

    def add(self, piece: TimelineSourceSpan) -> None:
        self.pieces.append(piece)
        self.last = max(self.last, piece.timeline_end)
        self.heard += piece.source_end - piece.source_start
        if not self.steps or piece.source_end > self.steps[-1].source_end:
            self.steps.append(piece)

    def word(self, start: float, end: float) -> tuple[float, float, float] | None:
        """Where it plays a word: its start and end beside its middle, and its last end."""
        middle = (start + end) / 2
        holds = (
            i
            for i, piece in enumerate(self.pieces)
            if piece.source_start - _HOLE_SEC <= middle < piece.source_end + _HOLE_SEC
        )
        if (at := next(holds, None)) is None:
            return None
        there = [_within(piece, start, end) for piece in self.pieces]
        lo, hi = there[at] or (float(self.pieces[at].timeline_start),) * 2
        return (
            min([lo, *(span[0] for span in there[:at] if span)]),
            hi,
            max([hi, *(span[1] for span in there[at:] if span)]),
        )


def _within(piece: TimelineSourceSpan, start: float, end: float) -> tuple[float, float] | None:
    """Where *piece* plays its part of a source span."""
    lo, hi = max(start, piece.source_start), min(end, piece.source_end)
    return (piece.timeline_at(lo), piece.timeline_at(hi)) if hi > lo else None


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
    """The place that plays most of a source span, the first of equals."""
    plays = _plays(timeline, track_id, start, end, source_ids=source_ids, selected=selected)
    if not plays:
        return None
    best = max(plays, key=lambda play: round(play.heard, 6))
    return float(best.first), float(best.last)


def phrase_plays(
    timeline: SessionTimeline,
    track_id: str,
    words: Sequence[TranscriptWord],
    *,
    source_ids: Collection[str | None] | None = None,
    pause: float,
) -> tuple[list[tuple[float, float]], bool]:
    """Where all of *words* play one after another, in order, and whether each plays at all.

    A word plays where its middle does. More than *pause* seconds between two of them, in the
    show, makes them no phrase there.
    """
    spans = [word_source_span(word.start, word.end) for word in words]
    first, last = min(lo for lo, _ in spans), max(hi for _, hi in spans)
    heard: set[int] = set()
    found: list[tuple[float, float]] = []
    for play in _plays(timeline, track_id, first, last, source_ids=source_ids, selected=False):
        there = [play.word(lo, hi) for lo, hi in spans]
        whole = [word for word in there if word is not None]
        heard.update(i for i, word in enumerate(there) if word is not None)
        if len(whole) == len(spans) and all(b[0] - a[1] <= pause for a, b in pairwise(whole)):
            found.append((whole[0][0], max(word[2] for word in whole)))
    return found, len(heard) == len(spans)


def _plays(
    timeline: SessionTimeline,
    track_id: str,
    start: float,
    end: float,
    *,
    source_ids: Collection[str | None] | None,
    selected: bool,
) -> list[_Play]:
    """The first to the last surviving second of a source span, for each place that plays it.

    A copied or moved part makes a span play in several places. The bounds of one never reach to
    the next over what plays between them. Room tone and other short pieces without a word never tell two
    places apart: they belong to the sentence around them. So does a retake inside it, when
    ``source_ids`` name the recording.
    """
    project = timeline.project
    plays_lane = timeline.lane_player()

    def plays_span(clip: Clip) -> bool:
        if source_ids is not None and clip.source_id not in source_ids:
            return False
        if selected:
            return clip.track_id == track_id
        return plays_lane(clip, track_id)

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
    return plays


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


def _cut_before(removed: Iterable[Clip]) -> Callable[[float], float]:
    """How many of the source seconds in ``removed`` lie before a source second."""
    spans = merge_intervals((clip.source_start, clip.source_end) for clip in removed)
    ends = [end for _, end in spans]
    totals = [0.0, *accumulate(end - start for start, end in spans)]

    def before(second: float) -> float:
        at = bisect_right(ends, second)
        return totals[at] + (max(second - spans[at][0], 0.0) if at < len(spans) else 0.0)

    return before


def _tied(seconds: float) -> float:
    """Whole milliseconds, with a sum's float error off first: it could tip half of one."""
    return round(round(seconds, 9), 3)


def _compute_main_line(
    timeline: SessionTimeline, track_id: str, *, source_ids: Collection[str | None]
) -> SessionTimeline | None:
    project = timeline.project
    plays = timeline.lane_player()
    lane = sorted(
        (clip for clip in project.clips if clip.source_id in source_ids and plays(clip, track_id)),
        key=lambda clip: (clip.timeline_start, clip.source_start),
    )
    if all(b.source_start >= a.source_end - _REPLAY_SEC for a, b in pairwise(lane)):
        return None
    cut_before = _cut_before(
        clip
        for record in project.editorial.edit_log
        if isinstance(record.inverse, ReinsertClips)
        for seam in record.inverse.tracks
        for clip in seam.removed
        if clip.source_id in source_ids and plays(clip, track_id)
    )
    # The best chain up to each source second: `ends` rise, and so do the seconds they play.
    # All of a passage can count as cut, once a copy of it was. Such clips only decide a tie.
    ends: list[float] = []
    chains: list[tuple[tuple[float, float], int]] = []
    before: list[int] = []
    sums: list[tuple[float, float]] = []
    for index, clip in enumerate(lane):
        at = bisect_right(ends, clip.source_start + _REPLAY_SEC)
        previous = chains[at - 1][1] if at else -1
        played, cut = sums[previous] if at else (0.0, 0.0)
        whole = clip.source_end - clip.source_start
        left = whole - (cut_before(clip.source_end) - cut_before(clip.source_start))
        sums.append((played + left, cut) if left >= _LEFT_SEC else (played, cut + whole))
        heard = (_tied(sums[-1][0]), _tied(sums[-1][1]))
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
                    update={
                        "clips": [
                            clip
                            for clip in project.clips
                            if id(clip) in kept or not plays(clip, track_id)
                        ]
                    }
                )
            }
        )
    )


def main_line(
    timeline: SessionTimeline, track_id: str, *, source_ids: Collection[str | None]
) -> SessionTimeline | None:
    """The episode without the clips that repeat or reorder a recording, ``None`` if none do.

    Of a track that repeats a part or plays it out of order, this is the chain of clips that
    never goes back in the recording and plays the most of it: the episode without its teaser.
    A copy that still plays what a cut took out counts no more than the part that was cut.
    ``source_ids`` name one recording, since another one counts its own seconds.
    """
    project = timeline.project
    source_key = frozenset(source_ids)
    return frozen(
        (
            "main_line",
            id(project),
            id(project.timeline),
            id(project.clips),
            len(project.clips),
            len(project.editorial.edit_log),
            track_id,
            source_key,
        ),
        lambda: _compute_main_line(timeline, track_id, source_ids=source_key),
        keep=project,
    )
