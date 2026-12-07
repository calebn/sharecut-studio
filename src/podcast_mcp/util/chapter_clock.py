from __future__ import annotations

import math

MAX_CHAPTER_SEC = 1e12


def chapter_second(at: float) -> int:
    seconds = float(at) if math.isfinite(at) else 0.0
    clamped = min(max(0.0, seconds), MAX_CHAPTER_SEC)
    return int(math.floor(clamped * 10 + 0.5) // 10)


def chapter_clock(at: float) -> str:
    hours, rest = divmod(chapter_second(at), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"
