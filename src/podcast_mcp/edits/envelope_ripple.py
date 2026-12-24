"""Volume points through a ripple: they keep the audio they were drawn on.

A track's volume curve is cut, opened and put back together with its clips. Where two pieces of
the curve meet, a point is added only when the level next to the join would change audibly
without it. Such a point has a ``seam:`` id and goes away again once nothing needs it.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass
from itertools import combinations
from typing import NamedTuple

from podcast_mcp.edits.interval_remap import start_after_insert
from podcast_mcp.engines.ducking import EnvPoint
from podcast_mcp.engines.envelope_fades import shift_fade_point_id
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.models import (
    AutomationPoint,
    EditDecision,
    EnvelopePoint,
    EpisodeProject,
)
from podcast_mcp.models.editorial import SeamLevels
from podcast_mcp.models.pending_ops import ENVELOPE_POINTS_MAX

SEAM_PREFIX = "seam:"
_EPS = 1e-9
# About a sixth of a decibel: a ramp that a short cut shortens needs no extra points.
_LEVEL_TOLERANCE = 0.02
# About a decibel. Later cuts shift a level by less, but for dozens of them in one short fade.
_REDRAWN = 0.12


def _at(value: float, other: float) -> bool:
    return abs(value - other) <= _EPS


def _between(left: EnvPoint, right: EnvPoint, time: float) -> float:
    span = right.time - left.time
    return left.value + (right.value - left.value) * (time - left.time) / span


def level_before(points: Sequence[EnvPoint], time: float) -> float:
    """The level the curve reaches as it arrives at ``time``; 1 for an empty curve."""
    left = next((p for p in reversed(points) if p.time < time - _EPS), None)
    right = next((p for p in points if p.time >= time - _EPS), None)
    if left is None:
        return 1.0 if right is None else right.value
    if right is None:
        return left.value
    return right.value if _at(right.time, time) else _between(left, right, time)


def level_after(points: Sequence[EnvPoint], time: float) -> float:
    """The level the curve has from ``time`` on; 1 for an empty curve."""
    left = next((p for p in reversed(points) if p.time <= time + _EPS), None)
    right = next((p for p in points if p.time > time + _EPS), None)
    if left is None:
        return 1.0 if right is None else right.value
    if right is None or _at(left.time, time):
        return left.value
    return _between(left, right, time)


def _same_level(a: float, b: float) -> bool:
    return abs(a - b) <= _LEVEL_TOLERANCE * max(abs(a), abs(b)) + _EPS


def _still(now: float, then: float) -> bool:
    """Whether a level is the one a cut left, allowing for what later cuts may shift it by."""
    return abs(now - then) <= _REDRAWN * max(abs(now), abs(then)) + _LEVEL_TOLERANCE


@dataclass(frozen=True)
class _Join:
    """Where one piece of the curve ends (``end``) and the next starts, and the level at each."""

    end: float
    start: float
    level_out: float
    level_in: float


def _shifted(points: Iterable[EnvPoint], delta: float, seam: float) -> list[EnvPoint]:
    """``points`` moved by ``delta``; one that lands on ``seam`` sits exactly on it."""
    out: list[EnvPoint] = []
    for point in points:
        moved = max(point.time + delta, 0.0)
        time = seam if _at(moved, seam) else moved
        new_id = shift_fade_point_id(point.id, point.time, time, point.value)
        out.append(EnvPoint(new_id, time, point.value))
    return out


def _joined(pieces: Sequence[Sequence[EnvPoint]], joins: Sequence[_Join]) -> list[EnvPoint]:
    """The pieces in order, with the fewest seam points that keep the level at every join.

    Never empty: an empty curve is one somebody cleared, and Restore leaves that alone.
    """
    kept: list[list[EnvPoint]] = []
    for index, piece in enumerate(pieces):
        edges = [j.end for j in joins[index : index + 1]]
        edges += [j.start for j in joins[max(index - 1, 0) : index]]
        kept.append(
            [
                p
                for p in piece
                if not (p.id.startswith(SEAM_PREFIX) and any(_at(p.time, t) for t in edges))
            ]
        )
    # An old seam point may be the only thing between a kept point and the join, so the
    # pieces as they are come second.
    return _fitted(kept, joins) or _fitted(pieces, joins) or [p for piece in pieces for p in piece]


def _fitted(pieces: Sequence[Sequence[EnvPoint]], joins: Sequence[_Join]) -> list[EnvPoint] | None:
    used = {p.id for piece in pieces for p in piece}
    # (join, side): side 0 closes the piece before the join, side 1 opens the one after it.
    slots = [(i, side) for i in range(len(joins)) for side in (1, 0)]
    for count in range(len(slots) + 1):
        for chosen in combinations(slots, count):
            result = list(pieces[0])
            number = 0
            for i, join in enumerate(joins):
                for side, time, value in (
                    (0, join.end, join.level_out),
                    (1, join.start, join.level_in),
                ):
                    if (i, side) not in chosen:
                        continue
                    while f"{SEAM_PREFIX}{number}" in used:
                        number += 1
                    result.append(EnvPoint(f"{SEAM_PREFIX}{number}", max(time, 0.0), value))
                    number += 1
                result.extend(pieces[i + 1])
            if result and all(
                (j.end <= _EPS or _same_level(level_before(result, j.end), j.level_out))
                and _same_level(level_after(result, j.start), j.level_in)
                for j in joins
            ):
                return result
    return None


def _ordered(points: Iterable[EnvPoint]) -> list[EnvPoint]:
    return sorted(points, key=lambda p: p.time)


def _not_after(point: EnvPoint, time: float) -> EnvPoint:
    return point if point.time <= time else point._replace(time=time)


def cut_points(points: Sequence[EnvPoint], start: float, end: float) -> list[EnvPoint]:
    """The curve with ``[start, end)`` taken out and closed up."""
    if not points or end <= start:
        return list(points)
    pts = _ordered(points)
    left = [_not_after(p, start) for p in pts if p.time <= start + _EPS]
    right = _shifted((p for p in pts if p.time >= end - _EPS), start - end, start)
    join = _Join(start, start, level_before(pts, start), level_after(pts, end))
    return _joined([left, right], [join])


def _split_at(
    pts: Sequence[EnvPoint], at: float, after: Collection[str] | None
) -> tuple[list[EnvPoint], list[EnvPoint]]:
    """Points before and after an opening at ``at``; ``after`` names the ones there that follow it."""
    here = [p for p in pts if _at(p.time, at)]
    if after is None:
        # Of a step there, the level it comes from stays and the level it goes to follows.
        moving = here[1:] if len(here) > 1 and at > _EPS else here
    else:
        first = next((i for i, p in enumerate(here) if p.id in after), len(here))
        moving = here[first:]
    ids = {p.id for p in moving}
    left = [
        _not_after(p, at)
        for p in pts
        if p.time < at - _EPS or (_at(p.time, at) and p.id not in ids)
    ]
    return left, [*moving, *(p for p in pts if p.time > at + _EPS)]


def open_points(
    points: Sequence[EnvPoint], at: float, duration: float, *, after: Collection[str] | None = None
) -> list[EnvPoint]:
    """The curve with ``duration`` of time opened at ``at``."""
    if not points or duration <= 0:
        return list(points)
    pts = _ordered(points)
    left, right = _split_at(pts, at, after)
    join = _Join(at, at + duration, level_before(pts, at), level_after(pts, at))
    return _joined([left, _shifted(right, duration, at + duration)], [join])


@dataclass(frozen=True)
class CurveSlice:
    """The curve over one span: its inner points from the span's start, and its end levels."""

    points: tuple[EnvPoint, ...]
    first: float
    last: float


