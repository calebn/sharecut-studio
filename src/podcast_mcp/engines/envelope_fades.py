"""The fade of a music, intro or outro track, from its first clip to its end, in its envelope.

``mix_with_music`` writes the fade as four points with content-addressed ids
(``mix:fade:<slot>:<hash of time and value>``) and keeps every other point: the user's own
points and the ducking points (``duck:g:``, ``duck:b:``, ``duck:u:``, ``mix:duck:g:``,
``mix:duck:b:``). A fade point whose id
still matches its time and value is the step's to re-place; one the user moved or retyped is
theirs and is left alone. Pure: no project, no ffmpeg.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from podcast_mcp.engines.ducking import (
    BASE_PREFIX,
    GENERATED_PREFIX,
    MIX_DUCK_BASE_PREFIX,
    MIX_DUCK_GENERATED_PREFIX,
    USER_PREFIX,
    EnvPoint,
    base_value,
    parse_lowered,
)
from podcast_mcp.engines.envelope_ids import (
    DIP_SEAM_PREFIX,
    FADE_SEAM_PREFIX,
    content_hash,
    is_pristine,
)

FADE_PREFIX = "mix:fade:"
SLOTS = ("in0", "in1", "out0", "out1")
_FLAT_EPS = 1e-9
_LINE_EPS = 1e-6
# A stem's length is a whole number of samples, so a point at the track's end may lie just before it.
_END_SLACK_S = 0.001
_DUCK_PREFIXES = (
    GENERATED_PREFIX,
    BASE_PREFIX,
    USER_PREFIX,
    MIX_DUCK_GENERATED_PREFIX,
    MIX_DUCK_BASE_PREFIX,
)
_GENERATED_PREFIXES = (GENERATED_PREFIX, MIX_DUCK_GENERATED_PREFIX)
_DIP_PREFIXES = (*_GENERATED_PREFIXES, DIP_SEAM_PREFIX, USER_PREFIX)
_LOWERED_PREFIXES = (BASE_PREFIX, MIX_DUCK_BASE_PREFIX)
_MANAGED_PREFIXES = (FADE_PREFIX, *_DUCK_PREFIXES)


class FadeMerge(NamedTuple):
    points: list[EnvPoint]
    replaced_under_duck: int
    replaced_legacy: int = 0


def fade_point_id(slot: str, time: float, value: float) -> str:
    return f"{FADE_PREFIX}{slot}:{content_hash(time, value)}"


def fade_lengths(mix_cfg: Mapping[str, Any]) -> tuple[float, float]:
    """How long the mix fades a music track in and out, from the ``mix`` settings."""
    return float(mix_cfg.get("fade_in_sec", 2.0)), float(mix_cfg.get("fade_out_sec", 3.0))


def fade_targets(
    dur: float, fade_in: float, fade_out: float, start: float = 0.0
) -> list[tuple[str, float, float]]:
    """The four fade vertices in slot order; none for a stem with no usable duration.

    The stem is silent up to ``start``, where its first clip begins.
    """
    length = dur - start
    if not math.isfinite(length + fade_in + fade_out) or length <= 0:
        return []
    fi = max(0.0, fade_in)
    fo = max(0.0, fade_out)
    total = fi + fo
    if total > length:
        scale = length / total
        fi = min(length, fi * scale)
        fo = min(length, fo * scale)
    return [
        ("in0", start, 0.0),
        ("in1", start + fi, 1.0),
        ("out0", max(start + fi, dur - fo), 1.0),
        ("out1", dur, 0.0),
    ]


def _fade_slot(point_id: str) -> str | None:
    if not point_id.startswith(FADE_PREFIX):
        return None
    slot = point_id[len(FADE_PREFIX) :].split(":", 1)[0]
    return slot if slot in SLOTS else None


def _holds_a_fade(point: EnvPoint) -> bool:
    """Whether an edit added the point at a join, lowered or not, just to keep a fade's level."""
    lowered = parse_lowered(point.id)
    if lowered is None:
        return is_pristine(FADE_SEAM_PREFIX, *point)
    return is_pristine(FADE_SEAM_PREFIX, lowered[0], point.time, lowered[1]) and not _retyped(point)


def _fade_view(point: EnvPoint) -> tuple[str, str, float] | None:
    """(slot, original id, original value) when the point is a fade point, lowered or not."""
    slot = _fade_slot(point.id)
    if slot is not None:
        return slot, point.id, point.value
    lowered = parse_lowered(point.id)
    if lowered is not None:
        slot = _fade_slot(lowered[0])
        if slot is not None:
            return slot, lowered[0], lowered[1]
    return None


def _is_uuid(text: str) -> bool:
    try:
        return str(uuid.UUID(text)) == text
    except ValueError:
        return False


