"""Volume points of clips that are dragged or trimmed on their own, while the rest stays.

The points over a dragged clip go along, and it sounds as it did. Every clip that stays keeps its
points and its level, also where a dragged one was or where it lands. Two kinds of generated points
don't go along: a mix's fades belong to the ends of the track, and dips to the speech.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import cache
from itertools import count, pairwise
from types import MappingProxyType
from typing import Any, NamedTuple

from podcast_mcp.edits.envelope_ripple import (
    SEAM_PREFIX,
    CurveKey,
    Join,
    automation_points,
    change_curves,
    curve_tracks,
    envelope_points,
    joined,
    level_after,
    level_before,
    same_level,
    slice_points,
)
from podcast_mcp.engines.duck_dips import (
    Talk,
    follow_speech,
    read_dips,
    talk_in,
    without_settings,
)
from podcast_mcp.engines.ducking import EnvPoint
from podcast_mcp.engines.envelope_fades import fade_lengths, fade_targets, merge_fades
from podcast_mcp.engines.envelope_owner import (
    as_drawn,
    base_points,
    fade_slot,
    fresh_id,
    loosened,
    lowered_seam,
    settled,
    without_ramps,
)
from podcast_mcp.models import AutomationEnvelope, Clip, EpisodeProject
from podcast_mcp.models.editorial import SeamLevels
from podcast_mcp.models.pending_ops import ENVELOPE_POINTS_MAX
from podcast_mcp.util.intervals import (
    HalfOpenIntervalIndex,
    intersect_intervals,
    merge_intervals,
    subtract_intervals,
)

_EPS = 1e-9
#: Clips this close touch, and moves this alike are one.
_TOUCH = 1e-6
#: A clip is dragged or nudged over many times, so what a level may shift by adds up.
_TOLERANCE = 1e-4

_Span = tuple[float, float]


class _Place(NamedTuple):
    track_id: str
    start: float
    end: float

    @classmethod
    def of(cls, clip: Clip) -> _Place:
        return cls(clip.track_id, clip.timeline_start, clip.timeline_end)

    @property
    def span(self) -> _Span:
        return self.start, self.end


class _Block(NamedTuple):
    """Clips that were dragged as one, with the pauses between them."""

    was: _Place
    now: _Place


class _Lane:
    """Where clips are on one track, to look only at the ones near a time."""

    def __init__(self, spans: list[_Span]) -> None:
        self._spans = spans
        self._index = HalfOpenIntervalIndex.build(spans)
        self.playing = merge_intervals(spans)

    def over(self, start: float, end: float, after: int = -1) -> list[_Span]:
        """The clips over a stretch, of those later in the list than ``after``."""
        found = self._index.overlapping_ordinals(start + _TOUCH, end - _TOUCH)
        return [self._spans[i] for i in found if i > after]

    def touches(self, start: float, end: float) -> tuple[bool, bool]:
        """Whether a clip ends where a stretch without clips starts, and one starts at its end."""
        return (
            self._index.overlaps(start - 2 * _TOUCH, start - _EPS),
            self._index.overlaps(end + _EPS, end + 2 * _TOUCH),
        )


class _Lanes(dict[str, _Lane]):
    @classmethod
    def of(cls, places: Iterable[_Place]) -> _Lanes:
        spans: dict[str, list[_Span]] = defaultdict(list)
        for place in places:
            spans[place.track_id].append(place.span)
        return cls({track_id: _Lane(found) for track_id, found in spans.items()})

    def __missing__(self, track_id: str) -> _Lane:
        return _Lane([])


def _blocks(dragged: Iterable[tuple[_Place, _Place]], stays: Sequence[_Place]) -> list[_Block]:
    """``dragged`` clips together where no other clip lies between them, before or after."""
    moves = sorted(dragged)
    before = _Lanes.of([*stays, *(was for was, _ in moves)])
    after = _Lanes.of([*stays, *(now for _, now in moves)])
    blocks: list[_Block] = []
    for was, now in moves:
        if blocks:
            left = blocks[-1]
            if (
                (left.was.track_id, left.now.track_id) == (was.track_id, now.track_id)
                and abs((now.start - was.start) - (left.now.start - left.was.start)) <= _TOUCH
                and not before[was.track_id].over(left.was.end, was.start)
                and not after[now.track_id].over(left.now.end, now.start)
            ):
                ends = max(left.was.end, was.end), max(left.now.end, now.end)
                blocks[-1] = _Block(left.was._replace(end=ends[0]), left.now._replace(end=ends[1]))
                continue
        blocks.append(_Block(was, now))
    return blocks


class _Line:
    """A volume curve, to look only at the points near a time."""

    def __init__(self, points: Iterable[EnvPoint]) -> None:
        self.points = list(points)
        self._times = [p.time for p in self.points]
        base = base_points(self.points)
        #: The curve without dips.
        self.base = self if base == self.points else _Line(base)

    def near(self, start: float, end: float) -> list[EnvPoint]:
        """The points of a stretch and the ones beside it, which give its levels."""
        first = bisect_left(self._times, start - _EPS)
        return self.points[max(first - 1, 0) : bisect_right(self._times, end + _EPS) + 1]

    def within(self, start: float, end: float) -> list[list[EnvPoint]]:
        """The points at the start of a stretch, inside it and at its end."""
        cuts = [
            bisect_left(self._times, start - _EPS),
            bisect_right(self._times, start + _EPS),
            bisect_left(self._times, end - _EPS),
            bisect_right(self._times, end + _EPS),
        ]
        return [self.points[a:b] for a, b in pairwise(cuts)]

    def loudest(self, start: float, end: float) -> float:
        near = self.near(start, end)
        inside = (p.value for p in near if start < p.time < end)
        return max(level_after(near, start), level_before(near, end), *inside)


@dataclass(frozen=True)
class _Piece:
    """A part of a curve: its points, where it plays, and the levels there."""

    points: list[EnvPoint]
    start: float
    end: float
    levels: tuple[float, float]
    #: Those levels without dips; None for a curve of nothing but dips.
    base: tuple[EnvPoint, EnvPoint] | None

    @classmethod
    def of(cls, line: _Line, points: Iterable[EnvPoint], source: _Span, start: float) -> _Piece:
        """What ``line`` plays over ``source``, at ``start``, with ``points`` of it."""
        end = source[1]
        if start != source[0]:
            end = start + (source[1] - source[0])
            points = [p._replace(time=start + (p.time - source[0])) for p in points]
        near, bare = line.near(*source), line.base.near(*source)
        base = (
            EnvPoint(SEAM_PREFIX, start, level_after(bare, source[0])),
            EnvPoint(SEAM_PREFIX, end, level_before(bare, source[1])),
        )
        levels = level_after(near, source[0]), level_before(near, source[1])
        piece = cls(list(points), start, end, levels, base if bare or not near else None)
        return piece._held(near)

    @classmethod
    def flat(cls, start: float, end: float, level: float) -> _Piece:
        base = EnvPoint(SEAM_PREFIX, start, level), EnvPoint(SEAM_PREFIX, end, level)
        return cls([], start, end, (level, level), base)

    def _held(self, line: Sequence[EnvPoint]) -> _Piece:
        """With its levels held at both ends where its points alone don't reach them."""
        points = self.points
        if not points and same_level(*self.levels, _TOLERANCE):
            return self
        opens, closes = self.base or (
            EnvPoint(SEAM_PREFIX, self.start, self.levels[0]),
            EnvPoint(SEAM_PREFIX, self.end, self.levels[1]),
        )
        if not points or not same_level(
            level_after(points, self.start), self.levels[0], _TOLERANCE
        ):
            points = [_under_dip(opens, self.levels[0], line), *points]
        if not same_level(level_before(points, self.end), self.levels[1], _TOLERANCE):
            points = [*points, _under_dip(closes, self.levels[1], line)]
        return replace(self, points=points)