def slice_points(points: Sequence[EnvPoint], start: float, end: float) -> CurveSlice:
    pts = _ordered(points)
    inside = [p for p in pts if start + _EPS < p.time < end - _EPS]
    return CurveSlice(
        tuple(p._replace(time=p.time - start) for p in inside),
        level_after(pts, start),
        level_before(pts, end),
    )


def fill_points(
    points: Sequence[EnvPoint], at: float, duration: float, piece: CurveSlice
) -> list[EnvPoint]:
    """The curve with ``piece`` in the ``duration`` that was opened at ``at``."""
    if not points and not piece.points and _same_level(piece.first, 1.0):
        return list(points)
    pts = _ordered(points)
    end = at + duration
    left = [_not_after(p, at) for p in pts if p.time <= at + _EPS]
    right = [p._replace(time=max(p.time, end)) for p in pts if p.time >= end - _EPS]
    used = {p.id for p in (*left, *right)}
    inner = [p._replace(id=_fresh(p.id, used), time=at + p.time) for p in piece.points]
    joins = [
        _Join(at, at, level_before(pts, at), piece.first),
        _Join(end, end, piece.last, level_after(pts, end)),
    ]
    return _joined([left, inner, right], joins)


def _fresh(point_id: str, used: set[str]) -> str:
    new_id, number = point_id, 1
    while new_id in used:
        number += 1
        new_id = f"{point_id}:{number}"
    used.add(new_id)
    return new_id


