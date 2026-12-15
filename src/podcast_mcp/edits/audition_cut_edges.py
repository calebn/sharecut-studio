"""Bounded audio evidence around the selected placements of pending cuts."""

from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from operator import itemgetter
from typing import Literal

import numpy as np
from typing_extensions import TypedDict

from podcast_mcp.edits.range_target import range_is_current
from podcast_mcp.edits.ripple import ripple_track_ids
from podcast_mcp.edits.silence_islands import DEFAULT_MIN_ISLAND_SEC
from podcast_mcp.edits.timeline_span import validated_source_edit_span
from podcast_mcp.engines.level_profile import profile_from_levels
from podcast_mcp.engines.stem_activity import MeasuredSpeechActivity, SpeechActivity
from podcast_mcp.models import EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, bool_runs
from podcast_mcp.util.intervals import intersect_intervals

CutOperation = Literal["remove", "mute"]
CutScope = Literal["session_ripple", "lane_local", "selected_lanes"]
_Interval = tuple[float, float]


class AuditionQuietSpan(TypedDict):
    start: float
    end: float


class AuditionCutEdge(TypedDict):
    time: float
    quiet_evidence: Literal["measured", "unavailable"]
    quiet_before: AuditionQuietSpan | None
    quiet_after: AuditionQuietSpan | None
    peer_voiced: dict[str, bool | None]


class AuditionCutInterval(TypedDict):
    start: AuditionCutEdge
    end: AuditionCutEdge


class LocatedCutEdges(TypedDict):
    status: Literal["located"]
    clock: Literal["timeline"]
    unit: Literal["sec"]
    operation: CutOperation
    scope: CutScope
    target_track_ids: list[str]
    ranges: list[AuditionCutInterval]


class UnavailableCutEdges(TypedDict):
    status: Literal["unavailable"]
    reason: Literal["stale_range", "no_audible_media", "unresolved_placement"]


AuditionCutEdges = LocatedCutEdges | UnavailableCutEdges


@dataclass(frozen=True)
class CutTarget:
    ranges: tuple[_Interval, ...]
    scope: CutScope
    track_ids: list[str]
    peer_exclusions: list[str]
    operation: CutOperation


def pending_cut_target(
    project: EpisodeProject, edit: EditDecision
) -> CutTarget | UnavailableCutEdges | None:
    if edit.type not in (EditDecisionType.REMOVE, EditDecisionType.MUTE):
        return None
    operation: CutOperation = "mute" if edit.type == EditDecisionType.MUTE else "remove"
    if (selected := edit.exact_range) is not None:
        if not range_is_current(project, selected):
            return {"status": "unavailable", "reason": "stale_range"}
        if not selected.clips:
            return {"status": "unavailable", "reason": "no_audible_media"}
        ripples = operation == "remove" and edit.scope == "session"
        return CutTarget(
            tuple((interval.start, interval.end) for interval in selected.intervals),
            "session_ripple" if ripples else "selected_lanes",
            ripple_track_ids(project, selected.track_ids) if ripples else selected.track_ids,
            selected.track_ids,
            operation,
        )
    placement = validated_source_edit_span(project, edit)
    if placement is None or edit.track_id is None:
        return {"status": "unavailable", "reason": "unresolved_placement"}
    owners = [edit.track_id]
    start, end = placement
    if edit.scope == "track" or operation == "mute":
        return CutTarget(((float(start), float(end)),), "lane_local", owners, owners, operation)
    return CutTarget(
        ((float(start), float(end)),),
        "session_ripple",
        ripple_track_ids(project, owners),
        owners,
        operation,
    )


@dataclass(frozen=True)
class _QuietWindow:
    known: list[_Interval]
    quiet: list[_Interval]

    def around(
        self, time: float
    ) -> tuple[bool, AuditionQuietSpan | None, AuditionQuietSpan | None]:
        index = bisect_right(self.known, time, key=itemgetter(0)) - 1
        if index < 0 or time >= self.known[index][1]:
            return False, None, None
        lo, hi = self.known[index]
        before_index = bisect_left(self.quiet, time, key=itemgetter(0)) - 1
        after_index = bisect_right(self.quiet, time, key=itemgetter(1))
        before = self.quiet[before_index] if before_index >= 0 else None
        after = self.quiet[after_index] if after_index < len(self.quiet) else None
        return (
            True,
            {"start": before[0], "end": min(before[1], time)}
            if before is not None and before[0] >= lo
            else None,
            {"start": max(after[0], time), "end": after[1]}
            if after is not None and after[1] <= hi
            else None,
        )