def _under_dip(seam: EnvPoint, level: float, line: Sequence[EnvPoint]) -> EnvPoint:
    return lowered_seam(seam, level, line) if level < seam.value - _EPS else seam


def _between(line: _Line, span: _Span, playing: Sequence[_Span]) -> _Piece | None:
    """What stays of ``line`` in a stretch that nothing was dragged from or to; None for nothing."""
    start, end = span
    first = bisect_right(playing, start + _EPS, key=lambda played: played[1])
    last = bisect_left(playing, end - _EPS, key=lambda played: played[0])
    heard = [(max(a, start), min(b, end)) for a, b in playing[first:last]]
    at_start, points, at_end = line.within(start, end)
    if start <= _EPS:
        points = [*at_start, *points]
    elif heard and heard[0][0] <= start + _TOUCH:
        points = [*at_start[-1:], *points]
    if heard and heard[-1][1] >= end - _TOUCH:
        points = [*points, *at_end[:1]]
    times = [t for part in (*heard[:1], *heard[-1:]) for t in part]
    times += [p.time for p in (*points[:1], *points[-1:])]
    if not times:
        return None
    return _Piece.of(line, points, (min(times), max(times)), min(times))


def _brought(
    block: _Block, line: _Line, beside: _Lane, own: Sequence[_Span], free: Sequence[_Span]
) -> Iterator[_Piece]:
    """What a block brings of ``line`` to ``free``, where it lands on no other clip.

    ``own`` is where it lay on none. Points under another clip are that one's, so there the
    block plays on at the level beside it, or at the loudest one it had.
    """
    was, now = block
    by = was.start - now.start
    for start, end in free:
        # The ends as they are saved: a sum can differ in the last digit.
        source = (
            was.start if start == now.start else start + by,
            was.end if end == now.end else end + by,
        )
        pieces: list[_Piece] = []
        for a, b in intersect_intervals([source], own):
            left_stays, right_stays = beside.touches(a, b)
            first, inner, last = line.within(a, b)
            # Where it touches a clip that stays, that keeps the points. Of a step there, each
            # clip has its own side.
            points = [
                *(first[1:] if left_stays else first),
                *inner,
                *(last[:-1] if right_stays else last),
            ]
            pieces.append(_Piece.of(line, points, (a, b), start + (a - source[0])))
        yield from pieces
        for a, b in _wide(subtract_intervals([(start, end)], [(p.start, p.end) for p in pieces])):
            left = [p.levels[1] for p in pieces if p.end <= a + _TOUCH]
            right = [p.levels[0] for p in pieces if p.start >= b - _TOUCH]
            level = [*left[-1:], *right[:1]] or [line.loudest(*source)]
            yield _Piece.flat(a, b, level[0])


