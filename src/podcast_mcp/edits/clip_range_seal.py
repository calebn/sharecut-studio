"""What a selected range says about the clip fields a client does not send (#1449).

Studio sends the clips under a selection with the fields its rows show in the stored shape. The
rest reach it only as this seal, so a selection made before one of them changed is still refused.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from podcast_mcp.models import Clip

UNSENT_CLIP_FIELDS = ("timing", "auto_reduction", "bleed_restore", "segment_ref")


def _has_default_unsent_fields(clip: Clip) -> bool:
    return (
        clip.auto_reduction
        and clip.timing is None
        and clip.bleed_restore is None
        and clip.segment_ref is None
    )


def clip_range_seal(clip: Clip) -> str | None:
    """A hash of the fields of ``clip`` a client does not send; ``None`` when all are unset."""
    if _has_default_unsent_fields(clip):
        return None
    unsent: dict[str, Any] = {}
    if not clip.auto_reduction:
        unsent["auto_reduction"] = False
    for field, value in (
        ("timing", clip.timing),
        ("bleed_restore", clip.bleed_restore),
        ("segment_ref", clip.segment_ref),
    ):
        if value is not None:
            unsent[field] = value.model_dump(mode="json")
    return hashlib.sha256(json.dumps(unsent, sort_keys=True).encode()).hexdigest()[:16]


def studio_clip_fields(clip: Clip, micro_fade_ms: int) -> dict[str, Any]:
    """The row fields of ``clip`` that only Studio reads."""
    if _has_default_unsent_fields(clip):
        return {}
    out: dict[str, Any] = {}
    if clip.timing is not None:
        out["timing"] = clip.timing.row_payload(micro_fade_ms)
    seal = clip_range_seal(clip)
    if seal is not None:
        out["range_seal"] = seal
    return out
