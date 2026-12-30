"""Whose a volume point is: the user's, or one that the mix or ducking places anew on its next run.

A generated point's id holds a hash of its time, so an edit that moves points first calls
``loosened``, which marks the generated ones, and at the end ``settled``, which hashes them again.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from podcast_mcp.engines.ducking import (
    BASE_PREFIX,
    GENERATED_PREFIX,
    MIX_DUCK_BASE_PREFIX,
    MIX_DUCK_GENERATED_PREFIX,
    EnvPoint,
    lowered_id,
    parse_lowered,
)
from podcast_mcp.engines.envelope_fades import FADE_PREFIX, SLOTS
from podcast_mcp.engines.envelope_ids import (
    DIP_SEAM_PREFIX,
    FADE_SEAM_PREFIX,
    content_hash,
    id_settings,
    is_pristine,
)

_EPS = 1e-9
_MARK = "~"
_LOWERED = (BASE_PREFIX, MIX_DUCK_BASE_PREFIX)
_DIPS = (MIX_DUCK_GENERATED_PREFIX, GENERATED_PREFIX, DIP_SEAM_PREFIX)
_SILENT_ENDS = (f"{FADE_PREFIX}in0:", f"{FADE_PREFIX}out1:")
_FADES = (*(f"{FADE_PREFIX}{slot}:" for slot in SLOTS), FADE_SEAM_PREFIX)
_HASHED = (*_DIPS, *_FADES)
_LOOSE_DIPS = tuple(prefix + _MARK for prefix in _DIPS)
_LOOSE_FADES = tuple(prefix + _MARK for prefix in _FADES)
_LOOSE_RAMPS = tuple(f"{prefix}{_MARK}" for prefix in (*_SILENT_ENDS, FADE_SEAM_PREFIX))
LOOSE_FADE_SEAM = FADE_SEAM_PREFIX + _MARK
LOOSE_DIP_SEAM = DIP_SEAM_PREFIX + _MARK


def original_id(point_id: str) -> str:
    """The id without what a dip over the point added to it."""
    lowered = parse_lowered(point_id)
    return point_id if lowered is None else lowered[0]


def numbered(point_id: str, number: int) -> str:
    """Another id for a point like this one; a lowered point keeps the values its id holds."""
    if parse_lowered(point_id) is None:
        return f"{point_id}:{number}"
    own_id, original, written = point_id.rsplit(":", 2)
    return f"{own_id}:{number}:{original}:{written}"


def fresh_id(point_id: str, used: set[str]) -> str:
    new_id, number = point_id, 1
    while new_id in used:
        number += 1
        new_id = numbered(point_id, number)
    used.add(new_id)
    return new_id


def _loose_id(point_id: str, time: float, value: float) -> str:
    if point_id.startswith(_LOWERED):
        lowered = parse_lowered(point_id)
        if lowered is None or abs(value - lowered[2]) > _EPS:
            return point_id
        own_id, original, written = point_id.rsplit(":", 2)
        prefix = next(p for p in _LOWERED if point_id.startswith(p))
        own_id = _loose_id(own_id[len(prefix) :], time, lowered[1])
        return f"{prefix}{own_id}:{original}:{written}"
    prefix = next((p for p in _HASHED if point_id.startswith(p)), "")
    if not prefix or not is_pristine(prefix, point_id, time, value):
        return point_id
    return prefix + _MARK + point_id[len(prefix) :]


def _settled_id(point_id: str, time: float, value: float) -> str:
    if point_id.startswith(_LOWERED) and (lowered := parse_lowered(point_id)) is not None:
        own_id, original, written = point_id.rsplit(":", 2)
        prefix = next(p for p in _LOWERED if point_id.startswith(p))
        own_id = _settled_id(own_id[len(prefix) :], time, lowered[1])
        return f"{prefix}{own_id}:{original}:{written}"
    prefix = next((p for p in _HASHED if point_id.startswith(p + _MARK)), "")
    if not prefix:
        return point_id
    return ":".join([prefix + content_hash(time, value), *id_settings(prefix, point_id)])


def loosened(points: Iterable[EnvPoint]) -> list[EnvPoint]:
    return [EnvPoint(_loose_id(*p), p.time, p.value) for p in points]


def settled(points: Iterable[EnvPoint]) -> list[EnvPoint]:
    """The points with their ids hashed for where they are now, each id once.

    Two dips' points that meet hash to one id. The later one keeps it, as Restore names it.
    """
    used: set[str] = set()
    out = [
        EnvPoint(fresh_id(_settled_id(*p), used), p.time, p.value) for p in reversed(list(points))
    ]
    return out[::-1]


def timeless_id(point: EnvPoint) -> str:
    """An id that stays the same while cuts and mixes move a loose point or put a dip over it."""
    return original_id(_settled_id(point.id, 0.0, point.value))


def base_points(points: Iterable[EnvPoint]) -> list[EnvPoint]:
    """The loose curve as it is without dips: the user's own points and a mix's fades."""
    base: list[EnvPoint] = []
    for point in points:
        if point.id.startswith(_LOOSE_DIPS):
            continue
        if point.id.startswith(_LOWERED) and (lowered := parse_lowered(point.id)) is not None:
            own_id, original, written = lowered
            value = original if abs(point.value - written) <= _EPS else point.value
            point = EnvPoint(own_id, point.time, value)
        base.append(point)
    return base


def is_fade(point: EnvPoint) -> bool:
    return point.id.startswith(_LOOSE_FADES)


def without_ramps(points: Iterable[EnvPoint]) -> list[EnvPoint]:
    """The loose curve without the silent ends of a mix's fades."""
    return [p for p in points if not original_id(p.id).startswith(_LOOSE_RAMPS)]


