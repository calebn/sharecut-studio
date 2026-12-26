"""Volume points through a ripple: they keep the audio they were drawn on.

A track's volume curve is cut, opened and put back together with its clips. Where two pieces of
the curve meet, a point is added only when the level next to the join would change audibly
without it. Such a point has a ``seam:`` id and goes away again once nothing needs it.

A music track's curve also holds the fades and dips that the mix and ducking place again on every
run. The points here are ``loosened`` (``engines/envelope_owner.py``), so those stay theirs when
they move. At a join the curve without dips comes first, since the next run starts from that. A
level that only a fade or a dip had gets a seam point that the next run drops.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations, count
from typing import NamedTuple

from podcast_mcp.edits.interval_remap import start_after_insert
from podcast_mcp.engines.ducking import EnvPoint
from podcast_mcp.engines.envelope_owner import (
    LOOSE_DIP_SEAM,
    LOOSE_FADE_SEAM,
    base_points,
    fresh_id,
    is_fade,
    loosened,
    lowered_seam,
    original_id,
    settled,
    timeless_id,
)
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
    """Where one piece of the curve ends (``end``) and the next starts, and the level at each.

    ``base`` holds seam points for both sides with the level there without dips, None where the
    curve has nothing but dips.
    """

    end: float
    start: float
    levels: tuple[float, float]
    base: tuple[EnvPoint | None, EnvPoint | None]


def _is_seam(point: EnvPoint) -> bool:
    return original_id(point.id).startswith(SEAM_PREFIX)


def _shifted(points: Iterable[EnvPoint], delta: float, seam: float) -> list[EnvPoint]:
    """``points`` moved by ``delta``; one that lands on ``seam`` sits exactly on it."""
    out: list[EnvPoint] = []
    for point in points:
        moved = max(point.time + delta, 0.0)
        out.append(EnvPoint(point.id, seam if _at(moved, seam) else moved, point.value))
    return out


# (join, side): side 0 closes the piece before the join, side 1 opens the one after it.
_Slot = tuple[int, int]
_Pieces = Sequence[Sequence[EnvPoint]]
_Seams = Mapping[_Slot, Sequence[EnvPoint]]


def _joined(pieces: _Pieces, joins: Sequence[_Join]) -> list[EnvPoint]:
    """The pieces in order, with the fewest seam points that keep the level at every join.

    Never empty: an empty curve is one somebody cleared, and Restore leaves that alone.
    """
    kept: list[list[EnvPoint]] = []
    for index, piece in enumerate(pieces):
        edges = [j.end for j in joins[index : index + 1]]
        edges += [j.start for j in joins[max(index - 1, 0) : index]]
        kept.append([p for p in piece if not (_is_seam(p) and any(_at(p.time, t) for t in edges))])
    levels = {(i, side): join.levels[side] for i, join in enumerate(joins) for side in (0, 1)}
    base = {
        (i, side): seam
        for i, join in enumerate(joins)
        for side, seam in enumerate(join.base)
        if seam is not None
    }
    seams = _fewest(
        [base_points(piece) for piece in kept],
        joins,
        {slot: seam.value for slot, seam in base.items()},
        lambda chosen: {slot: [base[slot]] for slot in chosen},
    )
    own = _over_dips(kept, {slot: seam for slot, [seam] in seams.items()}, levels)

    def with_dips(chosen: Collection[_Slot]) -> _Seams:
        # Of two seam points on one side, the outer one is what the join sounds like.
        dips = {slot: [EnvPoint(LOOSE_DIP_SEAM, 0.0, levels[slot])] for slot in chosen}
        return {
            slot: [*own.get(slot, []), *dips.get(slot, [])][:: 1 if slot[1] else -1]
            for slot in levels
        }

    return _spliced(kept, joins, _fewest(kept, joins, levels, with_dips))


def _over_dips(
    pieces: _Pieces, seams: Mapping[_Slot, EnvPoint], levels: Mapping[_Slot, float]
) -> dict[_Slot, list[EnvPoint]]:
    """The seam points of the curve without dips as they are in the whole one, with their own ids."""
    whole = [p for piece in pieces for p in piece]
    used = {name for p in whole for name in (p.id, original_id(p.id))}
    names = (name for n in count() if (name := f"{SEAM_PREFIX}{n}") not in used)
    out: dict[_Slot, list[EnvPoint]] = {}
    for slot, seam in sorted(seams.items()):
        named = seam if is_fade(seam) else seam._replace(id=next(names))
        level = levels[slot]
        out[slot] = [lowered_seam(named, level, whole) if level < seam.value - _EPS else named]
    return out


def _fewest(
    pieces: _Pieces,
    joins: Sequence[_Join],
    levels: Mapping[_Slot, float],
    make: Callable[[Collection[_Slot]], _Seams],
) -> _Seams:
    """The fewest seam points with which the joined pieces have ``levels`` next to the joins."""
    for size in range(len(levels)):
        for chosen in combinations(sorted(levels, key=lambda slot: (slot[0], -slot[1])), size):
            seams = make(chosen)
            points = _spliced(pieces, joins, seams)
            if points and all(
                _holds(points, joins[i], side, levels[i, side]) for i, side in levels
            ):
                return seams
    return make(levels)


def _holds(points: Sequence[EnvPoint], join: _Join, side: int, level: float) -> bool:
    if side:
        return _same_level(level_after(points, join.start), level)
    return join.end <= _EPS or _same_level(level_before(points, join.end), level)


def _spliced(pieces: _Pieces, joins: Sequence[_Join], seams: _Seams) -> list[EnvPoint]:
    """The pieces in order with the seam points of each join.

    Those go outside any points right at the join, since the outer ones are what sounds there.
    """
    out = list(pieces[0])
    for i, join in enumerate(joins):
        piece = pieces[i + 1]
        tail = len(out)
        while tail and _at(out[tail - 1].time, join.end):
            tail -= 1
        head = 0
        while head < len(piece) and _at(piece[head].time, join.start):
            head += 1
        closes = out[tail].time if tail < len(out) else max(join.end, 0.0)
        opens = piece[head - 1].time if head else max(join.start, 0.0)
        out[tail:tail] = [p._replace(time=closes) for p in seams.get((i, 0), ())]
        out.extend(piece[:head])
        out.extend(p._replace(time=opens) for p in seams.get((i, 1), ()))
        out.extend(piece[head:])
    return out


def _base_seam(base: Sequence[EnvPoint], time: float, level: float) -> EnvPoint | None:
    """A seam point for the curve without dips. Between two points of a fade it is the fade's."""
    if not base:
        return None
    beside = [p for p in base if _at(p.time, time)] or [
        *[p for p in base if p.time < time][-1:],
        *[p for p in base if p.time > time][:1],
    ]
    return EnvPoint(LOOSE_FADE_SEAM if all(map(is_fade, beside)) else SEAM_PREFIX, time, level)


