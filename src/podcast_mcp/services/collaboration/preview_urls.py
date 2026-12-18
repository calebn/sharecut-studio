from __future__ import annotations

from pathlib import Path
from urllib.parse import urlencode


def audio_url(token: str, edit_id: str, mode: str, pad_sec: float) -> str:
    qs = urlencode({"edit_id": edit_id, "mode": mode, "pad_sec": str(pad_sec)})
    return f"/api/review/{token}/daw/pending-preview?{qs}"


def image_url(token: str, edit_id: str, mode: str, kind: str, pad_sec: float) -> str:
    qs = urlencode({"edit_id": edit_id, "mode": mode, "kind": kind, "pad_sec": str(pad_sec)})
    return f"/api/review/{token}/daw/pending-preview-image?{qs}"


def png_path(wav: Path, kind: str) -> Path:
    return wav.with_name(f"{wav.stem}_{kind}.png")
