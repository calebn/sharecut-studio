from __future__ import annotations

import os
from pathlib import Path

from podcast_mcp.util.batch_scope import scoped


def resolved_path(path: Path) -> Path:
    """Resolve *path*, reusing the result within an active ``batch_scope``."""
    return scoped(("resolve", str(path)), path.resolve)


def _stat(path: Path) -> os.stat_result:
    return scoped(("stat", str(path)), path.stat)


def same_recording(first: Path, second: Path) -> bool:
    if first == second:
        return True
    a = resolved_path(first)
    b = resolved_path(second)
    if a == b:
        return True
    try:
        first_stat = _stat(a)
        second_stat = _stat(b)
    except FileNotFoundError:
        return False
    if first_stat.st_ino == 0 or second_stat.st_ino == 0:
        raise ValueError("Distinct media paths have no usable physical file identity")
    return os.path.samestat(first_stat, second_stat)
