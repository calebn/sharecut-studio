"""The cameras of a show as the Cameras tab, the command line and an assistant list them."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from podcast_mcp.engines.camera_frame import camera_syncs, file_start_sec
from podcast_mcp.models import Camera, CameraMedia, CameraSync, EpisodeProject, SourceRecording
from podcast_mcp.services.media._video_file_check import looks_changed
from podcast_mcp.services.media.camera_sync import (
    camera_file_name,
    followed_recording,
    proposed_sync,
)

#: "changed" is another file in the place of the imported one.
CameraFileState = Literal["present", "changed", "missing", "released"]

_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True)
class CameraFileRow:
    """One file of a camera. Its sync is the best one, which may not be good enough to use."""

    media_id: str
    name: str
    path: str
    state: CameraFileState
    duration_sec: float | None
    synced: bool
    sync_method: str | None
    #: The second at which the file starts in the recording *lead_source_id*, as a typed offset.
    starts_at_sec: float | None
    #: Only its timecode puts it there. The show doesn't use it before a person takes that place.
    proposed: bool
    lead_source_id: str | None
    confidence: float | None


@dataclass(frozen=True)
class CameraRow:
    camera_id: str
    label: str
    follows_track_id: str
    wide: bool
    files: tuple[CameraFileRow, ...]

    def to_dict(self) -> Mapping[str, Any]:
        return asdict(self)


def shown_media_path(raw: str, workspace: Path) -> str:
    """*raw* for people: inside the project from its folder, elsewhere only the file's name."""
    if not raw:
        return ""
    normalized = raw.replace("\\", "/")
    if normalized.startswith(("/", "~")) or _DRIVE_PREFIX_RE.match(normalized):
        if Path(raw).is_absolute():
            try:
                return Path(raw).resolve().relative_to(workspace.expanduser().resolve()).as_posix()
            except ValueError:
                pass
        return PurePosixPath(normalized).name
    posix = PurePosixPath(normalized)
    if ".." in posix.parts:
        return posix.name
    return posix.as_posix()


def camera_file_state(source: SourceRecording | None, workspace: Path) -> CameraFileState:
    """Whether a camera file is on this computer and still the imported one: Cameras says so.

    A file this computer cannot reach (no permission, a stale network mount) reads as
    missing; the check never fails the camera list.
    """
    if source is None:
        return "missing"
    remote = source.storage.remote if source.storage is not None else None
    try:
        path, storage = stored_media_path(source, workspace), source.storage
        if path.is_file():
            changed = storage and looks_changed(
                path, storage.quick_fp, storage.size_bytes, workspace
            )
            return "changed" if changed else "present"
    except (OSError, RuntimeError, ValueError):
        pass
    return "released" if remote is not None and remote.released else "missing"


def stored_media_path(source: SourceRecording, workspace: Path) -> Path:
    stored = Path(source.path).expanduser()
    return stored if stored.is_absolute() else workspace / stored


def list_cameras(project: EpisodeProject, workspace: Path) -> tuple[CameraRow, ...]:
    """Every camera of the show with its files: where each is, and whether it is in sync."""
    rows: list[CameraRow] = []
    for camera in project.timeline.cameras:
        usable = camera_syncs(project, camera)
        files = tuple(
            camera_file_row(project, camera, media, workspace, usable.get(media.id, ()))
            for media in camera.media
        )
        rows.append(CameraRow(camera.id, camera.label, camera.follows_track_id, camera.wide, files))
    return tuple(rows)


def camera_file_row(
    project: EpisodeProject,
    camera: Camera,
    media: CameraMedia,
    workspace: Path,
    usable: Sequence[CameraSync],
) -> CameraFileRow:
    """*usable* is what ``camera_syncs`` has for the file."""
    source = project.source_by_id(media.source_id)
    rows = usable or media.sync
    lead = followed_recording(project, camera, media)
    # The one that an offset is typed against, so the number shown can be typed as it is.
    typed = next((row for row in rows if lead and row.lead_source_id == lead.id), None)
    best = typed or max(rows, key=lambda row: row.confidence, default=None)
    video = source.video if source is not None else None
    return CameraFileRow(
        media_id=media.id,
        name=camera_file_name(camera, media),
        path=shown_media_path(source.path, workspace) if source is not None else "",
        state=camera_file_state(source, workspace),
        duration_sec=video.duration_sec if video is not None else None,
        synced=bool(usable),
        sync_method=best.method if best is not None else None,
        starts_at_sec=file_start_sec(typed, source) if typed is not None else None,
        proposed=proposed_sync(project, camera, media) is not None,
        lead_source_id=typed.lead_source_id if typed is not None else None,
        confidence=best.confidence if best is not None else None,
    )