def _wide(spans: Iterable[_Span]) -> list[_Span]:
    return [(a, b) for a, b in spans if b - a > _TOUCH]


def _telling(points: Sequence[EnvPoint], time: float, step: int) -> int:
    """How many of ``points``, from a join at ``time`` on, tell the levels there."""
    for number, point in enumerate(points if step > 0 else reversed(points), 1):
        if (point.time - time) * step > _EPS and base_points([point]):
            return number
    return len(points)


def _put_together(pieces: Iterable[_Piece]) -> list[EnvPoint]:
    out: list[EnvPoint] = []
    left: _Piece | None = None
    for piece in sorted(pieces, key=lambda piece: piece.start):
        if left is None:
            out = list(piece.points)
        else:
            join = Join(
                left.end,
                piece.start,
                (left.levels[1], piece.levels[0]),
                (left.base and left.base[1], piece.base and piece.base[0]),
            )
            tail = len(out) - _telling(out, left.end, -1)
            head = _telling(piece.points, piece.start, 1)
            out[tail:] = [
                *joined([out[tail:], piece.points[:head]], [join], _TOLERANCE),
                *piece.points[head:],
            ]
        left = piece
    if not out and left is not None:
        out = [EnvPoint(SEAM_PREFIX, left.start, left.levels[0])]
    used = {p.id for p in out}
    names = (name for n in count() if (name := f"{SEAM_PREFIX}{n}") not in used)
    seen = {SEAM_PREFIX}
    named: list[EnvPoint] = []
    for point in out:
        if point.id in seen and point.id.startswith(SEAM_PREFIX):
            point = point._replace(id=next(names))
        seen.add(point.id)
        # Two sums of the same times can differ in the last digit.
        named.append(point._replace(time=max(point.time, named[-1].time if named else 0.0)))
    return named