class CurveKey(NamedTuple):
    """A saved curve, or with ``decision_id`` the new curve a waiting change would write."""

    track_id: str
    parameter: str
    decision_id: str | None = None


_Change = Callable[[CurveKey, list[EnvPoint]], list[EnvPoint]]


def _points(points: Iterable[AutomationPoint | EnvelopePoint]) -> list[EnvPoint]:
    return [EnvPoint(p.id, p.time, p.value) for p in points]


def _saved(points: Iterable[EnvPoint]) -> list[AutomationPoint]:
    return [AutomationPoint(id=p.id, time=p.time, value=p.value) for p in points]


def _proposed(points: Iterable[EnvPoint]) -> list[EnvelopePoint]:
    return [EnvelopePoint(id=p.id, time=p.time, value=p.value) for p in points]


def _curve_tracks(edit: EditDecision) -> list[str]:
    if edit.envelope_proposal is not None:
        return [edit.envelope_proposal.track_id]
    if edit.ducking_proposal is not None and edit.ducking_proposal.expected_points is not None:
        return edit.ducking_proposal.target_track_ids[:1]
    return []


def _change_curves(
    project: EpisodeProject,
    track_ids: Collection[str],
    change: _Change,
    times: Callable[[float], float],
) -> None:
    """Apply ``change`` to the saved curves of ``track_ids`` and to the ones waiting for approval.

    A waiting change names the curve it was made against, so both move alike or its approval
    would be refused as a conflict. ``times`` moves the ends of a waiting change with no points.
    """
    tracks = set(track_ids)

    def within_limit(key: CurveKey, points: list[EnvPoint]) -> list[EnvPoint]:
        # A saved project may not hold a longer waiting change, so there the level gives way.
        changed = change(key, points)
        if len(changed) <= ENVELOPE_POINTS_MAX:
            return changed
        return [p for p in changed if not p.id.startswith(SEAM_PREFIX)]

    curves = [
        env.model_copy(
            update={
                "points": _saved(
                    within_limit(CurveKey(env.track_id, env.parameter), _points(env.points))
                )
            }
        )
        if env.track_id in tracks and env.points
        else env
        for env in project.mix.automation_envelopes
    ]
    if any(
        new is not old for new, old in zip(curves, project.mix.automation_envelopes, strict=True)
    ):
        # A scratch copy shares the section with the real project, so it is replaced whole.
        project.mix = project.mix.model_copy(update={"automation_envelopes": curves})
    project.editorial.edit_decisions = [
        _changed_proposal(edit, within_limit, times)
        if not edit.applied and tracks.intersection(_curve_tracks(edit))
        else edit
        for edit in project.editorial.edit_decisions
    ]


def _changed_proposal(
    edit: EditDecision,
    change: _Change,
    times: Callable[[float], float],
) -> EditDecision:
    if (duck := edit.ducking_proposal) is not None and duck.expected_points is not None:
        expected = change(
            CurveKey(duck.target_track_ids[0], "volume"), _points(duck.expected_points)
        )
        return edit.model_copy(
            update={
                "ducking_proposal": duck.model_copy(update={"expected_points": _proposed(expected)})
            }
        )
    if (env := edit.envelope_proposal) is None:
        return edit
    saved = CurveKey(env.track_id, "volume")
    points = change(saved._replace(decision_id=edit.id), _points(env.points)) if env.points else []
    update: dict[str, object] = {"points": _proposed(points), "point_count": len(points)}
    if env.expected_points:
        update["expected_points"] = _proposed(change(saved, _points(env.expected_points)))
    start = min(p.time for p in points) if points else times(edit.start)
    end = max(p.time for p in points) if points else times(edit.end)
    return edit.model_copy(
        update={
            "envelope_proposal": env.model_copy(update=update),
            "start": start,
            "end": max(start, end),
        }
    )


def cut_levels(
    project: EpisodeProject, spans: Sequence[tuple[float, float]], track_ids: Collection[str]
) -> None:
    """Take disjoint ``spans`` out of the volume curves of ``track_ids``."""
    latest_first = sorted(spans, reverse=True)

    def change(_key: CurveKey, points: list[EnvPoint]) -> list[EnvPoint]:
        for start, end in latest_first:
            points = cut_points(points, start, end)
        return points

    def times(value: float) -> float:
        for start, end in latest_first:
            value = value - (end - start) if value >= end else min(value, start)
        return value

    _change_curves(project, track_ids, change, times)


