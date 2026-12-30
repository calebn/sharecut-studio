"""Edit modes: which tracks a ripple moves, the time it removes, and trim plans.

A ripple (:class:`EditMode.RIPPLE`) closes or opens time on every track
:func:`ripple_track_ids` names, so speakers stay in sync. A gap edit
(:class:`EditMode.GAP`) leaves silence on the edited track and moves nothing else.
Rippling edits plan their removal first (:class:`RippleRemoval`), so the speech
guard (``edits/cut_speech.py``) can check it before anything changes.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import accumulate
from typing import Any, Literal

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.envelope_follow import refit_fades
from podcast_mcp.edits.envelope_ripple import cut_levels, open_levels
from podcast_mcp.engines.clips_ops import (
    StepStop,
    clips_for_track,
    no_legal_range_message,
    remove_timeline_range_from_clips,
    set_track_clips,
    shell_copy_clip,
    shift_clips_timeline,
    split_clip_at,
    split_micro_fade_ms,
    step_limit_stop,
    trim_edge_limits,
    update_timeline_duration,
)
from podcast_mcp.engines.crossfade_ends import without_partner
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.models import (
    ChapterMarker,
    Clip,
    EditMode,
    EpisodeProject,
    ReinsertClips,
    TrackRole,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.contracts import contract_constant
from podcast_mcp.util.intervals import merge_intervals, subtract_intervals
from podcast_mcp.util.tracks import SEGMENT_SOURCE_PREFIX, dialogue_track_ids

TrimEdge = Literal["in", "out"]

_EDGE_EPS_SEC: float = contract_constant("ripple-scope.json", "edge_eps_sec")
_EPS = SPAN_EPS_S


def ripple_track_ids(
    project: EpisodeProject,
    edited_track_ids: Iterable[str] = (),
    *,
    segments: Mapping[str, bool] | None = None,
) -> list[str]:
    """Tracks a ripple moves: every dialogue track, inserted segments beside the talk, edited tracks.

    The one scope rule for every rippling edit, so a ripple never moves one speaker
    without the others. ``segments`` is what ``segment_lanes`` said, where a caller asks often.
    """
    segments = segment_lanes(project) if segments is None else segments
    beside = [tid for tid, moves in segments.items() if moves]
    tracks = dialogue_track_ids(project) + beside
    extra = [
        tid
        for tid in dict.fromkeys(edited_track_ids)
        if tid not in tracks and project.track_by_id(tid) is not None
    ]
    return tracks + extra


def segment_lanes(project: EpisodeProject) -> dict[str, bool]:
    """Lanes that hold only inserted segments, and whether a ripple moves each.

    An intro, ad or outro with no speaker over it has its own place between the talk, so it
    keeps that place when time closes or opens. Music under the talk stays where it is.
    A lane that also holds a recording is not one of these.
    """
    lanes: dict[str, list[Clip]] = {
        track.id: [] for track in project.tracks if track.role is not TrackRole.DIALOGUE
    }
    for clip in project.clips:
        if clip.track_id in lanes:
            lanes[clip.track_id].append(clip)
    held = {tid: clips for tid, clips in lanes.items() if holds_only_segments(clips)}
    if not held:
        return {}
    talk = talk_spans(project)
    starts = [start for start, _ in talk]

    def under_the_talk(clip: Clip) -> bool:
        at = bisect_left(starts, clip.timeline_end - _EDGE_EPS_SEC)
        return at > 0 and talk[at - 1][1] > clip.timeline_start + _EDGE_EPS_SEC

    return {tid: not any(map(under_the_talk, clips)) for tid, clips in held.items()}


def holds_only_segments(clips: Sequence[Clip]) -> bool:
    return bool(clips) and all(_from_the_library(clip) for clip in clips)


def _from_the_library(clip: Clip) -> bool:
    return (clip.source_id or "").startswith(SEGMENT_SOURCE_PREFIX)


def talk_spans(project: EpisodeProject) -> list[tuple[float, float]]:
    """When the recorded speakers have a clip, merged and in order."""
    dialogue = {track.id: track for track in project.tracks if track.role is TrackRole.DIALOGUE}
    clips = [clip for clip in project.clips if clip.track_id in dialogue]
    spans = [(c.timeline_start, c.timeline_end) for c in clips if not _from_the_library(c)]
    for track_id in dialogue.keys() - {clip.track_id for clip in clips}:
        track = dialogue[track_id]
        if track.media is not None and not track.timeline_empty:
            length = track.media.duration_sec
            spans.append((0.0, math.inf if length is None else length))
    return merge_intervals(spans)


@dataclass(frozen=True)
class TrackExtent:
    """Time on one track that an edit chose to cut: a deleted clip, a named track's range."""

    track_id: str
    start: float
    end: float