def _dragged(
    track_id: str,
    points: Sequence[EnvPoint],
    blocks: Sequence[_Block],
    stays: _Lanes,
    lines: Mapping[str, _Line],
) -> list[EnvPoint]:
    """The curve ``points`` of a track after ``blocks`` of clips were dragged from it or to it.

    ``lines`` has the curves of other tracks that clips came from.
    """
    line, lane = _Line(points), stays[track_id]
    leaving = {
        source: _Lane([b.was.span if b.was.track_id == source else (0.0, 0.0) for b in blocks])
        for source in {b.was.track_id for b in blocks}
    }
    arriving = sorted(
        ((i, b) for i, b in enumerate(blocks) if b.now.track_id == track_id),
        key=lambda numbered: numbered[1].now.start,
    )
    landing = _Lane([block.now.span for _, block in arriving])
    pieces: list[_Piece] = []
    used = {p.id for p in points}
    landed: list[_Span] = []
    for order, (index, block) in enumerate(arriving):
        was, now = block
        source = line if was.track_id == track_id else lines.get(was.track_id)
        if source is None or not source.points:
            continue
        beside = stays[was.track_id]
        # Of two dragged clips on each other, the later one counts.
        under = [*beside.over(*was.span), *leaving[was.track_id].over(*was.span, after=index)]
        own = _wide(subtract_intervals([was.span], under))
        taken = [*lane.over(*now.span), *landing.over(*now.span, after=order)]
        free = _wide(subtract_intervals([now.span], taken))
        for piece in _brought(block, source, beside, own, free):
            if source is not line:
                fresh = [
                    p if p.id == SEAM_PREFIX else p._replace(id=fresh_id(p.id, used))
                    for p in piece.points
                ]
                piece = replace(piece, points=fresh)
            pieces.append(piece)
        landed += free
    if not points and all(not p.points and same_level(p.levels[0], 1.0) for p in pieces):
        return []
    left = [b.was.span for b in blocks if b.was.track_id == track_id]
    taken = merge_intervals([*subtract_intervals(left, lane.playing), *landed])
    ends = [p.time for p in points[-1:]] + [b for _, b in (*lane.playing[-1:], *taken[-1:])]
    for free_span in subtract_intervals([(0.0, 1.0 + max(ends, default=0.0))], taken):
        if stayed := _between(line, free_span, lane.playing):
            pieces.append(stayed)
    return _put_together(pieces)


def _shaped(line: Sequence[EnvPoint], wanted: Mapping[str, float]) -> list[EnvPoint]:
    """``line`` with a fade's inner end kept as the user's point where it shapes the line.

    That is where they added points beside it, and the fade itself goes elsewhere.
    """
    drawn = [p for p in line if fade_slot(p) is None]
    if not drawn:
        return list(line)
    return [
        p._replace(id=f"{SEAM_PREFIX}{slot}")
        if (slot := fade_slot(p))
        and abs(p.time - wanted.get(slot, p.time)) > _TOUCH
        and not same_level(level_before(drawn, p.time), p.value)
        else p
        for p in line
    ]


