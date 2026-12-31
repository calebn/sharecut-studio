"""Document-plane episode track ingest handlers."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.engines.track_media import resolve_workspace_raw_audio
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EpisodeService
from podcast_mcp.services.document_sync.handlers.media_import import (
    commit_media_import_batch,
)
from podcast_mcp.services.media import compare_new_audio
from podcast_mcp.util.coded_error import CodedValueError


def _unique_track_id(ws: ProjectWorkspace, preferred: str) -> str:
    base = slug_track_id(preferred)
    existing = {t.id for t in ws.project.tracks}
    if base not in existing:
        return base
    i = 2
    while f"{base}_{i}" in existing:
        i += 1
    return f"{base}_{i}"


def add_track(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    if p.get("track_id") is not None:
        track_id = slug_track_id(str(p["track_id"]))
        if ws.project.track_by_id(track_id) is not None:
            raise CodedValueError(f"track already exists: {track_id}", code="track_already_exists")
    else:
        preferred = str(p["label"]) if p.get("label") is not None else "track"
        track_id = _unique_track_id(ws, preferred)
    role = str(p.get("role") or "dialogue")
    label = str(p["label"]) if p.get("label") is not None else None
    speaker = str(p["speaker"]) if p.get("speaker") is not None else None
    return (
        EpisodeService(ws)
        .add_empty_track(
            track_id,
            role=role,
            speaker=speaker,
            label=label,
        )
        .model_dump()
    )


def rename_project(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return EpisodeService(ws).rename_project(str(p["name"])).model_dump()


def set_record_session_name(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        EpisodeService(ws)
        .set_record_session_name(str(p["session_id"]), str(p["name"]))
        .model_dump()
    )


def compare_track_media(ws: ProjectWorkspace, payload: Mapping[str, Any]) -> None:
    """Compare the file of ``SetTrackMedia`` with the audio it replaces, for the cameras that
    follow it. What the edit refuses is refused there."""
    with suppress(ValueError, OSError):
        root = Path(ws.project.workspace_dir)
        new = resolve_workspace_raw_audio(root, str(payload["rel_path"]))
        compare_new_audio(ws.project, str(payload["track_id"]), new)


def set_track_media(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    track_id = str(p["track_id"])
    candidate = resolve_workspace_raw_audio(Path(ws.project.workspace_dir), str(p["rel_path"]))
    return EpisodeService(ws).set_track_media_dispatched(track_id, str(candidate)).model_dump()


def import_media_batch(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return commit_media_import_batch(
        ws,
        batch_id=str(p["batch_id"]),
        items=list(p["items"]),
    )


def set_track_meta(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        EpisodeService(ws)
        .set_track_meta(
            str(p["track_id"]),
            label=str(p["label"]) if p.get("label") is not None else None,
            role=str(p["role"]) if p.get("role") is not None else None,
            speaker=str(p["speaker"]) if p.get("speaker") is not None else None,
            expected=p.get("expected"),
        )
        .model_dump()
    )


def set_track_volume(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        EpisodeService(ws).set_track_volume(str(p["track_id"]), float(p["fader_db"])).model_dump()
    )


def set_track_mute(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    more = [str(track_id) for track_id in p.get("track_ids") or ()]
    out = EpisodeService(ws).set_track_mute(str(p["track_id"]), bool(p["muted"]), more)
    return out.model_dump()


def remove_track(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return EpisodeService(ws).remove_track(str(p["track_id"])).model_dump()


def reorder_track(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return EpisodeService(ws).reorder_track(str(p["track_id"]), int(p["index"])).model_dump()
