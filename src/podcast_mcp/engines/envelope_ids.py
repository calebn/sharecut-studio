"""Ids of generated volume points: a hash of time and value, so a changed one is the user's."""

from __future__ import annotations

import hashlib

_HASH_CHARS = 12
# Points that an edit adds where two pieces of a curve meet (``edits/envelope_ripple.py``): the
# first holds the level of a mix's fade there, the second that of a dip.
FADE_SEAM_PREFIX = "seam:f:"
DIP_SEAM_PREFIX = "seam:g:"


def content_hash(time: float, value: float) -> str:
    digest = hashlib.sha1(f"{time:.6f}|{value:.6f}".encode(), usedforsecurity=False)
    return digest.hexdigest()[:_HASH_CHARS]


def is_pristine(prefix: str, point_id: str, time: float, value: float) -> bool:
    """Whether the id is the hash of the point, or one with a number that kept it unique."""
    if not point_id.startswith(prefix):
        return False
    whole = prefix + content_hash(time, value)
    if not point_id.startswith(whole):
        return False
    empty, *numbers = point_id[len(whole) :].split(":")
    return not empty and all(number.isdigit() for number in numbers)


def id_settings(prefix: str, point_id: str) -> tuple[str, ...]:
    """The settings of a ducking run that a generated point keeps after its hash, if it does.

    They are six whole numbers (``engines/duck_dips.py``), so the point still counts as pristine.
    """
    numbers = tuple(point_id[len(prefix) :].split(":")[1:7])
    whole = point_id.startswith(prefix) and len(numbers) == 6
    return numbers if whole and all(number.isdigit() for number in numbers) else ()