def _legacy_fade_indices(points: list[EnvPoint], fade_in: float, fade_out: float) -> set[int]:
    """Indices of the four uuid points an earlier mix run wrote, or none.

    Looks only at the base points (a ``duck:b:`` or ``mix:duck:b:`` point counts as its
    original id and value, ``duck:g:`` and ``mix:duck:g:`` points are ignored). An older fade
    is adopted only when the base points are
    exactly four uuid points forming (0,0) (fade_in,1) (max(fade_in, end - fade_out),1)
    (end,0) for the settings in force now and some old stem length ``end``; ``end`` may lie
    before fade_in, as an old run wrote for a short stem. Any other base point, or any
    mismatch, adopts nothing, so no point of the user's is ever removed.
    """
    base: list[tuple[int, float, float]] = []
    for index, point in enumerate(points):
        if point.id.startswith(_GENERATED_PREFIXES):
            continue
        lowered = parse_lowered(point.id)
        if lowered is None:
            base.append((index, point.time, point.value))
            if not _is_uuid(point.id):
                return set()
        else:
            base.append((index, point.time, lowered[1]))
            if not _is_uuid(lowered[0]) or _retyped(point):
                return set()
    ends = [t for _, t, v in base if v == 0.0 and t > 0.0]
    if len(ends) != 1:
        return set()
    end = ends[0]
    expected = sorted([(0.0, 0.0), (fade_in, 1.0), (max(fade_in, end - fade_out), 1.0), (end, 0.0)])
    if fade_in < 0.0 or sorted((t, v) for _, t, v in base) != expected:
        return set()
    return {index for index, _, _ in base}


def _retyped(point: EnvPoint) -> bool:
    lowered = parse_lowered(point.id)
    return lowered is not None and abs(point.value - lowered[2]) > _FLAT_EPS


def _dip_gain_at(points: list[EnvPoint], time: float, *, dur: float | None = None) -> float:
    dips = sorted(
        (p for p in points if p.id.startswith(_DUCK_PREFIXES) and _fade_view(p) is None),
        key=lambda p: p.time,
    )
    before = [p for p in dips if p.time <= time]
    after = [p for p in dips if p.time > time]
    if not before:
        if len(after) >= 2 and (dur is None or after[0].time <= dur):
            return after[0].value
        return 1.0
    left = before[-1]
    if not after:
        return left.value
    right = after[0]
    return left.value + (right.value - left.value) * (time - left.time) / (right.time - left.time)


def _line_at(points: Iterable[EnvPoint], time: float) -> float:
    """The level the curve reaches at ``time`` without its dips and the silent ends of a fade."""
    line: list[EnvPoint] = []
    for point in points:
        view = _fade_view(point)
        if point.id.startswith(_DIP_PREFIXES) or (view and view[0] in ("in0", "out1")):
            continue
        lowered = parse_lowered(point.id)
        if lowered is not None and not _retyped(point):
            point = point._replace(value=lowered[1])
        line.append(point)
    line.sort(key=lambda p: p.time)
    return base_value([p.time for p in line], line, math.nextafter(time, -math.inf))


def _near_dip(
    points: list[EnvPoint], start: float, end: float, *, dur: float | None = None
) -> bool:
    """True when a dip point other than a fade point lies in [start, end] or encloses it."""
    return (
        any(
            p.id.startswith(_DUCK_PREFIXES)
            and _fade_view(p) is None
            and start <= p.time <= end
            and p.value < 1.0 - _FLAT_EPS
            for p in points
        )
        or _dip_gain_at(points, start, dur=dur) < 1.0 - _FLAT_EPS
        or _dip_gain_at(points, end, dur=dur) < 1.0 - _FLAT_EPS
    )


def _pristine(point: EnvPoint, view: tuple[str, str, float]) -> bool:
    return view[1] == fade_point_id(view[0], point.time, view[2]) and not _retyped(point)


def without_fades(points: Iterable[EnvPoint]) -> list[EnvPoint]:
    """*points* without the fade points that are the step's to place."""
    return [p for p in points if (view := _fade_view(p)) is None or not _pristine(p, view)]


def _on_the_line(
    current: list[EnvPoint], wanted: dict[str, tuple[float, float]], dur: float
) -> dict[str, tuple[float, float]]:
    """The fade points with their inner ends on the user's line instead of at full level."""
    inner = [
        (view[0], p.time, view[2])
        for p in current
        if (view := _fade_view(p)) and view[0] in ("in1", "out0") and _pristine(p, view)
    ]
    # Where they shaped the curve around the fades of an earlier mix, those are part of the
    # line, so the rest keeps the level it has.
    drawn = [p for p in current if _fade_view(p) is None]
    on_line = all(abs(value - _line_at(drawn, time)) <= _LINE_EPS for _, time, value in inner)
    placed = dict(wanted)
    for slot in ("in1", "out0"):
        time, _ = wanted[slot]
        here = [p.time for p in current if abs(p.time - time) < 1e-6]
        if any(abs(p.time - time) < 1e-6 for p in drawn):
            # At a point of theirs the fade ends on the line before it. An old fade point there
            # may hold the level after it.
            time, there = min(time, *here), []
        else:
            there = [v for name, old, v in inner if name == slot and old in here]
        placed[slot] = time, there[0] if there else _line_at(drawn if on_line else current, time)
    # At a point of the user's at the very end the fade goes first, or that point would end it.
    ends = [
        p.time
        for p in drawn
        if not p.id.startswith(_DIP_PREFIXES)
        and max(wanted["out0"][0], dur - _END_SLACK_S) < p.time < dur
    ]
    placed["out1"] = min(ends, default=dur), 0.0
    return placed


