"""What the speech model is given to hear, and what it says about it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from podcast_mcp.engines.mono_downmix import holds_microphones
from podcast_mcp.engines.ungated_audio import load_mono_full

_MODEL_RATE = 16_000


def asr_input(path: Path) -> str | np.ndarray:
    """The recording for the model's own reader, or its sound where that reader would lose some.

    It takes separate microphones for surround sound.
    """
    return load_mono_full(path, sample_rate=_MODEL_RATE) if holds_microphones(path) else str(path)


def info_duration(info: Any) -> float | None:
    raw = getattr(info, "duration", None)
    if isinstance(raw, (int, float)) and raw > 0:
        return float(raw)
    return None
