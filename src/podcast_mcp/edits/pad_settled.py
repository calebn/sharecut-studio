"""Which pending cuts a binding pass may leave as they are, for the same answer as laying them all.

A cut's bound sample is played again while its seam, its room-tone inputs and the source of the
other pending cuts allow it (``pad_binding``). The cuts of the pass lie later in the show than the
one being laid, so they move nothing at its seam unless they are right beside it. Where that
holds, the seam can be read from the few clips around the cut, without laying the rest first.
Anything this module is not sure of counts as not settled, and is laid.
"""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import pad_binding
from podcast_mcp.edits.cut_pads import implicit_full_span_clips, pad_start_for
from podcast_mcp.edits.cut_placement import CutScopeHold, inspect_source_remove_placement
from podcast_mcp.edits.pending_ops import require_track_id
from podcast_mcp.edits.project_copy import with_clips
from podcast_mcp.edits.ripple import segment_lanes, without_ranges
from podcast_mcp.edits.timeline_room_tone import pad_seam
from podcast_mcp.engines.room_tone import TAKEN_WINDOW_SEC, lacks_room_tone
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Clip, EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.models.editorial import BoundPadLane
from podcast_mcp.util.intervals import HalfOpenIntervalIndex
from podcast_mcp.util.timebase import SourceSec
from podcast_mcp.util.tracks import dialogue_track_ids

Span = tuple[float, float]
_EPS = 1e-6
_CLEAR_SEC = 1.0
"""How far from a cut another one is laid without a part in its seam (joins count to 0.1 s)."""


@dataclass(frozen=True)
class SettledCuts:
    """The cuts a pass need not lay, by id."""

    skipped: frozenset[str] = frozenset()
    """Settled, and no cut that is picked afresh can hear their pad or be moved by them."""
    source: Mapping[str, Sequence[Span]] = field(default_factory=dict)
    """Per track, the source that the ``skipped`` cuts take out."""

    def played_by(self, edit: EditDecision) -> bool:
        """Whether the pad just bound to ``edit`` replays audio of a cut that was not laid."""
        return any(
            lane.kind == "own" and _overlaps(self.source.get(track_id, ()), lane)
            for track_id, lane in pad_binding.usable_lanes(edit).items()
        )


def _latest_ends(lane: Sequence[Clip]) -> list[int]:
    """For each clip, which one up to it ends last (the first of equals)."""
    latest: list[int] = []
    for n, clip in enumerate(lane):
        best = latest[-1] if latest else n
        latest.append(n if clip.timeline_end > lane[best].timeline_end else best)
    return latest


def _overlaps(spans: Sequence[Span], lane: BoundPadLane) -> bool:
    return any(start < lane.end and lane.start < end for start, end in spans)


def settled_cuts(
    project: EpisodeProject,
    order: Sequence[EditDecision],
    ranges: Mapping[str, Span | None],
    *,
    defaults: EffectiveConfig,
) -> SettledCuts:
    """Which of the pending cuts, given in the ``order`` that the pass lays them, need no laying."""
    if not any(edit.bound_pad for edit in order):
        return SettledCuts()
    check = _Check(project, defaults)
    if not check.lanes_are_plain() or any(check.may_become_whole(edit) for edit in order):
        return SettledCuts()
    settled: list[bool] = []
    first_laid = float("inf")
    for edit in order:
        here = ranges[edit.id]
        clear = here is not None and here[1] + _CLEAR_SEC <= first_laid
        settled.append(clear and check.keeps_its_binding(edit))
        if here is not None:
            first_laid = min(first_laid, here[0])
    return _skipped(order, ranges, settled)


def _skipped(
    order: Sequence[EditDecision], ranges: Mapping[str, Span | None], settled: Sequence[bool]
) -> SettledCuts:
    """The settled cuts that lie past what each cut laid after them can hear."""
    # How far the cuts in between can pull a pad towards the one that is picked.
    pulled = sum(
        max(here[1] - here[0] - (e.replace_gap_sec or 0.0), 0.0)
        for e in order
        if (here := ranges[e.id]) is not None
    )
    reach = TAKEN_WINDOW_SEC + pulled + _CLEAR_SEC
    skipped: set[str] = set()
    source: dict[str, list[Span]] = {}
    heard_to = float("-inf")
    for edit, is_settled in zip(reversed(order), reversed(settled), strict=True):
        here = ranges[edit.id]
        if not is_settled:
            heard_to = max(heard_to, here[1] + reach if here is not None else heard_to)
        elif here is not None and here[0] > heard_to:
            skipped.add(edit.id)
            source.setdefault(require_track_id(edit), []).append((edit.start, edit.end))
    return SettledCuts(frozenset(skipped), source)