def merge_fades(
    points: Iterable[EnvPoint],
    dur: float,
    fade_in: float,
    fade_out: float,
    *,
    start: float = 0.0,
) -> FadeMerge:
    """The envelope with its fade placed for a stem of ``dur`` seconds that sounds from ``start``.

    Unchanged fade points keep their (possibly lowered) form, changed ones are replaced by
    nominal points, and every other point stays as it is. Running it again changes nothing.
    """
    current = [p for p in points if not _holds_a_fade(p)]
    targets = fade_targets(dur, fade_in, fade_out, start)
    if not targets:
        return FadeMerge(current, 0)
    wanted = {slot: (time, value) for slot, time, value in targets}
    ramp_in, ramp_out = wanted["in1"][0], wanted["out0"][0]

    def span(slot: str, old_time: float | None = None) -> tuple[float, float]:
        if slot.startswith("in"):
            if old_time is None:
                return start, ramp_in
            return min(old_time, start), max(old_time, ramp_in)
        return ramp_out if old_time is None else min(old_time, ramp_out), dur

    legacy: set[int] = set()
    removed_lowered = 0
    if not any(_fade_view(p) is not None for p in current):
        legacy = _legacy_fade_indices(current, fade_in, fade_out)
        removed_lowered = sum(1 for i in legacy if current[i].id.startswith(_LOWERED_PREFIXES))
        old_ones = [
            (lowered[1] if (lowered := parse_lowered(current[i].id)) else current[i].value, i)
            for i in legacy
        ]
        ramp_times = [current[i].time for v, i in old_ones if v == 1.0]
        current = [p for i, p in enumerate(current) if i not in legacy]
        if legacy and ramp_times and not removed_lowered:
            in_span = span("in1", min(ramp_times))
            out_span = span("out0", max(ramp_times))
            if _near_dip(current, *in_span, dur=dur) or _near_dip(current, *out_span, dur=dur):
                removed_lowered += 1

    wanted = _on_the_line(current, wanted, dur)
    owner: dict[str, int] = {}
    for index, point in enumerate(current):
        view = _fade_view(point)
        if view is None:
            continue
        slot = view[0]
        if slot not in owner:
            owner[slot] = index
        elif view[1] == fade_point_id(slot, *wanted[slot]) and not _retyped(point):
            first = _fade_view(current[owner[slot]])
            if first is not None and first[1] != view[1]:
                owner[slot] = index

    kept: list[EnvPoint] = []
    satisfied: set[str] = set()
    user_owned: set[str] = set()
    replaced_under_duck = removed_lowered
    for index, point in enumerate(current):
        view = _fade_view(point)
        if view is None:
            kept.append(point)
            continue
        slot, original_id, _ = view
        is_owner = owner[slot] == index
        if is_owner and not _pristine(point, view):
            user_owned.add(slot)
            kept.append(point)
        elif not is_owner and not _pristine(point, view):
            kept.append(point)
        elif is_owner and original_id == fade_point_id(slot, *wanted[slot]):
            satisfied.add(slot)
            kept.append(point)
        elif point.id.startswith(_LOWERED_PREFIXES) or _near_dip(
            current, *span(slot, point.time), dur=dur
        ):
            replaced_under_duck += 1

    if not legacy:
        for slot in wanted:
            if slot not in owner and _near_dip(current, *span(slot), dur=dur):
                replaced_under_duck += 1

    fresh = [
        EnvPoint(fade_point_id(slot, time, value), time, value)
        for slot, (time, value) in wanted.items()
        if slot not in satisfied and slot not in user_owned
    ]
    held = {p.id: (p.time, p.value) for p in kept}
    fresh = [p for p in fresh if held.get(p.id) != (p.time, p.value)]

    cut_start = any(p.id.startswith("seam:") and abs(p.time - start) <= _FLAT_EPS for p in kept)

    def order(point: EnvPoint) -> tuple[float, int, int]:
        view = _fade_view(point)
        if view is None:
            return point.time, 1, 0
        rank = 0
        if view[0] == "in0" and ramp_in > start:
            # A new fade in starts from silence, also where the user's line or a cut left a point
            # at the start. One that is there already keeps its place beside a point of theirs.
            rank = 1 if "in0" in satisfied and not cut_start else 2
        return point.time, rank, SLOTS.index(view[0]) if rank != 1 else 0

    return FadeMerge(sorted(kept + fresh, key=order), replaced_under_duck, len(legacy))
