"""Values read from a clipboard, checked before a paste changes anything."""

from __future__ import annotations

import math
from typing import Any

from podcast_mcp.models import CLIP_GAIN_MAX_DB, CLIP_GAIN_MIN_DB, FadeCurve
from podcast_mcp.util.coded_error import CodedError


class PasteRejectedError(CodedError, ValueError):
    """A clipboard the project cannot take; ``code`` names why (also the message prefix)."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}", code=code)


def paste_number(raw: dict[str, Any], key: str, index: int) -> float:
    try:
        value = float(raw[key])
    except (KeyError, TypeError, ValueError):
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
