"""Finds the clips beside a cut's seam without rereading every lane for every cut.

Each load of a project checks every past cut for Restore. On a long episode that is
hundreds of cuts against thousands of clips (#6503), so the lanes are indexed once.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Collection, Sequence
from functools import cached_property
from typing import Literal

from podcast_mcp.edits.cut_clock import in_order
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
_Piece = tuple[float, float, int]  # source start and end, place in the edit log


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

    def meeting_place(
        self, seam: TrackSeam, pad: ReinsertPad | None, *, skip: Collection[str]
    ) -> float | None:
        """Where the two sides of the cut meet when one of them plays twice, before the cut's pad.

        Not in a copy, like a teaser: something can have been put in at the original since.
        """
        if seam.pre is None or seam.post is None:
            return None
        if self._lost(seam.track_id, seam.pre, before=True):
            return None
        if self._lost(seam.track_id, seam.post, before=False):
            return None
        left_shift, right_shift = pad_shifts(pad if seam.track_id in self.dialogue else None)
        lefts = self._originals(seam.track_id, seam.pre, "source_end", skip)
        rights = self._originals(seam.track_id, seam.post, "source_start", skip)
        ends = [clip.timeline_end - left_shift for clip in lefts]
        return next(iter(_in_both(ends, [c.timeline_start - right_shift for c in rights])), None)

    def _lost(self, track_id: str, edge: SourceEdge, *, before: bool) -> bool:
        """Whether a cut took what plays right *before* the edge, or after: a copy may be left."""
        _spans, pieces = self._removed.get((track_id, edge.source_id), (None, []))
        return any(
            start - SRC_EPS <= edge.sec <= end + SRC_EPS
            and (start < edge.sec - SRC_EPS if before else end > edge.sec + SRC_EPS)
            for start, end, _place in pieces
        )

    def _originals(
        self, track_id: str, edge: SourceEdge, side: SourceSide, skip: Collection[str]
    ) -> list[Clip]:
        """The clips with that edge that the track still plays in recorded order."""
        key = (track_id, edge.source_id)
        if (there := self._in_order.get(key)) is None:
            clips = [clip for clip in self.clips(track_id) if clip.source_id == edge.source_id]
            kept = in_order([(clip.source_start, clip.source_end) for clip in clips])
            there = self._in_order[key] = {clips[i].id for i in kept}
        return [clip for clip in self._found(track_id, edge, side, skip) if clip.id in there]

    def shared_seam(self, inverse: ReinsertClips, *, skip: Collection[str]) -> float | None:
        """The first time where every track of the cut has its seam, before the cut's pad.

        A passage that was copied has the seam twice, and somebody may not play in the copy.
        They tell which one is meant, so None when everybody has it twice.
        """
        shared: list[float] | None = None
        told = False
        for seam in inverse.tracks:
            padded = seam.track_id in self.dialogue
            left_shift, right_shift = pad_shifts(inverse.pad if padded else None)
            sides: list[list[float]] = []
            if seam.pre is not None:
                left = self._found(seam.track_id, seam.pre, "source_end", skip)
                sides.append([clip.timeline_end - left_shift for clip in left])
            if seam.post is not None:
                right = self._found(seam.track_id, seam.post, "source_start", skip)
                sides.append([clip.timeline_start - right_shift for clip in right])
            if not sides:
                continue
            here = _in_both(sides[0], sides[-1])
            told = told or len(here) == 1
            shared = here if shared is None else _in_both(shared, here)
        return min(shared, default=None) if shared and told else None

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
        """Applied edits whose removed material holds ``edge``: restoring them brings the edge back."""
        spans, pieces = self._removed.get((track_id, edge.source_id), (None, []))
        if spans is None:
            return ()
        near = (pieces[i] for i in spans.overlapping_ordinals(edge.sec, edge.sec + SRC_EPS))
        held = {place for start, end, place in near if start - SRC_EPS <= edge.sec <= end + SRC_EPS}
        return tuple(self._log[i].id for i in sorted(held) if self._log[i].id != record_id)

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
