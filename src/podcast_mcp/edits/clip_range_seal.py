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


def clip_range_seal(clip: Clip) -> str | None:
    """A hash of the fields of ``clip`` a client does not send; ``None`` when all are unset."""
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
    if not unsent:
        return None
    return hashlib.sha256(json.dumps(unsent, sort_keys=True).encode()).hexdigest()[:16]


def studio_clip_fields(clip: Clip, micro_fade_ms: int) -> dict[str, Any]:
    """The row fields of ``clip`` that only Studio reads."""
    seal = clip_range_seal(clip)
    return {
        **({"timing": clip.timing.row_payload(micro_fade_ms)} if clip.timing is not None else {}),
        **({"range_seal": seal} if seal is not None else {}),
    }