@dataclass(frozen=True)
class RippleRemoval:
    """What a ripple removes, planned before anything changes.

    ``spans`` are the disjoint timeline spans, in order, closed on every scope track.
    ``selected`` is what the edit chose to cut, each extent on its own track and never
    merged across tracks: speech inside a span but outside its own track's selected
    extents belongs to someone the edit did not name, so the guard asks about it.
    """

    spans: tuple[tuple[float, float], ...]
    selected: tuple[TrackExtent, ...]

    @classmethod
    def of(
        cls,
        selected: Iterable[TrackExtent] = (),
        *,
        unselected: Iterable[tuple[float, float]] = (),
    ) -> RippleRemoval:
        """Spans covering ``selected`` plus ``unselected`` time no track chose to cut."""
        extents = tuple(e for e in selected if e.end > e.start + _EPS)
        spans = merge_intervals(
            [(e.start, e.end) for e in extents] + [(s, e) for s, e in unselected if e > s + _EPS],
            gap=_EPS,
        )
        if not spans:
            raise CodedValueError(
                "a ripple removal needs a span with end after start. Pick an end after the start.",
                code="range_end_before_start",
            )
        return cls(tuple(spans), extents)

    @property
    def edited_track_ids(self) -> frozenset[str]:
        return frozenset(e.track_id for e in self.selected)

    def named_in(self, start: float, end: float) -> frozenset[str]:
        """The tracks with something selected in ``[start, end)``."""
        return frozenset(e.track_id for e in self.selected if e.start < end and e.end > start)

    def unselected_on(self, track_id: str, start: float, end: float) -> list[tuple[float, float]]:
        """Parts of ``[start, end)`` that ``track_id``'s selected extents do not cover."""
        return subtract_intervals(
            [(start, end)],
            [(e.start, e.end) for e in self.selected if e.track_id == track_id],
            epsilon=_EPS,
        )


def without_ranges(
    clips: Sequence[Clip], spans: Sequence[tuple[float, float]], *, defaults: EffectiveConfig
) -> list[Clip]:
    """``clips`` with the disjoint, ordered ``spans`` taken out and closed up.

    The same as :func:`remove_timeline_range_from_clips` for each span, latest first, but a
    clip is only touched by the spans it overlaps and moved once, so hundreds of spans on a
    track of hundreds of clips stay quick.
    """
    if not spans:
        return list(clips)
    starts = [start for start, _ in spans]
    ends = [end for _, end in spans]
    first_span_start = starts[0]
    last_span_end = ends[-1]
    span_count = len(spans)
    removed_before = list(accumulate((end - start for start, end in spans), initial=0.0))
    out: list[Clip] = []

    def keep(piece: Clip, span_index: int) -> None:
        by = removed_before[span_index]
        moved = max(piece.timeline_start - by, 0.0)
        out.append(shell_copy_clip(piece, {"timeline_start": moved}) if by else piece)

    for clip in clips:
        if clip.timeline_end < first_span_start - 1e-9:
            out.append(clip)
            continue
        if clip.timeline_start > last_span_end + 1e-9:
            keep(clip, span_count)
            continue
        first = bisect_right(ends, clip.timeline_start + 1e-9)
        after = bisect_left(starts, clip.timeline_end - 1e-9)
        head: Clip | None = clip
        while head is not None and after > first:
            after -= 1
            start, end = spans[after]
            pieces = remove_timeline_range_from_clips([head], start, end, defaults=defaults)
            head = None
            for piece in pieces:
                if piece.timeline_start < start - _EPS:
                    head = piece
                else:
                    keep(piece, after)
        if head is not None:
            keep(head, first)
    return without_partner(clips, out, split_micro_fade_ms(defaults))


@dataclass(frozen=True)
class RippledSpan:
    """One span a ripple removed: its seam clocks and, when restorable, how to put it back."""

    start: float
    end: float
    per_track_source: dict[str, list[float]]
    inverse: ReinsertClips | None
    chapters_before: tuple[ChapterMarker, ...] = ()
    segment_lanes: dict[str, bool] = field(default_factory=dict)  # and whether the cut moved each
    #: What played last before the cut and first after it, on each bed that was silent in it.
    silent_beside: dict[str, list[str | None]] = field(default_factory=dict)

    def params(self) -> dict[str, Any]:
        """What its edit-log record keeps of it beside the inverse."""
        beside = {"silent_beside": self.silent_beside} if self.silent_beside else {}
        return {
            "per_track_source": self.per_track_source,
            "segment_lanes": self.segment_lanes,
            **beside,
        }