class _Check:
    def __init__(self, project: EpisodeProject, defaults: EffectiveConfig) -> None:
        self._project = project
        self._defaults = defaults
        self._timeline = SessionTimeline(project, frozen=True)
        self._talk = dialogue_track_ids(project)
        clips = [*project.clips, *implicit_full_span_clips(project, self._talk)]
        self._lanes = {
            tid: sorted((c for c in clips if c.track_id == tid), key=lambda c: c.timeline_start)
            for tid in self._talk
        }
        self._starts = {t: [c.timeline_start for c in lane] for t, lane in self._lanes.items()}
        self._last_before = {tid: _latest_ends(lane) for tid, lane in self._lanes.items()}
        self._extents = {
            tid: HalfOpenIntervalIndex.build((c.timeline_start, c.timeline_end) for c in lane)
            for tid, lane in self._lanes.items()
        }
        self._silent = {t for t in self._talk if not self._lanes[t] or lacks_room_tone(project, t)}
        self._pending = [
            e
            for e in project.edit_decisions
            if not e.applied
            and e.exact_range is None
            and e.track_id is not None
            and e.type in (EditDecisionType.REMOVE, EditDecisionType.MUTE)
        ]
        self._avoid: dict[str, list[Span]] = {}
        self._whole: dict[str, bool] = {}
        plays: list[tuple[str, Span]] = []
        for e in self._pending:
            track_id = require_track_id(e)
            self._avoid.setdefault(track_id, []).append((e.start, e.end))
            plays += [(e.id, span) for span in self._plays(e)]
        self._play_ids = [edit_id for edit_id, _ in plays]
        self._play_index = HalfOpenIntervalIndex.build(span for _, span in plays)

    def _plays(self, edit: EditDecision) -> list[Span]:
        spans = self._timeline.map_source_span(
            require_track_id(edit), SourceSec(edit.start), SourceSec(edit.end)
        )
        return [(float(start), float(end)) for start, end in spans]

    def _plays_in_one_place(self, edit: EditDecision) -> bool:
        if edit.id not in self._whole:
            self._whole[edit.id] = (
                self._timeline.exact_source_span(
                    require_track_id(edit), SourceSec(edit.start), SourceSec(edit.end)
                )
                is not None
            )
        return self._whole[edit.id]

    def lanes_are_plain(self) -> bool:
        """No lane beside the talk has room tone: a cut may move it now and not the next time."""
        return all(lacks_room_tone(self._project, tid) for tid in segment_lanes(self._project))

    def may_become_whole(self, edit: EditDecision) -> bool:
        """The audio plays whole but not in one place, so what else is cut decides where it goes."""
        if self._plays_in_one_place(edit):
            return False
        track_id = require_track_id(edit)
        start, end = SourceSec(edit.start), SourceSec(edit.end)
        placed = self._timeline.map_placements_source_span(
            track_id, self._timeline.equivalent_source_ids(track_id, edit.source_id), start, end
        )
        played = max(sum(b - a for a, b in self._plays(edit)), sum(float(b - a) for a, b in placed))
        return played >= (edit.end - edit.start) * (1 - 1e-3)

    def keeps_its_binding(self, edit: EditDecision) -> bool:
        """Whether laying ``edit`` alone plays, on every lane, exactly the sample it is bound to."""
        bound = pad_binding.usable_lanes(edit)
        track_id = require_track_id(edit)
        if not bound or track_id not in self._talk or edit.replace_gap_sec is None:
            return False
        if set(bound) != set(self._talk) - self._silent:
            return False
        if not self._plays_in_one_place(edit) or len(self._plays(edit)) != 1:
            return False
        span = inspect_source_remove_placement(self._project, edit, timeline=self._timeline)
        if isinstance(span, CutScopeHold):
            return False
        start, end = float(span[0]), float(span[1])
        beside = self._play_index.overlapping_ordinals(start - _EPS, end + _EPS)
        if any(self._play_ids[n] != edit.id for n in beside):
            return False
        around = self._clips_around(start, end)
        if around is None:
            return False
        opened = with_clips(self._project, around)
        at_time = pad_start_for(opened, edit, start)
        return all(
            self._plays_again(opened, tid, lane, at_time, edit.replace_gap_sec)
            for tid, lane in bound.items()
        )

    def _clips_around(self, start: float, end: float) -> list[Clip] | None:
        """The talk near the cut with the cut taken out; None where a lane has nothing before it."""
        around: list[Clip] = []
        for tid, lane in self._lanes.items():
            if not lane:
                continue
            before = bisect_left(self._starts[tid], start - _CLEAR_SEC)
            near = set(
                self._extents[tid].overlapping_ordinals(start - _CLEAR_SEC, end + _CLEAR_SEC)
            )
            if before:
                near.add(self._last_before[tid][before - 1])
            clips = [lane[n] for n in sorted(near)]
            if not clips or clips[0].timeline_start > start - _EPS:
                return None
            if any(clip.timing is not None for clip in clips):
                return None
            around += without_ranges(clips, [(start, end)], defaults=self._defaults)
        return around

    def _plays_again(
        self,
        opened: EpisodeProject,
        track_id: str,
        lane: BoundPadLane,
        at_time: float,
        request_sec: float,
    ) -> bool:
        seam = pad_seam(opened, track_id, at_time, request_sec, defaults=self._defaults)
        if not isinstance(seam, pad_binding.PadSeam):
            return False
        avoid = self._avoid.get(track_id, ())
        held = pad_binding.reusable_selection(self._project, track_id, lane, seam, avoid)
        if held is None:
            return False
        kept = replace(seam, seed_sec=lane.seed_sec)
        return pad_binding.bound_lane(self._project, track_id, held, kept) == lane
