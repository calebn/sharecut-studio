"""How much of each word gap still plays beyond a target, as timeline spans to cut."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from itertools import pairwise

from podcast_mcp.engines.main_play import is_room_tone, plays_word
from podcast_mcp.engines.session_timeline import SessionTimeline, TimelineSourceSpan
from podcast_mcp.models.transcript import TranscriptWord
from podcast_mcp.util.intervals import merge_intervals
from podcast_mcp.util.timebase import SourceSec

_EPS = 1e-6


def pause_excess(
    timeline: SessionTimeline, track_id: str, words: Sequence[TranscriptWord], max_gap_sec: float
) -> Iterator[tuple[float, float]]:
    """The spans that bring every played pause between ``words`` down to ``max_gap_sec``.

    What a pause plays counts, not its length in the recording: an earlier cut may have
    shortened it already. The end of the pause stays.
    """
    gaps = [
        (SourceSec(word.end), SourceSec(after.start))
        for word, after in pairwise(words)
        if after.start - word.end > max_gap_sec
    ]
    for gap, played in zip(gaps, timeline.map_source_spans(track_id, gaps), strict=True):
        pauses = [[(float(s), float(e)) for s, e in played]]
        if len(played) > 1:
            pauses = _pauses(timeline, track_id, *gap)
        for pieces in pauses:
            excess = sum(end - start for start, end in pieces) - max_gap_sec
            for start, end in pieces:
                if excess <= _EPS:
                    break
                # Below zero, a target asks for more than the pause, past its end.
                yield (
                    start,
                    start + excess if (start, end) == pieces[-1] else min(end, start + excess),
                )
                excess -= end - start


def _pauses(
    timeline: SessionTimeline, track_id: str, start: float, end: float
) -> list[list[tuple[float, float]]]:
    """The pieces a gap plays in, one list for each place that plays it.

    Pieces with no word between them are one pause, whatever is there: the hole of a timing step
    or an inserted gap, or a room tone pad, which counts too. A copy starts the gap again.
    """
    pauses: list[list[tuple[float, float]]] = []
    last: TimelineSourceSpan | None = None

    def something_plays(before: TimelineSourceSpan, after: TimelineSourceSpan) -> bool:
        return any(
            clip.track_id == track_id
            and plays_word(
                timeline.project, track_id, clip, before.timeline_end, after.timeline_start
            )
            for clip in timeline.clips_near(before.timeline_end, after.timeline_start)
        )

    def room_tone(lo: float, hi: float) -> list[tuple[float, float]]:
        return merge_intervals(
            (max(lo, clip.timeline_start), min(hi, clip.timeline_end))
            for clip in timeline.clips_near(lo, hi)
            if clip.track_id == track_id
            and min(hi, clip.timeline_end) > max(lo, clip.timeline_start) + _EPS
            and is_room_tone(timeline.project, clip)
        )

    for piece in timeline.source_pieces(track_id, start, end):
        lo, hi = float(piece.timeline_start), float(piece.timeline_end)
        # Clips that overlap in a crossfade play their shared seconds together, not again.
        shared = 0.0 if last is None else max(0.0, last.timeline_end - lo)
        if (
            last is None
            or piece.source_start < last.source_end - shared - _EPS
            or something_plays(last, piece)
        ):
            pauses.append([(lo, hi)])
        elif lo <= pauses[-1][-1][1] + _EPS:
            pauses[-1][-1] = (pauses[-1][-1][0], max(hi, pauses[-1][-1][1]))
        else:
            pauses[-1] += [*room_tone(pauses[-1][-1][1], lo), (lo, hi)]
        last = piece
    return pauses