def _frame_runs(activity: MeasuredSpeechActivity, mask: np.ndarray) -> list[_Interval]:
    start = activity["start_sec"]
    frame = activity["frame_sec"]
    return [(start + a * frame, start + b * frame) for a, b in bool_runs(mask)]


def _lane_quiet(activity: MeasuredSpeechActivity) -> _QuietWindow:
    levels = np.asarray(activity["rms_dbfs"])
    voiced = activity["voiced"]
    speech = np.asarray(voiced) if voiced is not None else np.zeros(levels.size, dtype=bool)
    digital_silence = levels <= DIGITAL_SILENCE_DB
    # The whole-series percentile policy includes digital silence in its room estimate.
    # Here the series is only this audition's already measured frames.
    profile = profile_from_levels(levels, whole_track=True)
    if profile is not None and profile.has_contrast:
        known = np.ones(levels.size, dtype=bool)
        quiet = (levels <= profile.voice_floor_db) & ~speech
    else:
        known = digital_silence | speech
        quiet = digital_silence & ~speech
    return _QuietWindow(_frame_runs(activity, known), _frame_runs(activity, quiet))


def _voiced_at(activity: MeasuredSpeechActivity | None, time: float) -> bool | None:
    if activity is None or not activity["start_sec"] <= time < activity["end_sec"]:
        return None
    voiced = activity["voiced"]
    if voiced is None:
        return None
    # At a frame boundary use the frame beginning there, despite float rounding.
    frame_index = int(round((time - activity["start_sec"]) / activity["frame_sec"], 10))
    return voiced[frame_index] if frame_index < len(voiced) else None


class CutEdgeEvidence:
    """Index the same bounded speech frames once for all pending edges in this report."""

    def __init__(
        self, dialogue_ids: Sequence[str], activities: Mapping[str, SpeechActivity]
    ) -> None:
        self._dialogue_ids = dialogue_ids
        self._measured = {
            track_id: activity
            for track_id, activity in activities.items()
            if activity["status"] == "measured"
        }
        self._lanes: dict[str, _QuietWindow] = {}
        self._windows: dict[tuple[str, ...], _QuietWindow] = {}

    def _quiet_window(self, track_ids: list[str]) -> _QuietWindow:
        key = tuple(sorted(track_ids))
        if key in self._windows:
            return self._windows[key]
        known: list[_Interval] = []
        quiet: list[_Interval] = []
        if key and all(track_id in self._measured for track_id in key):
            for track_id in key:
                if track_id not in self._lanes:
                    self._lanes[track_id] = _lane_quiet(self._measured[track_id])
            first, *rest = (self._lanes[track_id] for track_id in key)
            known, quiet = first.known, first.quiet
            for lane in rest:
                known = intersect_intervals(known, lane.known)
                quiet = intersect_intervals(quiet, lane.quiet)
        window = _QuietWindow(
            known, [(a, b) for a, b in quiet if b - a + 1e-9 >= DEFAULT_MIN_ISLAND_SEC]
        )
        self._windows[key] = window
        return window

    def report(self, target: CutTarget) -> LocatedCutEdges:
        window = self._quiet_window(target.track_ids)
        peers = [
            track_id for track_id in self._dialogue_ids if track_id not in target.peer_exclusions
        ]

        def edge(time: float) -> AuditionCutEdge:
            known, before, after = window.around(time)
            return {
                "time": time,
                "quiet_evidence": "measured" if known else "unavailable",
                "quiet_before": before,
                "quiet_after": after,
                "peer_voiced": {
                    track_id: _voiced_at(self._measured.get(track_id), time) for track_id in peers
                },
            }

        return {
            "status": "located",
            "clock": "timeline",
            "unit": "sec",
            "operation": target.operation,
            "scope": target.scope,
            "target_track_ids": target.track_ids,
            "ranges": [{"start": edge(start), "end": edge(end)} for start, end in target.ranges],
        }
