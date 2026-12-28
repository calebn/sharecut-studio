"""How much of each word gap still plays beyond a target, as timeline spans to cut."""

from __future__ import annotations

from collections.abc import Collection, Iterator, Sequence
from itertools import pairwise

from podcast_mcp.engines.main_play import is_room_tone, plays_word
from podcast_mcp.engines.session_timeline import SessionTimeline, TimelineSourceSpan
from podcast_mcp.models.transcript import TranscriptWord
from podcast_mcp.util.intervals import merge_intervals
from podcast_mcp.util.timebase import SourceSec
from podcast_mcp.util.tracks import dialogue_track_ids

_EPS = 1e-6


def played_pauses(
    timeline: SessionTimeline, max_gap_sec: float
) -> Iterator[tuple[str, float, float]]:
    """What the pauses of every voice play beyond ``max_gap_sec``, with the track that plays it.

    A track can play several files, and a clip can be moved to another track.
    """
    voices = set(dialogue_track_ids(timeline.project))
    for transcript in timeline.project.transcripts:
        track_id = transcript.track_id
        if track_id not in voices:
            continue
        clips = timeline.lane_clips(track_id)
        own = (
            timeline.equivalent_source_ids(track_id, transcript.source_id)
            if clips or transcript.source_id is not None
            else None
        )
        plays = [clip for clip in clips if own is None or clip.source_id in own]
        moved = any(clip.track_id != track_id for clip in plays)
        for start, end in pause_excess(
            timeline, track_id, transcript.words, max_gap_sec, source_ids=own
        ):
            lanes = [
                clip.track_id
                for clip in (plays if moved else ())
                if clip.timeline_start < end and clip.timeline_end > start
            ]
            yield track_id if track_id in lanes or not lanes else lanes[0], start, end


def pause_excess(
    timeline: SessionTimeline,
    track_id: str,
    words: Sequence[TranscriptWord],
    max_gap_sec: float,
    *,
    source_ids: Collection[str | None] | None = None,
) -> Iterator[tuple[float, float]]:
    """The spans that bring every played pause between ``words`` down to ``max_gap_sec``.

    ``source_ids`` name the recording the words come from, when the track plays several.

    What a pause plays counts, not its length in the recording: an earlier cut may have
    shortened it already. The end of the pause stays.
    """
    gaps = [
        (SourceSec(word.end), SourceSec(after.start))
        for word, after in pairwise(words)
        if after.start - word.end > max_gap_sec
    ]
    play = timeline.source_span_mapper(track_id, source_ids=source_ids)
    for gap in gaps:
        played = play(*gap)
        pauses = [[(float(s), float(e)) for s, e in played]]
        if len(played) > 1:
            pauses = _pauses(timeline, track_id, *gap, source_ids)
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
    timeline: SessionTimeline,
    track_id: str,
    start: float,
    end: float,
    source_ids: Collection[str | None] | None,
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

    for piece in timeline.source_pieces(track_id, start, end, source_ids=source_ids):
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