def ripple_remove_clips(
    project: EpisodeProject,
    spans: Sequence[tuple[float, float]],
    track_ids: Iterable[str],
    *,
    defaults: EffectiveConfig,
    levels: bool = True,
) -> dict[str, list[Clip]]:
    """Remove disjoint ``spans`` from ``track_ids`` and close them up; returns clips before.

    Volume points move with the audio, except with ``levels`` False, for a caller that moves
    them itself.
    """
    before: dict[str, list[Clip]] = {}
    for tid in track_ids:
        before[tid] = clips_for_track(project, tid)
        kept = without_ranges(before[tid], sorted(spans), defaults=defaults)
        set_track_clips(project, tid, kept)
    if levels:
        cut_levels(project, spans, before)
    update_timeline_duration(project)
    return before


def ripple_insert_clips(
    project: EpisodeProject,
    at_time: float,
    duration_sec: float,
    track_ids: Collection[str],
    *,
    defaults: EffectiveConfig,
    levels: bool = True,
    ends_crossfades: bool = True,
) -> None:
    """Open ``duration_sec`` of silence at ``at_time`` on ``track_ids``, splitting a clip there.

    ``levels`` is as in :func:`ripple_remove_clips`. Time put into a crossfade ends it, except
    with ``ends_crossfades`` False, for time that may close again as it was.
    """
    if duration_sec <= 0:
        raise CodedValueError(
            "duration_sec must be positive. Pass more than 0 seconds.", code="out_of_range"
        )
    for tid in track_ids:
        split: list[Clip] = []
        clips = clips_for_track(project, tid)
        before = [clip.model_copy() for clip in clips]
        for clip in clips:
            if clip.timeline_start + _EPS < at_time < clip.timeline_end - _EPS:
                split.extend(split_clip_at(clip, at_time, defaults=defaults))
            else:
                split.append(clip)
        shift_clips_timeline(split, at_time, duration_sec)
        if ends_crossfades:
            split = without_partner(before, split, split_micro_fade_ms(defaults))
        set_track_clips(project, tid, split)
    if levels:
        open_levels(project, at_time, duration_sec, track_ids)
    update_timeline_duration(project)


@dataclass(frozen=True)
class EdgeMove:
    """A clip edge a trim moves to ``source_sec``."""

    clip_id: str
    track_id: str
    source_sec: float


@dataclass(frozen=True)
class TrimPlan:
    """What one trim does, computed before anything changes.

    ``delta`` is the clip's timeline duration change (negative shortens). A ripple moves the
    trimmed clip's edge and the same edge of any scope track's clip at that instant
    (``moves``), shifts what follows on those tracks by ``delta``, and on the other
    scope tracks removes the shortened span (``removal``) or opens ``delta`` of
    silence at the instant. A gap trim only moves the trimmed edge.
    """

    clip_id: str
    track_id: str
    edge: TrimEdge
    mode: EditMode
    instant: float
    delta: float
    moves: tuple[EdgeMove, ...]
    scope: tuple[str, ...]
    removal: RippleRemoval | None
    # The timing correction that held this edge short; peers on other tracks that
    # clamp by their own correction are not reported.
    step_stop: StepStop | None = None

    @property
    def unchanged(self) -> bool:
        return abs(self.delta) < 1e-12

    @property
    def track_ids(self) -> list[str]:
        return list(self.scope) if self.scope else [self.track_id]


def _edge_sec(clip: Clip, edge: TrimEdge) -> float:
    return clip.source_start if edge == "in" else clip.source_end


def _timeline_edge(clip: Clip, edge: TrimEdge) -> float:
    return clip.timeline_start if edge == "in" else clip.timeline_end


def _shifted_edge(clip: Clip, edge: TrimEdge, delta: float) -> float:
    """Source position of ``clip``'s edge after its timeline duration changes by ``delta``."""
    source_delta = delta / clip.time_scale
    return (
        _edge_sec(clip, edge) - source_delta
        if edge == "in"
        else _edge_sec(clip, edge) + source_delta
    )


def _follows_edge(anchor: Clip, other: Clip) -> bool:
    return other.timeline_start >= anchor.timeline_end - _EPS or (
        other.timeline_start > anchor.timeline_start + _EPS
        and other.timeline_end > anchor.timeline_end + _EPS
    )