def open_levels(
    project: EpisodeProject, at: float, duration: float, track_ids: Collection[str]
) -> None:
    """Open ``duration`` of time at ``at`` in the volume curves of ``track_ids``."""
    _change_curves(
        project,
        track_ids,
        lambda _key, points: open_points(points, at, duration),
        lambda value: start_after_insert(value, at, duration),
    )


def move_levels(
    project: EpisodeProject, start: float, end: float, to: float, track_ids: Collection[str]
) -> None:
    """Move the volume curves over ``[start, end)`` to ``to``, a time counted without that part."""

    def change(_key: CurveKey, points: list[EnvPoint]) -> list[EnvPoint]:
        piece = slice_points(points, start, end)
        closed = cut_points(points, start, end)
        if piece.points and [(p.id.startswith(SEAM_PREFIX), p.value) for p in closed] == [
            (True, 1.0)
        ]:
            closed = []  # a stand-in for the points this puts back below
        opened = open_points(closed, to, end - start)
        return fill_points(opened, to, end - start, piece)

    _change_curves(project, track_ids, change, lambda value: value)


def capture_levels(
    project: EpisodeProject, start: float, end: float, track_ids: Collection[str]
) -> list[SeamLevels]:
    """What a cut of ``[start, end)`` will take from each volume curve, for Restore."""
    curves = [
        (CurveKey(env.track_id, env.parameter), _points(env.points))
        for env in project.mix.automation_envelopes
    ]
    curves += [
        (CurveKey(env.track_id, "volume", edit.id), _points(env.points))
        for edit in project.editorial.edit_decisions
        if not edit.applied and (env := edit.envelope_proposal) is not None
    ]
    return [
        _captured(key, _ordered(points), start, end)
        for key, points in curves
        if key.track_id in track_ids and points
    ]


def _captured(key: CurveKey, points: list[EnvPoint], start: float, end: float) -> SeamLevels:
    piece = slice_points(points, start, end)
    at_end = _shifted((p for p in points if _at(p.time, end)), start - end, start)
    return SeamLevels(
        **key._asdict(),
        points=_saved(piece.points),
        first=piece.first,
        last=piece.last,
        level_out=level_before(points, start),
        level_in=level_after(points, end),
        after=[p.id for p in at_end],
    )


def _audio_beside(
    project: EpisodeProject, track_id: str, start: float, end: float
) -> tuple[float, float]:
    """Where the track's audio stops before ``start`` and goes on after ``end``.

    Time added at the seam since the cut lies in between, at a level nobody drew.
    """
    clips = [c for c in project.clips if c.track_id == track_id]
    return (
        max((c.timeline_end for c in clips if c.timeline_end <= start + SPAN_EPS_S), default=start),
        min((c.timeline_start for c in clips if c.timeline_start >= end - SPAN_EPS_S), default=end),
    )


def restore_levels(
    project: EpisodeProject,
    levels: Iterable[SeamLevels],
    at: float,
    duration: float,
    track_ids: Collection[str],
) -> None:
    """Open the span a cut took out of the volume curves and put back what it held.

    A curve somebody cleared after the cut, or drew anew where the cut was, only opens. A
    waiting change gets its own points back, also once it is approved, and the curve it was
    made against does too while that is still the saved one.
    """
    taken = {CurveKey(row.track_id, row.parameter, row.decision_id): row for row in levels}
    for record in project.editorial.edit_log:
        for key in [key for key in taken if key.decision_id in record.decision_ids]:
            taken[key._replace(decision_id=None)] = taken[key]
    saved = {
        CurveKey(env.track_id, env.parameter): _points(env.points)
        for env in project.mix.automation_envelopes
    }

    def change(key: CurveKey, points: list[EnvPoint]) -> list[EnvPoint]:
        row = taken.get(key)
        if row is None or (key.decision_id is None and points != saved.get(key)):
            return open_points(points, at, duration)
        opened = open_points(points, at, duration, after=row.after)
        out, back = _audio_beside(project, key.track_id, at, at + duration)
        if not (
            any(_still(level_before(opened, time), row.level_out) for time in (at, out))
            and any(
                _still(level_after(opened, time), row.level_in) for time in (at + duration, back)
            )
        ):
            return open_points(points, at, duration)
        piece = CurveSlice(tuple(_points(row.points)), row.first, row.last)
        filled = fill_points(opened, at, duration, piece)
        drawn = sum(not p.id.startswith(SEAM_PREFIX) for p in filled)
        return filled if drawn <= ENVELOPE_POINTS_MAX else opened

    _change_curves(
        project, track_ids, change, lambda value: start_after_insert(value, at, duration)
    )
