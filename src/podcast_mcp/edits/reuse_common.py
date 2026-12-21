"""Symlink-guarded path resolution and JSON-safe snapshots shared by the reuse sidecars."""

from __future__ import annotations

import math
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from podcast_mcp.engines.ungated_audio import ffmpeg_build_id
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.workspace_paths import resolve_under_workspace


def sidecar_parent_has_symlink(project: EpisodeProject, sidecar: Path) -> bool:
    ws_resolved = project.workspace_path().expanduser()
    try:
        rel = sidecar.parent.relative_to(ws_resolved)
    except ValueError:
        return True
    cur = ws_resolved
    for part in rel.parts:
        if part in ("", "."):
            continue
        cur = cur / part
        if cur.is_symlink():
            return True
    return False


def walk_has_symlink(ws_resolved: Path, parts: tuple[str, ...]) -> bool:
    cur = ws_resolved
    depth = 0
    for part in parts:
        if part in ("", "."):
            continue
        if part == "..":
            if depth == 0:
                return True
            cur = cur.parent
            depth -= 1
            continue
        cur = cur / part
        depth += 1
        if cur.is_symlink():
            return True
    return False


def has_workspace_symlink(project: EpisodeProject, raw_path: str | Path) -> bool:
    """True when *raw_path* traverses or ends at a symlink, or lies outside the workspace."""
    raw = Path(raw_path).expanduser()
    ws_raw = Path(project.workspace_dir).expanduser()
    ws_resolved = project.workspace_path().expanduser()

    if raw.is_absolute():
        if raw.is_symlink():
            return True
        rel: Path | None = None
        for base in (ws_raw, ws_resolved):
            try:
                rel = raw.relative_to(base)
                break
            except ValueError:
                continue
        if rel is None:
            return True
        return walk_has_symlink(ws_resolved, rel.parts)

    return walk_has_symlink(ws_resolved, raw.parts)


def resolve_regular_entry(
    project: EpisodeProject, raw_path: str | Path, *, want_dir: bool = False
) -> Path | None:
    raw_str = str(raw_path)
    if not raw_str:
        return None
    try:
        if has_workspace_symlink(project, raw_path):
            return None
        resolved = resolve_under_workspace(project, raw_str)
        if resolved.is_symlink():
            return None
        st = resolved.lstat()
        if want_dir:
            if not stat.S_ISDIR(st.st_mode):
                return None
        elif not stat.S_ISREG(st.st_mode):
            return None
        return resolved
    except (OSError, ValueError, RuntimeError):
        return None


def resolve_regular_file(project: EpisodeProject, raw_path: str | Path) -> Path | None:
    """Resolve *raw_path* under workspace; fail closed on symlinks, escapes, or non-regular files."""
    return resolve_regular_entry(project, raw_path, want_dir=False)


def resolve_regular_dir(project: EpisodeProject, raw_path: str | Path) -> Path | None:
    """Resolve *raw_path* under workspace; fail closed on symlinks, escapes, or non-directories."""
    return resolve_regular_entry(project, raw_path, want_dir=True)


class UnserializableConfigError(Exception):
    """Raised for config values that cannot be safely JSON-snapshotted."""


def json_safe_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, str, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise UnserializableConfigError("non-finite float in config snapshot")
        return value
    if isinstance(value, Mapping):
        return json_safe_mapping(value)
    if isinstance(value, (list, tuple)):
        return [json_safe_value(item) for item in value]
    raise UnserializableConfigError(f"unsupported config value type: {type(value).__name__}")


def json_safe_mapping(raw: Any) -> dict[str, Any]:
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise UnserializableConfigError(
            f"expected mapping for config snapshot, got {type(raw).__name__}"
        )
    out: dict[str, Any] = {}
    for key, val in raw.items():
        if not isinstance(key, str):
            raise UnserializableConfigError(
                f"expected string key in config snapshot, got {type(key).__name__}"
            )
        if key.startswith("_"):
            continue
        out[key] = json_safe_value(val)
    return out


def decoder_id() -> list[Any] | None:
    """The FFmpeg build used to decode audio, or None when unavailable (fail closed)."""
    try:
        build_id = ffmpeg_build_id()
    except (FFmpegPairResolutionError, OSError):
        return None
    try:
        return [json_safe_value(item) for item in build_id]
    except UnserializableConfigError:
        return None
