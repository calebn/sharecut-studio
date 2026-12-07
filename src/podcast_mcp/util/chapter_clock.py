from __future__ import annotations

import math


def chapter_second(at: float) -> int:
    seconds = float(at) if math.isfinite(at) else 0.0
    return int(math.floor(max(0.0, seconds) * 10 + 0.5) // 10)


def chapter_clock(at: float) -> str:
    hours, rest = divmod(chapter_second(at), 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes}:{secs:02}"
