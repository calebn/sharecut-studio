"""Whose a volume point is: the user's, or one that the mix or ducking places anew on its next run.

A generated point's id holds a hash of its time, so an edit that moves points first calls
``loosened``, which marks the generated ones, and at the end ``settled``, which hashes them again.
"""

from __future__ import annotations

from collections.abc import Iterable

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
    is_pristine,
)

_EPS = 1e-9
_MARK = "~"
_LOWERED = (BASE_PREFIX, MIX_DUCK_BASE_PREFIX)
_DIPS = (MIX_DUCK_GENERATED_PREFIX, GENERATED_PREFIX, DIP_SEAM_PREFIX)
_FADES = (*(f"{FADE_PREFIX}{slot}:" for slot in SLOTS), FADE_SEAM_PREFIX)
_HASHED = (*_DIPS, *_FADES)
_LOOSE_DIPS = tuple(prefix + _MARK for prefix in _DIPS)
_LOOSE_FADES = tuple(prefix + _MARK for prefix in _FADES)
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
    return prefix + content_hash(time, value) if prefix else point_id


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


def lowered_seam(seam: EnvPoint, value: float, curve: Iterable[EnvPoint]) -> EnvPoint:
    """A seam point under a dip, which the next run puts back to where it was."""
    explicit = any(p.id.startswith((GENERATED_PREFIX, BASE_PREFIX)) for p in curve)
    prefix = BASE_PREFIX if explicit else MIX_DUCK_BASE_PREFIX
    return EnvPoint(lowered_id(seam.id, seam.value, value, prefix=prefix), seam.time, value)
