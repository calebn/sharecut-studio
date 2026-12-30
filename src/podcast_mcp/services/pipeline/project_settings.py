from __future__ import annotations

import json
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig, load_defaults
from podcast_mcp.util.fingerprint import FileStamp, file_stamp

_FIELD = "room_tone_extract_bed"


def room_tone_switch(config: Mapping[str, Any]) -> bool:
    return bool((config.get("room_tone") or {}).get("extract_bed"))


def shipped_room_tone_switch() -> bool:
    return room_tone_switch(load_defaults())


@lru_cache(maxsize=64)
def _saved_at(path: str, stamp: FileStamp) -> bool | None:
    data = Path(path).read_bytes()
    if _FIELD.encode() not in data:
        return None
    meta = json.loads(data).get("meta")
    value = meta.get(_FIELD) if isinstance(meta, dict) else None
    return value if isinstance(value, bool) else None


def saved_room_tone_switch(project_path: Path | str) -> bool | None:
    path = Path(project_path).expanduser()
    try:
        return _saved_at(str(path), file_stamp(path))
    except (OSError, ValueError, AttributeError):
        return None


def with_saved_settings(project_path: Path | str, defaults: EffectiveConfig) -> EffectiveConfig:
    saved = saved_room_tone_switch(project_path)
    if saved is not None:
        defaults["room_tone"] = {**(defaults.get("room_tone") or {}), "extract_bed": saved}
    return defaults
