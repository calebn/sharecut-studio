from __future__ import annotations

import copy
from functools import lru_cache
from typing import Any

from podcast_mcp.util.contracts import load_contract


@lru_cache(maxsize=1)
def _cached_ffmpeg_policy() -> dict[str, Any]:
    return load_contract("ffmpeg-build.json")


def ffmpeg_policy() -> dict[str, Any]:
    return copy.deepcopy(_cached_ffmpeg_policy())
