"""Content identity of the media a render reads, stable across a copy, a touch or a move."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.models import EpisodeProject, Track
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.tracks import recording_audio_path

WINDOW_BYTES = 1 << 20
_CACHE_LIMIT = 1024
_digests: dict[tuple[str, int, int], str] = {}


def _sampled_digest(path: Path, size: int) -> str:
    """SHA-256 over the size and three 1 MiB windows (start, middle, end), or all of a small file."""
    digest = hashlib.sha256(str(size).encode())
    with path.open("rb") as handle:
        if size <= 3 * WINDOW_BYTES:
            digest.update(handle.read())
        else:
            for offset in (0, (size - WINDOW_BYTES) // 2, size - WINDOW_BYTES):
                handle.seek(offset)
                digest.update(handle.read(WINDOW_BYTES))
    return digest.hexdigest()


def media_content_digest(path: Path) -> str:
    """Sampled content digest of ``path``, read again only when its path, size or mtime changes."""
    stamp = file_stamp(path)
    key = (str(path), stamp.size, stamp.mtime_ns)
    cached = _digests.get(key)
    if cached is None:
        cached = _sampled_digest(path, stamp.size)
        if len(_digests) >= _CACHE_LIMIT:
            _digests.clear()
        _digests[key] = cached
    return cached


def _workspace_relative(project: EpisodeProject, path: Path) -> str:
    try:
        return path.resolve().relative_to(project.workspace_path()).as_posix()
    except ValueError:
        return path.name


def stable_media_identity(
    project: EpisodeProject, path: Path, *, source_id: str | None = None
) -> dict[str, Any]:
    """Workspace-relative path, size and sampled digest of ``path``; no stamps or absolute path."""
    identity: dict[str, Any] = {"path": _workspace_relative(project, path), "source_id": source_id}
    try:
        identity.update(size=path.stat().st_size, digest=media_content_digest(path))
    except OSError:
        identity.update(size=None, digest=None)
    return identity


def stable_media_map(project: EpisodeProject, paths: Iterable[Path]) -> dict[str, Any]:
    """``stable_media_identity`` of each path, keyed by its workspace-relative path."""
    identities = (stable_media_identity(project, path) for path in paths)
    return {str(identity["path"]): identity for identity in identities}


def stable_gate_fill_payload(project: EpisodeProject, track: Track) -> dict[str, Any] | None:
    """The gate fill in force, identified by its settings and file content, not the media's mtime."""
    from podcast_mcp.engines.gate_fill import current_gate_fill_path

    path = current_gate_fill_path(project, track)
    if path is None or track.gate_fill is None:
        return None
    exclude = {"media_mtime_ns"}
    if track.gate_fill.audio_stream is None:
        exclude.add("audio_stream")
    return {
        "fill": track.gate_fill.model_dump(mode="json", exclude=exclude),
        "file": stable_media_identity(project, path),
    }


def stable_debleed_payload(project: EpisodeProject, track: Track) -> dict[str, Any]:
    """The de-bleed in force, identified by its inputs and file content, not file stamps."""
    from podcast_mcp.engines.debleed_pipeline import DEBLEED_ENGINE_REV, current_debleed_path

    path = current_debleed_path(project, track)
    if path is None or track.debleed is None:
        return {"active": False, "disabled": track.debleed_disabled}
    return {
        "active": True,
        "rev": DEBLEED_ENGINE_REV,
        "config_hash": track.debleed.config_hash,
        "source_sha256": track.debleed.source_sha256,
        "file": stable_media_identity(project, path),
    }


def restore_media_paths(
    project: EpisodeProject, track_id: str, *, defaults: EffectiveConfig
) -> list[Path]:
    """Every media file a bleed Restore render of ``track_id`` reads, sorted."""
    from podcast_mcp.engines.debleed_pipeline import current_debleed_path
    from podcast_mcp.engines.gate_fill import current_gate_fill_path

    _ = defaults
    paths = set()
    for clip in clips_for_track(project, track_id):
        paths.add(
            recording_audio_path(project, track_id, clip.source_id, from_project=True).resolve()
        )
        for region in clip.mute_regions:
            if region.fill is not None:
                paths.add(
                    recording_audio_path(
                        project, track_id, region.fill.source_id, from_project=True
                    ).resolve()
                )
    track = project.track_by_id(track_id)
    if track is not None:
        fill = current_gate_fill_path(project, track)
        if fill is not None:
            paths.add(fill.resolve())
        debleed = current_debleed_path(project, track)
        if debleed is not None:
            paths.add(debleed.resolve())
    return sorted(paths)
