"""A disk-usage probe with made-up sizes, in the shape of ``shutil.disk_usage``."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple


class DiskUsage(NamedTuple):
    total: int
    used: int
    free: int


def fake_disk_usage(total_bytes: int, free_bytes: int) -> Callable[[Path], DiskUsage]:
    def _probe(_path: Path) -> DiskUsage:
        return DiskUsage(total=total_bytes, used=max(0, total_bytes - free_bytes), free=free_bytes)

    return _probe