def _join(points: Sequence[EnvPoint], out: float, into: float, end: float, start: float) -> _Join:
    """The join of the curve up to ``out``, which ends at ``end``, and from ``into``, at ``start``."""
    base = base_points(points)
    return _Join(
        end,
        start,
        (level_before(points, out), level_after(points, into)),
        (
            _base_seam(base, out, level_before(base, out)),
            _base_seam(base, into, level_after(base, into)),
        ),
    )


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
    join = _join(pts, start, end, start, start)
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
        first = next((i for i, p in enumerate(here) if timeless_id(p) in after), len(here))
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
    join = _join(pts, at, at, at, at + duration)
    return _joined([left, _shifted(right, duration, at + duration)], [join])


@dataclass(frozen=True)
class CurveSlice:
    """The curve over one span: its inner points from the span's start, and its end levels.

    Under dips, or with a fade in it, seam points at both ends hold the curve without dips there.
    """

    points: tuple[EnvPoint, ...]
    first: float
    last: float


def slice_points(points: Sequence[EnvPoint], start: float, end: float) -> CurveSlice:
    pts = _ordered(points)
    piece = [p._replace(time=p.time - start) for p in pts if start + _EPS < p.time < end - _EPS]
    first, last = level_after(pts, start), level_before(pts, end)
    base = base_points(pts)
    if base != pts or any(map(is_fade, pts)):
        opens = _base_seam(base, start, level_after(base, start))
        closes = _base_seam(base, end, level_before(base, end))
        if opens and closes:
            piece = [opens._replace(time=0.0), *piece, closes._replace(time=end - start)]
    return CurveSlice(tuple(piece), first, last)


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
    inner = [EnvPoint(fresh_id(p.id, used), at + p.time, p.value) for p in piece.points]
    base = base_points(inner)
    opens = _base_seam(base, at, level_after(base, at))
    closes = _base_seam(base, end, level_before(base, end))
    around = [*pts, *inner]
    if base_points(around) == around and not any(map(is_fade, around)):
        # All of it is the user's.
        opens = EnvPoint(SEAM_PREFIX, at, piece.first)
        closes = EnvPoint(SEAM_PREFIX, end, piece.last)
    before, after = _join(pts, at, at, at, at), _join(pts, end, end, end, end)
    joins = [
        _Join(at, at, (before.levels[0], piece.first), (before.base[0], opens)),
        _Join(end, end, (piece.last, after.levels[1]), (closes, after.base[1])),
    ]
    return _joined([left, inner, right], joins)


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
        changed = change(key, loosened(points))
        if len(changed) > ENVELOPE_POINTS_MAX:
            changed = [p for p in changed if not _is_seam(p)]
        return settled(changed)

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
        if piece.points and [(_is_seam(p), p.value) for p in closed] == [(True, 1.0)]:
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
        _captured(key, _ordered(loosened(points)), start, end)
        for key, points in curves
        if key.track_id in track_ids and points
    ]