def _trim_edge_lane(
    lane: Sequence[Clip], move: EdgeMove, edge: TrimEdge, delta: float, mode: EditMode
) -> list[Clip]:
    anchor = next(clip for clip in lane if clip.id == move.clip_id)
    result: list[Clip] = []
    for clip in lane:
        changes: dict[str, float] = {}
        if clip.id == move.clip_id:
            if edge == "out":
                changes["source_end"] = move.source_sec
            else:
                changes["source_start"] = move.source_sec
                if mode is EditMode.GAP:
                    moved = move.source_sec - clip.source_start
                    start = (clip.timeline_start + move.source_sec - clip.source_start) + moved * (
                        clip.time_scale - 1.0
                    )
                    # An edge dragged all the way to 0 can round to a hair before it.
                    changes["timeline_start"] = start if start < -_EPS else max(start, 0.0)
        elif mode is EditMode.RIPPLE and _follows_edge(anchor, clip):
            start = clip.timeline_start + delta
            if clip.timeline_start >= -_EPS and start < -_EPS:
                raise CodedValueError(
                    "This trim would move a following clip before the timeline starts. "
                    "Try a smaller trim.",
                    code="ripple_before_zero",
                )
            changes["timeline_start"] = start
        new = clip.model_copy(update=changes) if changes else clip
        if changes and new.timing is not None:
            new.timing.validate_within(new.source_start, new.source_end)
        result.append(new)
    return result


def plan_trim(
    project: EpisodeProject,
    clip_id: str,
    edge: TrimEdge,
    source_sec: float,
    mode: EditMode,
) -> TrimPlan:
    """Plan moving ``clip_id``'s edge toward ``source_sec``, clamped to its legal limits."""
    if not math.isfinite(source_sec):
        raise CodedValueError(
            "source_sec must be finite. Pass a finite number of seconds.",
            code="source_sec_not_finite",
        )
    if edge not in ("in", "out"):
        raise CodedValueError(
            f"edge must be 'in' or 'out', got {edge!r}. Pass \"in\" or \"out\".",
            code="edge_invalid",
        )
    clip = next((c for c in project.clips if c.id == clip_id), None)
    if clip is None:
        raise CodedValueError(f"unknown clip_id: {clip_id!r}", code="clip_not_found")
    lo, hi = trim_edge_limits(project, clip, edge, mode)
    if lo > hi:
        raise CodedValueError(no_legal_range_message(clip), code="trim_no_legal_range")
    target = min(max(float(source_sec), lo), hi)
    stop = step_limit_stop(clip, edge, float(source_sec), hi if edge == "in" else lo)
    old = _edge_sec(clip, edge)
    delta = (old - target if edge == "in" else target - old) * clip.time_scale
    instant = _timeline_edge(clip, edge)
    moves = [EdgeMove(clip.id, clip.track_id, target)]
    if mode is EditMode.GAP or abs(delta) < 1e-12:
        return TrimPlan(
            clip.id, clip.track_id, edge, mode, instant, delta, tuple(moves), (), None, stop
        )
    scope = ripple_track_ids(project, [clip.track_id])
    for tid in scope:
        if tid == clip.track_id:
            continue
        peer = next(
            (
                c
                for c in clips_for_track(project, tid)
                if abs(_timeline_edge(c, edge) - instant) <= _EDGE_EPS_SEC
            ),
            None,
        )
        if peer is None:
            continue
        peer_target = _shifted_edge(peer, edge, delta)
        peer_lo, peer_hi = trim_edge_limits(project, peer, edge, EditMode.RIPPLE)
        # A peer that cannot move its own edge as far takes the span instead.
        if peer_lo - _EPS <= peer_target <= peer_hi + _EPS:
            moves.append(EdgeMove(peer.id, tid, min(max(peer_target, peer_lo), peer_hi)))
    removal = None
    if delta < 0:
        start, end = (instant + delta, instant) if edge == "out" else (instant, instant - delta)
        removal = RippleRemoval.of([TrackExtent(clip.track_id, start, end)])
    return TrimPlan(
        clip.id,
        clip.track_id,
        edge,
        mode,
        instant,
        delta,
        tuple(moves),
        tuple(scope),
        removal,
        stop,
    )


def apply_trim_geometry(
    project: EpisodeProject, plan: TrimPlan, *, defaults: EffectiveConfig
) -> dict[str, list[Clip]]:
    """Apply ``plan``'s clip geometry; returns the clips before for tracks that lost a span."""
    lanes = {
        move.track_id: _trim_edge_lane(
            clips_for_track(project, move.track_id), move, plan.edge, plan.delta, plan.mode
        )
        for move in plan.moves
    }
    for track_id, lane in lanes.items():
        set_track_clips(project, track_id, lane)
    moved_tracks = {move.track_id for move in plan.moves}
    rest = [tid for tid in plan.scope if tid not in moved_tracks]
    before: dict[str, list[Clip]] = {}
    if plan.removal is not None:
        cut_levels(project, plan.removal.spans, moved_tracks)
        before = ripple_remove_clips(project, plan.removal.spans, rest, defaults=defaults)
    elif plan.mode is EditMode.RIPPLE and plan.delta > 0:
        open_levels(project, plan.instant, plan.delta, moved_tracks)
        ripple_insert_clips(project, plan.instant, plan.delta, rest, defaults=defaults)
    update_timeline_duration(project)
    refit_fades(project, moved_tracks, defaults)
    return before
