from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from podcast_mcp.util.contracts import load_contract


@lru_cache(maxsize=1)
def _cached_ffmpeg_policy() -> str:
    return json.dumps(load_contract("ffmpeg-build.json"))


def ffmpeg_policy() -> dict[str, Any]:
    return json.loads(_cached_ffmpeg_policy())