def _captured(key: CurveKey, points: list[EnvPoint], start: float, end: float) -> SeamLevels:
    piece = slice_points(points, start, end)
    base = base_points(points)
    return SeamLevels(
        **key._asdict(),
        points=_saved(settled(piece.points)),
        first=piece.first,
        last=piece.last,
        level_out=level_before(base, start),
        level_in=level_after(base, end),
        after=[timeless_id(p) for p in points if _at(p.time, end)],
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
        CurveKey(env.track_id, env.parameter): loosened(_points(env.points))
        for env in project.mix.automation_envelopes
    }

    def change(key: CurveKey, points: list[EnvPoint]) -> list[EnvPoint]:
        row = taken.get(key)
        if row is None or (key.decision_id is None and points != saved.get(key)):
            return open_points(points, at, duration)
        opened = open_points(points, at, duration, after=row.after)
        out, back = _audio_beside(project, key.track_id, at, at + duration)
        piece = CurveSlice(tuple(loosened(_points(row.points))), row.first, row.last)
        base, removed = base_points(opened), base_points(piece.points)

        def fades(edge: Sequence[EnvPoint], beside: Sequence[EnvPoint]) -> bool:
            # Then and now, nobody but the mix set the level here, and that one may move.
            return any(map(is_fade, edge)) and any(map(is_fade, beside))

        drawn = [p for p in base if not _is_seam(p)]
        left = [p for p in drawn if p.time <= at + _EPS]
        right = [p for p in drawn if p.time >= at + duration - _EPS]

        # A cut from before the record held the levels without dips has those with them.
        before = [level_before(curve, t) for curve in (base, opened) for t in (at, out)]
        after = [level_after(curve, t) for curve in (base, opened) for t in (at + duration, back)]
        if not (
            at <= _EPS
            or fades(removed[:1], left[-1:])
            or any(_still(level, row.level_out) for level in before)
        ) or not (
            fades(removed[-1:], right[:1]) or any(_still(level, row.level_in) for level in after)
        ):
            return open_points(points, at, duration)
        filled = fill_points(opened, at, duration, piece)
        kept = sum(not _is_seam(p) for p in filled)
        return filled if kept <= ENVELOPE_POINTS_MAX else opened

    _change_curves(
        project, track_ids, change, lambda value: start_after_insert(value, at, duration)
    )