def line_points(points: Iterable[EnvPoint]) -> list[EnvPoint]:
    """The user's line in a loose curve. The inner ends of a mix's fades lie on it."""
    return without_ramps(base_points(points))


def as_drawn(points: Iterable[EnvPoint], seam: str) -> list[EnvPoint]:
    """The loose curve without a mix's fades, which belong to the ends of a track.

    The inner ends of the fades hold the user's line, unless all that is left of it is full
    volume. Those stay, as points with ``seam`` in front of their id, which a mix leaves alone.
    """
    kept = [(p, original_id(p.id)) for p in points]
    kept = [(p, own_id) for p, own_id in kept if not own_id.startswith(_LOOSE_RAMPS)]
    if all(is_fade(p) and p.value == 1.0 for p in base_points(p for p, _ in kept)):
        return [p for p, own_id in kept if not own_id.startswith(_LOOSE_FADES)]
    return [
        p._replace(id=p.id.replace(own_id, f"{seam}{slot}", 1)) if (slot := _slot(own_id)) else p
        for p, own_id in kept
    ]


def _slot(own_id: str) -> str | None:
    return next((slot for slot in SLOTS if own_id.startswith(f"{FADE_PREFIX}{slot}:{_MARK}")), None)


def fade_slot(point: EnvPoint) -> str | None:
    """Which of a mix's four fade points a loose one is, None if it is something else."""
    return _slot(point.id)


def on_a_ramp(beside: Sequence[EnvPoint]) -> bool:
    """Whether a time between the points ``beside`` it lies on the way from or to silence."""
    return all(map(is_fade, beside)) and any(p.id.startswith(_LOOSE_RAMPS) for p in beside)


def on_a_fade(beside: Sequence[EnvPoint]) -> bool:
    """Whether only a fade sets the level between the points ``beside`` a time.

    The two inner ends of a mix's fades lie on the user's line, so between those it is the user's
    unless they are level.
    """
    level = len({p.value for p in beside}) <= 1
    return on_a_ramp(beside) or (level and all(map(is_fade, beside)))


def edge_of_ramp(edge: Sequence[EnvPoint]) -> bool:
    """Whether a slice was cut on the way from or to silence in a mix's fade.

    ``edge`` is its seam point there and the point next to that. Where both are level, the slice
    was cut between the fades, or the fade is silent all the way.
    """
    if not edge or not is_fade(edge[0]):
        return False
    level = is_fade(edge[-1]) and edge[-1].value == edge[0].value
    return not level or edge[0].value == 0


def lowered_seam(seam: EnvPoint, value: float, curve: Iterable[EnvPoint]) -> EnvPoint:
    """A seam point under a dip, which the next run puts back to where it was."""
    explicit = any(p.id.startswith((GENERATED_PREFIX, BASE_PREFIX)) for p in curve)
    prefix = BASE_PREFIX if explicit else MIX_DUCK_BASE_PREFIX
    return EnvPoint(lowered_id(seam.id, seam.value, value, prefix=prefix), seam.time, value)
