"""Suggested cuts and mutes, on the lane of a speaker split that has the audio they are about."""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from podcast_mcp.edits.lane_records import named_lanes
from podcast_mcp.edits.range_target import WORDS_SCOPE, build_range_target, range_is_current
from podcast_mcp.edits.tighten_reasons import is_pause_reason
from podcast_mcp.engines.split_lanes import given_spans, silent_spans, word_middle, words_in
from podcast_mcp.models import (
    EditDecision,
    EditDecisionType,
    EditTimebase,
    EpisodeProject,
    TranscriptWord,
)
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.util.intervals import intersect_intervals, merge_intervals, subtract_intervals

_LEAST_SEC = 1e-3
"""Less than this at a hand-over is a rounding error, not somebody's audio."""

Span = tuple[float, float]


def _live_words(project: EpisodeProject, lane: str) -> list[TranscriptWord]:
    transcript = project.transcript_for_source(lane, None)
    return [word for word in transcript.words if not word.suppressed] if transcript else []


def _waiting_lanes(
    project: EpisodeProject, edit: EditDecision, owned: Mapping[str, Sequence[Span]]
) -> list[str]:
    """The lanes that a waiting cut or mute is about, the one with most of its audio first."""

    def has_sec(lane: str) -> float:
        return sum(hi - lo for lo, hi in intersect_intervals([(edit.start, edit.end)], owned[lane]))

    lanes = sorted((lane for lane in owned if has_sec(lane) > 0), key=has_sec, reverse=True)
    if is_pause_reason(edit.reason):
        # A pause is read between two words of the lane it is on.
        both_sides = [
            lane
            for lane in [*lanes, *(lane for lane in owned if lane not in lanes)]
            if any(word.end <= edit.start for word in _live_words(project, lane))
            and any(word.start >= edit.end for word in _live_words(project, lane))
        ]
        return both_sides[:1] or lanes[:1]
    if edit.scope != "track" and edit.type != EditDecisionType.MUTE:
        return lanes[:1]  # The other lanes ripple along.
    # A lane can play words that another lane's transcript has: crosstalk.
    said = [
        middle
        for lane in owned
        for word in _live_words(project, lane)
        if edit.start <= (middle := word_middle(word)) < edit.end
    ]
    return [
        lane
        for lane in lanes
        if lane == lanes[0] or any(lo <= at < hi for at in said for lo, hi in owned[lane])
    ]


def _copy_id(edit: EditDecision, lane: str, taken: set[str]) -> str:
    new_id = f"{edit.id}_{lane}"
    if new_id in taken:
        new_id = f"{edit.id}_{uuid.uuid4().hex[:8]}"
    taken.add(new_id)
    return new_id


def share_waiting(
    project: EpisodeProject,
    lane: str,
    owned: Mapping[str, Sequence[Span]],
    *,
    within: Span = (0.0, math.inf),
) -> None:
    """Put the cuts and mutes that wait on ``lane`` on the lane that ``owned`` gives the audio.

    Only those that touch ``within``.

    One that acts on its own track alone and takes words that several lanes play becomes one
    suggestion for each, unless that lane has it already.
    """
    own = project.equivalent_source_ids(lane, None)
    ids = {edit.id for edit in project.edit_decisions}

    def on(track_id: str, edit: EditDecision) -> tuple[object, ...]:
        return track_id, edit.type, edit.scope, edit.start, edit.end, edit.reason

    there = {on(e.track_id, e) for e in project.edit_decisions if e.track_id and not e.applied}
    shared: list[EditDecision] = []
    for edit in project.edit_decisions:
        shared.append(edit)
        if (
            edit.applied
            or edit.track_id != lane
            or not (edit.start < within[1] and within[0] < edit.end)
            or edit.source_id not in own
            or edit.timebase != EditTimebase.SOURCE
            or edit.type not in (EditDecisionType.REMOVE, EditDecisionType.MUTE)
        ):
            continue
        owners = [
            owner
            for owner in _waiting_lanes(project, edit, owned)
            if owner == lane or on(owner, edit) not in there
        ]
        for owner in owners[1:]:
            copy = {"id": _copy_id(edit, owner, ids), "track_id": owner}
            shared.append(edit.model_copy(deep=True, update=copy))
        if owners:
            edit.track_id = owners[0]
    project.edit_decisions = shared


@dataclass(frozen=True)
class WaitingRange:
    """A suggestion on a chosen range, and the times when each track it names has the audio."""

    edit_id: str
    heard: Mapping[str, Sequence[Span]]


