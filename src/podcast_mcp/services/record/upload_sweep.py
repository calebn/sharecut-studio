import time
from pathlib import Path

RECORD_UPLOAD_TTL_SEC = 7 * 24 * 3600


def pending_record_upload_bytes(root: Path) -> int:
    if not root.is_dir():
        return 0
    total = 0
    for path in root.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def sweep_stale_record_uploads(root: Path, *, ttl_sec: int = RECORD_UPLOAD_TTL_SEC) -> int:
    if not root.is_dir():
        return 0
    now = time.time()
    removed = 0
    for part_file in root.rglob("*.part"):
        try:
            if now - part_file.stat().st_mtime > ttl_sec:
                part_file.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed
