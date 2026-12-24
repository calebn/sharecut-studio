"""Values read from a clipboard, checked before a paste changes anything."""

from __future__ import annotations

import math
from typing import Any

from pydantic import ValidationError

from podcast_mcp.models import CLIP_GAIN_MAX_DB, CLIP_GAIN_MIN_DB, ClipMuteRegion, FadeCurve
from podcast_mcp.util.coded_error import CodedError

# How far a copied clip may run over a recording's end or the copied time, for rounding.
PASTE_EDGE_TOLERANCE_SEC = 1e-3


class PasteRejectedError(CodedError, ValueError):
    """A clipboard the project cannot take; ``code`` names why (also the message prefix)."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}", code=code)


def paste_number(raw: dict[str, Any], key: str, index: int) -> float:
    try:
        value = float(raw[key])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise PasteRejectedError(
            "paste_bad_extract", f"extract {index} requires a numeric {key}"
        ) from None
    if not math.isfinite(value):
        raise PasteRejectedError("paste_bad_extract", f"extract {index} {key} must be finite")
    return value


def pasted_gain_db(raw: object) -> float:
    if isinstance(raw, bool) or not isinstance(raw, int | float) or not math.isfinite(raw):
        return 0.0
    return round(min(CLIP_GAIN_MAX_DB, max(CLIP_GAIN_MIN_DB, float(raw))), 2)


def pasted_fade_curve(raw: dict[str, Any], key: str, index: int) -> FadeCurve:
    value = raw.get(key, FadeCurve.LINEAR.value)
    try:
        return FadeCurve(value)
    except ValueError:
        raise PasteRejectedError(
            "paste_bad_extract", f"extract {index} has an unknown {key} {value!r}"
        ) from None


def pasted_mutes(raw: dict[str, Any]) -> list[ClipMuteRegion]:
    """The mute regions of an extract; an unreadable one is left out."""
    items = raw.get("mute_regions") or []
    regions: list[ClipMuteRegion] = []
    for item in items if isinstance(items, list) else []:
        try:
            regions.append(ClipMuteRegion.model_validate(item))
        except ValidationError:
            continue
    return regions
