"""Import a camera for each person of a recorder's folder, then line them up by sound (#6033).

Each camera is an undo step of its own, so one that can't be imported, or a cancel, leaves the
ones before it in the show.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from filelock import Timeout

from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.camera_sound_sync import sync_cameras_from_sound
from podcast_mcp.services.media.camera_sync import SyncEvidence, dialogue_track
from podcast_mcp.services.media.video_ingest import (
    VideoImportOptions,
    files_of,
    import_video_camera,
)
from podcast_mcp.util import process
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.progress import resolve_progress_task
from podcast_mcp.util.progress.task import raise_if_cancel_requested
from podcast_mcp.util.redact import mentions_host_path

log = logging.getLogger(__name__)

_CANCELLED = "Camera import cancelled"
#: What one person's camera can fail with, which is no reason to leave the others out.
_CAN_FAIL = (CodedError, RuntimeError, ValueError, OSError, process.SubprocessError)
#: By code, for errors whose own words are for whoever wrote the request.
_WORDS = {
    "insufficient_disk_space": "There isn't enough disk space.",
    "probe_failed": "Its file can't be read as video. It may be damaged or still copying.",
}


@dataclass(frozen=True)
class CameraToImport:
    """The files of one person's camera."""

    source_paths: tuple[Path, ...]
    label: str
    follows_track_id: str


@dataclass(frozen=True)
class RefusedCamera:
    label: str
    reason: str


@dataclass(frozen=True)
class CamerasImportResult:
    """What came of each person's camera, by name."""

    imported: tuple[str, ...]
    #: All their files are in the show already.
    present: tuple[str, ...]
    refused: tuple[RefusedCamera, ...]
    #: As in ``CameraSoundSyncResult``, for every camera of the show that needed a sync.
    synced: tuple[str, ...] = ()
    not_heard: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    #: The cameras are in, and lining them up broke off.
    sync_failed: bool = False

    def to_dict(self) -> Mapping[str, Any]:
        return {
            name: list(value) if isinstance(value, tuple) else value
            for name, value in asdict(self).items()
        }


def _in_show(project: EpisodeProject, paths: Sequence[Path]) -> bool:
    """Whether every one of the files is in a camera. Only some of them is refused."""
    held: dict[str, str] = {}
    for camera in project.timeline.cameras:
        held.update(files_of(project, camera))
    found = [(path, held.get(compute_quick_fp(path).digest)) for path in paths]
    if all(told is not None for _path, told in found):
        return True
    some = next(((path, told) for path, told in found if told is not None), None)
    if some is not None:
        raise CodedValueError(f"{some[0].name} {some[1]}", code="invalid_arguments")
    return False


def _reason(exc: Exception) -> str:
    """Why a camera stayed out, in words that never name a path or an id."""
    if isinstance(exc, Timeout):
        return "The project was busy. Try again."
    said = str(exc)
    if isinstance(exc, CodedError) and not mentions_host_path(said):
        return _WORDS.get(exc.code, said)
    return "Its files can't be read."


def _has_track(project: EpisodeProject, track_id: str) -> bool:
    try:
        dialogue_track(project, track_id)
    except CodedValueError:
        return False
    return True


def import_cameras(
    project_path: Path | str,
    *,
    cameras: Sequence[CameraToImport],
    storage_mode: str = "auto",
    lip_offset_ms: float = 0.0,
    options: VideoImportOptions | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> CamerasImportResult:
    """Import each of *cameras*, but none that is in the show already, and sync them by sound."""
    imported: list[str] = []
    present: list[str] = []
    refused: list[RefusedCamera] = []
    path = Path(project_path)
    ProjectWorkspace.open(path)  # a project that is gone fails the job, not each camera
    opts = options if options is not None else VideoImportOptions()
    evidence = SyncEvidence(lip_offset_ms=lip_offset_ms)
    with resolve_progress_task(
        "video_import", "Import cameras", total=100 * len(cameras) or None
    ) as task:
        for n, camera in enumerate(cameras):

            def on_progress(share: float, before: int = 100 * n) -> None:
                raise_if_cancel_requested(cancel_check, _CANCELLED)
                task.advance_to(before + round(100 * share))

            task.message(f"Importing {camera.label}, {n + 1} of {len(cameras)}")
            on_progress(0.0)
            try:
                ws = ProjectWorkspace.open(path)
                if not _has_track(ws.project, camera.follows_track_id):
                    refused.append(RefusedCamera(camera.label, "Its track isn't in the show."))
                elif _in_show(ws.project, camera.source_paths):
                    present.append(camera.label)
                else:
                    import_video_camera(
                        ws,
                        source_paths=camera.source_paths,
                        follows_track_id=camera.follows_track_id,
                        label=camera.label,
                        storage_mode=storage_mode,
                        options=replace(opts, sync_evidence=evidence, on_progress=on_progress),
                    )
                    imported.append(camera.label)
            except _CAN_FAIL as exc:
                log.warning("camera %d of a folder can't be imported", n + 1, exc_info=True)
                refused.append(RefusedCamera(camera.label, _reason(exc)))
        task.advance_to(100 * len(cameras))
    result = CamerasImportResult(tuple(imported), tuple(present), tuple(refused))
    if not imported and not present:
        return result
    try:
        heard = sync_cameras_from_sound(
            path, lip_offset_ms=lip_offset_ms, cancel_check=cancel_check
        )
    except _CAN_FAIL:
        log.warning("the imported cameras can't be lined up", exc_info=True)
        return replace(result, sync_failed=True)
    return replace(result, synced=heard.synced, not_heard=heard.not_heard, missing=heard.missing)