def _has(project: EpisodeProject, lane: str, times: Sequence[Span]) -> list[Span]:
    """When ``lane`` plays during ``times``, also where its own words are muted."""
    given = given_spans(project, lane)
    out: list[Span] = []
    for clip in project.clips:
        if clip.track_id != lane or not intersect_intervals(
            [(clip.timeline_start, clip.timeline_end)], times
        ):
            continue
        away = intersect_intervals(silent_spans(clip), given) if clip.source_id is None else []
        for start, end, at in clip.virtual_pieces():
            out += [
                (at + (a - start) * clip.time_scale, at + (b - start) * clip.time_scale)
                for a, b in subtract_intervals([(start, end)], away)
            ]
    return [span for span in intersect_intervals(out, times) if span[1] - span[0] > _LEAST_SEC]


def _words_at(project: EpisodeProject, lane: str, times: Sequence[Span]) -> list[Span]:
    """When the words of ``lane`` play that have their middle in ``times``."""
    own = project.equivalent_source_ids(lane, None)
    out: list[Span] = []
    for clip in project.clips:
        if clip.track_id != lane or clip.source_id not in own:
            continue
        for start, end, at in clip.virtual_pieces():
            scale = clip.time_scale
            heard = [(start + (a - at) / scale, start + (b - at) / scale) for a, b in times]
            words = words_in(project, lane, intersect_intervals(heard, [(start, end)]))
            out += [
                (at + (a - start) * scale, at + (b - start) * scale)
                for a, b in intersect_intervals(merge_intervals(words), [(start, end)])
            ]
    return merge_intervals(out)


def _times(intervals: Iterable[RangeInterval]) -> list[Span]:
    return [(interval.start, interval.end) for interval in intervals]


def waiting_ranges(project: EpisodeProject, lanes: Iterable[str]) -> list[WaitingRange]:
    """The suggestions on a chosen range of ``lanes``, before these lanes change.

    One whose audio changed since it was made is left out: it can't be told what it is about, and
    its approval goes on asking for a new selection.
    """
    lanes = set(lanes)
    return [
        WaitingRange(
            edit.id,
            {lane: _has(project, lane, _times(target.intervals)) for lane in target.track_ids},
        )
        for edit in project.edit_decisions
        if not edit.applied
        and (target := edit.exact_range) is not None
        and not lanes.isdisjoint(target.track_ids)
        and range_is_current(project, target)
    ]


def point_ranges_at_lanes(
    project: EpisodeProject, waiting: Sequence[WaitingRange], lanes: Sequence[str]
) -> None:
    """Point suggestions on a chosen range at the ``lanes`` that have their audio now.

    A gap or a mute takes a lane's whole range. So where a lane also has audio there that was not
    suggested, that lane gets a suggestion of its own for its part.
    """
    if not waiting:
        return
    held = {row.edit_id: row for row in waiting}
    ids = {edit.id for edit in project.edit_decisions}
    out: list[EditDecision] = []
    for edit in project.edit_decisions:
        row = held.get(edit.id)
        out += [edit] if row is None else _pointed(project, edit, row, lanes, ids)
    project.edit_decisions = out


def _pointed(
    project: EpisodeProject,
    edit: EditDecision,
    row: WaitingRange,
    lanes: Sequence[str],
    ids: set[str],
) -> list[EditDecision]:
    target = edit.exact_range
    if target is None:
        return [edit]
    times = _times(target.intervals)
    suggested = merge_intervals([span for spans in row.heard.values() for span in spans])
    has = {lane: _has(project, lane, times) for lane in lanes}
    theirs = {lane: _wide(intersect_intervals(spans, suggested)) for lane, spans in has.items()}
    if edit.scope == WORDS_SCOPE:  # A word is muted on every lane, so its whole span is meant.
        theirs = {lane: _words_at(project, lane, times) for lane in lanes}
    lost = {lane for lane in lanes if row.heard.get(lane) and not theirs[lane]}
    names = named_lanes(target.track_ids, lost, [lane for lane in lanes if theirs[lane]])
    # A ripple cut takes the time out of every track, whichever it names.
    apart = (
        []
        if edit.scope == "session" and edit.type == EditDecisionType.REMOVE
        else [
            lane
            for lane in names
            if lane in has and _wide(subtract_intervals(has[lane], suggested))
        ]
    )
    parts: list[tuple[list[str], list[RangeInterval]]] = []
    if together := [name for name in names if name not in apart]:
        parts.append((together, target.intervals))
    parts += [
        ([lane], [RangeInterval(start=a, end=b) for a, b in theirs[lane]])
        for lane in apart
        if theirs[lane]
    ]
    edits: list[EditDecision] = []
    for n, (tracks, intervals) in enumerate(parts):
        update = {
            "id": edit.id if n == 0 else _copy_id(edit, tracks[0], ids),
            "exact_range": build_range_target(project, intervals, tracks),
            "track_ids": tracks,
            "start": intervals[0].start,
            "end": intervals[-1].end,
        }
        edits.append(edit.model_copy(deep=True, update=update))
    return edits or [edit]


def _wide(spans: Iterable[Span]) -> list[Span]:
    return [(a, b) for a, b in spans if b - a > _LEAST_SEC]