def _curve_after(
    project: EpisodeProject,
    track_id: str,
    points: list[EnvPoint],
    lengths: tuple[float, float],
    talk: Callable[[], Talk],
    drag: Callable[[Sequence[EnvPoint]], list[EnvPoint]] | None = None,
) -> list[EnvPoint]:
    """A loose volume curve with its line dragged, a mix's fades at the ends of the track, and
    the dips under the speech.

    Dips that somebody edited, or that a cut went through, are a part of the line.
    """
    faded = any(map(fade_slot, base_points(points)))
    if drag is None and not faded:
        return points
    saved = settled(points)
    run = read_dips(saved)
    line = without_ramps(base_points(points) if run else without_settings(points))
    if drag is not None:
        line = drag(line)
    clips = [c for c in project.clips if c.track_id == track_id]
    if faded and clips:
        start = min(c.timeline_start for c in clips)
        end = max(c.timeline_end for c in clips)
        wanted = {slot: time for slot, time, _ in fade_targets(end, *lengths, start)}
        line = merge_fades(settled(_shaped(line, wanted)), end, *lengths, start=start).points
    elif faded:
        line = as_drawn(line, SEAM_PREFIX)
    if run is None:
        return line
    return follow_speech(saved, settled(line), talk()) or line


def refit_fades(
    project: EpisodeProject, track_ids: Collection[str], defaults: Mapping[str, Any]
) -> None:
    """Put a mix's fades at the ends of tracks that begin or end elsewhere now, as a mix would."""
    lengths = fade_lengths(defaults["mix"])
    talk = cache(lambda: talk_in(project))

    def change(key: CurveKey, points: list[EnvPoint]) -> list[EnvPoint]:
        if key.parameter != "volume":
            return points
        return _curve_after(project, key.track_id, points, lengths, talk)

    change_curves(project, track_ids, change, lambda time: time)


def _have_points(project: EpisodeProject, track_ids: Collection[str]) -> bool:
    return any(
        env.points and env.track_id in track_ids for env in project.mix.automation_envelopes
    ) or any(
        not edit.applied and not set(track_ids).isdisjoint(curve_tracks(edit))
        for edit in project.editorial.edit_decisions
    )


@contextmanager
def levels_follow_moves(
    project: EpisodeProject, moves: Iterable[Mapping[str, Any]], defaults: Mapping[str, Any]
) -> Iterator[None]:
    """Drag clips with the volume points over them."""
    to = {str(move["clip_id"]): str(move["track_id"]) for move in moves}
    named = [clip for clip in project.clips if clip.id in to]
    if not _have_points(project, {*to.values(), *(clip.track_id for clip in named)}):
        yield
        return
    was = {clip.id: _Place.of(clip) for clip in named}
    yield
    now = {clip.id: _Place.of(clip) for clip in project.clips}
    dragged = [(was[i], now[i]) for i in was if was[i] != now[i]]
    if dragged:
        still = [place for i, place in now.items() if i not in was or was[i] == place]
        _drag_levels(project, dragged, still, defaults)


def levels_follow_line(
    project: EpisodeProject,
    lanes: tuple[str, str],
    line: Sequence[_Span],
    heard: Mapping[str, Sequence[_Span]],
    defaults: Mapping[str, Any],
) -> None:
    """Take the volume points over a line from the first of two split lanes to the second.

    Both lanes have clips there, so ``line`` and ``heard`` say when each has the audio: the line
    itself before it changed lanes, and what every lane had besides it.
    """
    source, target = (project.volume_envelope_for(lane) for lane in lanes)
    curves = [_Line(envelope_points(env.points if env else [])) for env in (source, target)]

    def levels(curve: _Line, span: _Span) -> list[_Span]:
        return [(p.time, p.value) for p in curve.near(*span)]

    moved = [span for span in line if levels(curves[0], span) != levels(curves[1], span)]
    if not moved:
        return
    dragged = [(_Place(lanes[0], *span), _Place(lanes[1], *span)) for span in moved]
    still = [_Place(lane, *span) for lane, spans in heard.items() for span in spans]
    # A lane without a curve plays at its own level, and the line goes on doing so.
    flat = {} if curves[0].points else {lanes[0]: _Line([EnvPoint(SEAM_PREFIX, 0.0, 1.0)])}
    _drag_levels(project, dragged, still, defaults, flat)


