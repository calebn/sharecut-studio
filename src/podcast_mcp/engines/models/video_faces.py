"""The pinned YuNet face model that Auto-frame reads (#6037): its path, its check, its download.

Nothing downloads on import or during a run; ``bootstrap_yunet`` is the only network path
(``podcast bootstrap --component video-faces``). ``engines/video_face_yunet.py`` runs the model.
"""

from __future__ import annotations

from pathlib import Path

from podcast_mcp import settings
from podcast_mcp.config.defaults import models_dir
from podcast_mcp.engines.onnx_session import onnx_override_restriction
from podcast_mcp.util.asset_sources import (
    AssetSourceError,
    OnProgress,
    asset_entry,
    download_first_ok,
    ordered_http_urls,
)
from podcast_mcp.util.model_assets import verify_pinned_size
from podcast_mcp.util.model_manifest import manifest_mismatch

VIDEO_FACES_ASSET = "video-faces"
YUNET_ENV = "PODCAST_MCP_YUNET_MODEL"


def _pin() -> tuple[str, str]:
    meta = asset_entry(VIDEO_FACES_ASSET)
    return str(meta["filename"]), str(meta["sha256"]).lower()


def yunet_override() -> Path | None:
    """A user-supplied ONNX file (``PODCAST_MCP_YUNET_MODEL``); it is not pin-checked."""
    value = settings.raw(YUNET_ENV)
    return Path(value).expanduser() if value else None


def yunet_override_restriction() -> str | None:
    return onnx_override_restriction(YUNET_ENV) if yunet_override() is not None else None


def yunet_path() -> Path:
    override = yunet_override()
    return override if override is not None else models_dir() / _pin()[0]


def yunet_pin_mismatch(*, memoize: bool) -> str | None:
    """Why the downloaded file is not the pinned one, or None. An override is never checked."""
    if yunet_override() is not None:
        return None
    filename, sha = _pin()
    return manifest_mismatch(models_dir(), ((filename, sha),), memoize=memoize)


def bootstrap_yunet(*, force: bool = False, on_progress: OnProgress | None = None) -> Path:
    """Download and verify the pinned model; a present file that matches the pin is kept."""
    if yunet_override() is not None:
        raise AssetSourceError(f"{YUNET_ENV} is set; unset it to download the pinned model")
    filename, sha = _pin()
    path = models_dir() / filename
    if not force and path.is_file() and yunet_pin_mismatch(memoize=False) is None:
        return path
    urls = ordered_http_urls(VIDEO_FACES_ASSET, relative_path=filename)
    download_first_ok(urls, path, expected_sha256=sha, on_progress=on_progress)
    verify_pinned_size(path, asset_entry(VIDEO_FACES_ASSET).get("size_bytes"))
    return path
