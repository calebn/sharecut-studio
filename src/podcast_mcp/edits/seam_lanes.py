"""Finds the clips beside a cut's seam without rereading every lane for every cut.

Each load of a project checks every past cut for Restore. On a long episode that is
hundreds of cuts against thousands of clips (#6503), so the lanes are indexed once.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Collection, Iterator, Sequence
from functools import cached_property
from typing import Literal, NamedTuple

from podcast_mcp.edits.cut_clock import in_order
from podcast_mcp.edits.overlay_sound_clips import sounds_in_step, with_sound
from podcast_mcp.edits.ripple import segment_lanes, talk_spans
from podcast_mcp.edits.seam_history import SeamHistory
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    EpisodeProject,
    ReinsertClips,
    ReinsertPad,
    SourceEdge,
    TrackSeam,
)
from podcast_mcp.util.intervals import HalfOpenIntervalIndex
from podcast_mcp.util.tracks import dialogue_track_ids

SRC_EPS = 1e-6

SourceSide = Literal["source_start", "source_end"]
_MEET_EPS = 1e-4
_SourceKey = tuple[str, str | None]
_Edges = tuple[tuple[object, ...], ...]
_Piece = tuple[float, float, int]  # source start and end, place in the edit log


def _edges(inverse: ReinsertClips) -> _Edges:
    """What tells a cut from others: a copy of a part has the same edges."""
    return tuple(
        (seam.track_id, *((e.source_id, e.sec) if e else None for e in (seam.pre, seam.post)))
        for seam in inverse.tracks
    )


class SeamPlace(NamedTuple):
    """A time where the two sides of a cut meet, and whether the recording plays on there."""

    time: float
    original: bool


def pad_shifts(pad: ReinsertPad | None) -> tuple[float, float]:
    """How far the pad moved the left and right seam clips: both when it sits left of the seam."""
    if pad is None:
        return 0.0, 0.0
    offset = pad.offset_from_seam
    return (pad.sec if offset < -1e-9 else 0.0), (pad.sec if offset <= 1e-9 else 0.0)


def _in_both(times: Sequence[float], others: Sequence[float]) -> list[float]:
    return [time for time in times if any(abs(time - other) <= _MEET_EPS for other in others)]


class SeamLanes:
    """``project``'s lanes and removed audio, each read on first use.

    Make a new one after any change to the project's clips, tracks or edit log.
    """

    def __init__(
        self, project: EpisodeProject, *, log: Sequence[AppliedEditRecord] | None = None
    ) -> None:
        self._project = project
        self._log = project.editorial.edit_log if log is None else log
        self._clips: dict[str, list[Clip]] = {}
        self._spans: dict[str, HalfOpenIntervalIndex] = {}
        self._in_order: dict[_SourceKey, set[str]] = {}
        self._edges: dict[tuple[str, SourceSide], dict[str | None, list[tuple[float, int]]]] = {}

    @cached_property
    def dialogue(self) -> frozenset[str]:
        return frozenset(dialogue_track_ids(self._project))

    @cached_property
    def segments(self) -> dict[str, bool]:
        """The lanes that hold only inserted segments, and whether each moves with the talk."""
        return segment_lanes(self._project)

    @cached_property
    def with_picture(self) -> frozenset[str]:
        """The clips that are the sound of b-roll. They go where its picture goes, whatever moves."""
        held = sounds_in_step(self._project, with_sound(self._project))
        return frozenset(clip.id for clips in held.values() for clip in clips)

    @cached_property
    def talk(self) -> list[tuple[float, float]]:
        """When the recorded speakers have a clip, merged and in order."""
        return talk_spans(self._project)

    @cached_property
    def padded(self) -> frozenset[str]:
        """The tracks that a cut's pad moves."""
        return self.dialogue | self.segments.keys()

    def clips(self, track_id: str) -> list[Clip]:
        """The track's clips in timeline order."""
        if track_id not in self._clips:
            self._clips[track_id] = clips_for_track(self._project, track_id)
        return self._clips[track_id]

    def overlapping(self, track_id: str, start: float, end: float) -> list[Clip]:
        """The track's clips that play during ``[start, end)``, in timeline order."""
        clips = self.clips(track_id)
        if track_id not in self._spans:
            self._spans[track_id] = HalfOpenIntervalIndex.build(
                (c.timeline_start, c.timeline_end) for c in clips
            )
        return [clips[i] for i in self._spans[track_id].overlapping_ordinals(start, end)]

    def find(
        self, track_id: str, edge: SourceEdge, side: SourceSide, *, skip: Collection[str] = ()
    ) -> Clip | None:
        """The first clip whose ``side`` clock is ``edge``; ``skip`` leaves out the cut's own pad fill.

        A room-tone fill shares its source clock with a neighbouring cut's fill, so the pad this
        cut inserted must not stand in for the clip it sits next to.
        """
        return next(iter(self._found(track_id, edge, side, skip)), None)

    def _found(
        self, track_id: str, edge: SourceEdge, side: SourceSide, skip: Collection[str]
    ) -> list[Clip]:
        clips = self.clips(track_id)
        near = self._edge_index(track_id, side).get(edge.source_id, [])
        low = bisect_left(near, (edge.sec - 2 * SRC_EPS, -1))
        high = bisect_right(near, (edge.sec + 2 * SRC_EPS, len(clips)))
        places = sorted(i for sec, i in near[low:high] if abs(sec - edge.sec) <= SRC_EPS)
        return [clips[i] for i in places if clips[i].id not in skip]

    def plays_twice(self, inverse: ReinsertClips, *, skip: Collection[str]) -> bool:
        """Whether a side of the cut's seam is in more than one place, as when it was copied."""
        return any(len(found) > 1 for _, found in self._sides(inverse, skip))

    def places(self, inverse: ReinsertClips, *, skip: Collection[str]) -> list[SeamPlace]:
        """Every time where all tracks of the cut have its seam, before the cut's pad."""
        shared: list[float] | None = None
        for seam, sides in self._by_track(inverse, skip):
            here = [
                [self._time(clip, side, seam, inverse.pad) for clip in found]
                for side, found in sides
            ]
            if not here:
                continue
            meets = _in_both(here[0], here[-1])
            shared = meets if shared is None else _in_both(shared, meets)
        return [SeamPlace(t, self.original_at(inverse, t, skip)) for t in shared or ()]

    def still_plays(self, inverse: ReinsertClips) -> bool:
        """Whether the track plays the cut's audio where it was recorded: a copy of it was cut."""
        return any(
            clip.source_id == piece.source_id
            and clip.id in self._kept_in_order(seam.track_id, piece.source_id)
            and min(clip.source_end, piece.source_end) - max(clip.source_start, piece.source_start)
            > _MEET_EPS
            for seam in inverse.tracks
            for piece in seam.removed
            for clip in self.clips(seam.track_id)
        )

    def side_cut(self, record_id: str, inverse: ReinsertClips) -> bool:
        """Whether a later cut took what plays right before the seam, or after.

        A copy may be left.
        """
        return any(
            edge is not None and self._took(record_id, seam.track_id, edge, before=before)
            for seam in inverse.tracks
            for edge, before in ((seam.pre, True), (seam.post, False))
        )

    def _took(self, record_id: str, track_id: str, edge: SourceEdge, *, before: bool) -> bool:
        spans, pieces = self._removed.get((track_id, edge.source_id), (None, []))
        if spans is None:
            return False
        near = (pieces[i] for i in spans.overlapping_ordinals(edge.sec, edge.sec + SRC_EPS))
        own = self._place.get(record_id, -1)
        return any(
            place > own
            and start - SRC_EPS <= edge.sec <= end + SRC_EPS
            and (start < edge.sec - SRC_EPS if before else end > edge.sec + SRC_EPS)
            for start, end, place in near
        )

    @cached_property
    def history(self) -> SeamHistory:
        return SeamHistory(self._project)

    def cut_elsewhere(self, inverse: ReinsertClips) -> bool:
        """Whether the same cut was made at another place too, in a copy of this one."""
        return self._cuts[_edges(inverse)] > 1

    @cached_property
    def _cuts(self) -> Counter[_Edges]:
        return Counter(
            _edges(record.inverse)
            for record in self._log
            if isinstance(record.inverse, ReinsertClips)
        )

    def _by_track(
        self, inverse: ReinsertClips, skip: Collection[str]
    ) -> Iterator[tuple[TrackSeam, list[tuple[SourceSide, list[Clip]]]]]:
        for seam in inverse.tracks:
            edges: tuple[tuple[SourceEdge | None, SourceSide], ...] = (
                (seam.pre, "source_end"),
                (seam.post, "source_start"),
            )
            yield (
                seam,
                [
                    (side, self._found(seam.track_id, edge, side, skip))
                    for edge, side in edges
                    if edge is not None
                ],
            )

    def _sides(
        self, inverse: ReinsertClips, skip: Collection[str]
    ) -> Iterator[tuple[SourceSide, list[Clip]]]:
        return (side for _, sides in self._by_track(inverse, skip) for side in sides)

    def _time(
        self, clip: Clip, side: SourceSide, seam: TrackSeam, pad: ReinsertPad | None
    ) -> float:
        left, right = pad_shifts(pad if seam.track_id in self.padded else None)
        return clip.timeline_end - left if side == "source_end" else clip.timeline_start - right

    def original_at(self, inverse: ReinsertClips, time: float, skip: Collection[str]) -> bool:
        """Whether what meets at ``time`` plays in the order it was recorded."""
        return all(
            clip.id in self._kept_in_order(seam.track_id, clip.source_id)
            for seam, sides in self._by_track(inverse, skip)
            for side, found in sides
            for clip in found
            if abs(self._time(clip, side, seam, inverse.pad) - time) <= _MEET_EPS
        )

    def _kept_in_order(self, track_id: str, source_id: str | None) -> set[str]:
        """The clips of a recording that the track still plays in recorded order."""
        key = (track_id, source_id)
        if (there := self._in_order.get(key)) is None:
            clips = [clip for clip in self.clips(track_id) if clip.source_id == source_id]
            kept = in_order([(clip.source_start, clip.source_end) for clip in clips])
            there = self._in_order[key] = {clips[i].id for i in kept}
        return there

    def _edge_index(
        self, track_id: str, side: SourceSide
    ) -> dict[str | None, list[tuple[float, int]]]:
        key = (track_id, side)
        if key not in self._edges:
            index: defaultdict[str | None, list[tuple[float, int]]] = defaultdict(list)
            for i, clip in enumerate(self.clips(track_id)):
                index[clip.source_id].append((getattr(clip, side), i))
            for rows in index.values():
                rows.sort()
            self._edges[key] = dict(index)
        return self._edges[key]

    def blockers(self, record_id: str, track_id: str, edge: SourceEdge) -> tuple[str, ...]:
        """The edits after the record whose removed material holds ``edge``.

        Restoring them brings the edge back. One before it can't have taken what the record's
        cut found beside it.
        """
        spans, pieces = self._removed.get((track_id, edge.source_id), (None, []))
        if spans is None:
            return ()
        near = (pieces[i] for i in spans.overlapping_ordinals(edge.sec, edge.sec + SRC_EPS))
        held = {place for start, end, place in near if start - SRC_EPS <= edge.sec <= end + SRC_EPS}
        own = self._place.get(record_id, -1)
        return tuple(self._log[i].id for i in sorted(held) if i > own)

    @cached_property
    def _place(self) -> dict[str, int]:
        return {record.id: place for place, record in enumerate(self._log)}

    @cached_property
    def _removed(self) -> dict[_SourceKey, tuple[HalfOpenIntervalIndex, list[_Piece]]]:
        """Per track and recording, what each applied cut took out and that cut's place in the log."""
        pieces: defaultdict[_SourceKey, list[_Piece]] = defaultdict(list)
        for place, record in enumerate(self._log):
            if not isinstance(record.inverse, ReinsertClips):
                continue
            for seam in record.inverse.tracks:
                for piece in seam.removed:
                    pieces[(seam.track_id, piece.source_id)].append(
                        (piece.source_start, piece.source_end, place)
                    )
        return {
            key: (
                HalfOpenIntervalIndex.build(
                    (start - 2 * SRC_EPS, end + 2 * SRC_EPS) for start, end, _ in rows
                ),
                rows,
            )
            for key, rows in pieces.items()
        }