def taken_from_both(
    lanes: tuple[str, str],
    rows: Mapping[str, SeamLevels],
    duration: float,
    played: Mapping[str, Sequence[_Span]],
) -> SeamLevels:
    """What a cut took from the volume curves of two split lanes, as one curve of the second.

    ``played`` says when each had the audio that the cut took. A lane without points plays at its
    own level. The caller knows the levels beside the cut.
    """
    source, target = lanes
    lines = {
        lane: _Line(
            [
                EnvPoint(SEAM_PREFIX, 0.0, row.first),
                *loosened(envelope_points(row.points)),
                EnvPoint(SEAM_PREFIX, duration, row.last),
            ]
            if (row := rows.get(lane)) is not None
            else [EnvPoint(SEAM_PREFIX, 0.0, 1.0)]
        )
        for lane in lanes
    }
    most = rows.get(source if played[source] and not played[target] else target)
    if played[source] and played[target]:
        still = [_Place(target, *span) for span in played[target]]
        dragged = [(_Place(source, *span), _Place(target, *span)) for span in played[source]]
        points = _dragged(
            target, lines[target].points, _blocks(dragged, still), _Lanes.of(still), lines
        )
        piece = slice_points(points, 0.0, duration)
        saved, ends = automation_points(settled(piece.points)), (piece.first, piece.last)
    else:
        saved, ends = (most.points, (most.first, most.last)) if most else ([], (1.0, 1.0))
    return SeamLevels(
        track_id=target, points=saved, first=ends[0], last=ends[1], level_out=1.0, level_in=1.0
    )


def _drag_levels(
    project: EpisodeProject,
    dragged: Sequence[tuple[_Place, _Place]],
    still: Sequence[_Place],
    defaults: Mapping[str, Any],
    flat: Mapping[str, _Line] = MappingProxyType({}),
) -> None:
    blocks, stays = _blocks(dragged, still), _Lanes.of(still)
    sources = {b.was.track_id for b in blocks}
    lines = {
        env.track_id: _Line(
            as_drawn(base_points(loosened(envelope_points(env.points))), SEAM_PREFIX)
        )
        for env in project.mix.automation_envelopes
        if env.parameter == "volume" and env.track_id in sources
    }
    lines |= flat
    lengths = fade_lengths(defaults["mix"])
    talk = cache(lambda: talk_in(project))

    def change(key: CurveKey, points: list[EnvPoint]) -> list[EnvPoint]:
        track_id = key.track_id
        if key.parameter != "volume":
            # What plays on another track keeps to the levels, and not to the rest of its curves.
            here = [b for b in blocks if b.was.track_id == track_id == b.now.track_id]
            return _dragged(track_id, points, here, stays, {})
        return _curve_after(
            project,
            track_id,
            points,
            lengths,
            talk,
            lambda line: _dragged(track_id, line, blocks, stays, lines),
        )

    targets = {b.now.track_id for b in blocks}
    bare = sorted(
        t for t in targets if (env := project.volume_envelope_for(t)) is None or not env.points
    )
    change_curves(project, sources | targets, change, lambda time: time)
    if new := [
        AutomationEnvelope(track_id=track_id, points=automation_points(points))
        for track_id in bare
        if 0
        < len(points := settled(_dragged(track_id, [], blocks, stays, lines)))
        <= ENVELOPE_POINTS_MAX
    ]:
        others = [
            env
            for env in project.mix.automation_envelopes
            if env.points or env.parameter != "volume" or env.track_id not in bare
        ]
        project.mix = project.mix.model_copy(update={"automation_envelopes": [*others, *new]})
