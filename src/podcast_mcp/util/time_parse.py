from __future__ import annotations

import re

_SECONDS = re.compile(r"-?[0-9]+(\.[0-9]+)?")
_CLOCK = re.compile(r"(?:([0-9]+):)?([0-9]+):([0-9]+(?:\.[0-9]+)?)")


def parse_time_sec(value: str) -> float:
    """Seconds from ``90``, ``1:30``, ``75:00`` or ``1:02:03.5``."""
    value = value.strip()
    if _SECONDS.fullmatch(value):
        return float(value)
    clock = _CLOCK.fullmatch(value)
    if clock is not None:
        hours, minutes, seconds = int(clock[1] or 0), int(clock[2]), float(clock[3])
        if seconds < 60 and (minutes < 60 or not clock[1]):
            return hours * 3600 + minutes * 60 + seconds
    raise ValueError(f"invalid time: {value!r}. Use 1:30 or 90.")
