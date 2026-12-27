"""Import one camera, or one for each person of a recorder's folder, and line up by sound (#6033).

Each camera is an undo step of its own, so one that can't be imported, or a cancel, leaves the
ones before it in the show.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from filelock import Timeout

from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_ingest_plan import AUDIO_MEDIA_EXTENSIONS
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_import_plan import plan_camera_import
from podcast_mcp.services.media._video_ingest_folder import (
    VendorFolderDiscoveryResult,
    plan_vendor_video_folder,
)
from podcast_mcp.services.media.camera_sound_sync import (
    CameraSoundSyncResult,
    sync_cameras_from_sound,
)
from podcast_mcp.services.media.camera_sync import SyncEvidence, dialogue_track
from podcast_mcp.services.media.video_ingest import (
    ImportVideoCameraResult,
    VideoImportOptions,
    files_of,
    import_video_camera,
)
from podcast_mcp.util import process
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.progress import CancelledProgress, ProgressTask, resolve_progress_task
from podcast_mcp.util.progress.task import raise_if_cancel_requested
from podcast_mcp.util.redact import mentions_host_path

log = logging.getLogger(__name__)

_CANCELLED = "Camera import cancelled"
#: What one person's camera can fail with, which is no reason to leave the others out.
_CAN_FAIL = (CodedError, RuntimeError, ValueError, OSError, process.SubprocessError)
_NO_TRACK = "No track of the show has this name."
_MAYBE_SOMEONE_HERE = (
    "It may film someone who has an audio file here. To add a new person, import this file alone."
)
#: By code, for errors whose own words are for whoever wrote the request.
_WORDS = {
    "probe_failed": "Its file can't be read as video. It may be damaged or still copying.",
}


@dataclass(frozen=True)
class CameraToImport:
    """The files of one person's camera."""

    source_paths: tuple[Path, ...]
    label: str
    #: None makes a new person of the sound of the files.
    follows_track_id: str | None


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
    changed: tuple[str, ...] = ()
    #: The cameras are in, and lining them up broke off.
    sync_failed: bool = False
    #: Those of ``imported`` who came with a track of their own, made from the files' sound.
    new_people: tuple[str, ...] = ()

    def to_dict(self) -> Mapping[str, Any]:
        return {
            name: list(value) if isinstance(value, tuple) else value
            for name, value in asdict(self).items()
        }


@dataclass(frozen=True)
class CameraImportResult:
    """The camera that came in, and what its sound said; None with a typed offset."""

    camera: ImportVideoCameraResult
    sound: CameraSoundSyncResult | None
    #: The camera is in, and lining it up broke off, or a cancel came while it was listened to.
    sync_failed: bool = False
    sync_cancelled: bool = False

    def to_dict(self) -> Mapping[str, Any]:
        return {
            **self.camera.to_dict(),
            "sound": self.sound.to_dict() if self.sound is not None else None,
            "sync_failed": self.sync_failed,
            "sync_cancelled": self.sync_cancelled,
        }


def _on_progress(
    task: ProgressTask, cancel_check: Callable[[], bool] | None, before: int = 0, whose: str = ""
) -> Callable[[float, str], None]:
    """Shows how far one camera is, a hundred steps each, and stops it on a cancel.

    What changes with every step ends the line: a screen reader is told the rest of it, once.
    """

    def tell(share: float, text: str) -> None:
        raise_if_cancel_requested(cancel_check, _CANCELLED)
        task.advance_to(before + round(100 * share), message=f"{whose}{text}")

    return tell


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


def cameras_in_folder(
    ws: ProjectWorkspace, found: VendorFolderDiscoveryResult, *, new_people: bool = False
) -> tuple[tuple[CameraToImport, ...], tuple[RefusedCamera, ...]]:
    """A camera for each person of a scanned folder, and those whose track is not clear.

    With *new_people* someone without a track becomes a new person. In a folder with audio files
    nobody does: a video there is a second camera of someone more often than not, and a track of
    it would have everyone twice.
    """
    if found.truncated:  # half of someone's recording may be past the last file read
        raise CodedValueError(
            f"This folder holds more than {found.scanned_files} files. Take the folders inside it "
            "one at a time.",
            code="invalid_arguments",
        )
    cameras: list[CameraToImport] = []
    left: list[RefusedCamera] = []
    people = [person for person in found.people if person.video_paths]
    tracks = Counter(person.suggested_track_id for person in people)
    names = {(name or "").casefold() for t in ws.project.tracks for name in (t.label, t.speaker)}
    has_audio = any(person.audio_paths for person in found.people) or any(
        Path(path).suffix.lower() in AUDIO_MEDIA_EXTENSIONS for path in found.unmatched_paths
    )
    for person in people:
        track, label = person.suggested_track_id, person.speaker_label
        if track is None and person.audio_paths:
            why = f"Add {Path(person.audio_paths[0]).name} to the show first. It has their sound."
            left.append(RefusedCamera(label, why))
        elif track is None and (not new_people or label.casefold() in names):
            left.append(RefusedCamera(label, _NO_TRACK))
        elif track is None and has_audio:
            left.append(RefusedCamera(label, _MAYBE_SOMEONE_HERE))
        elif track is not None and tracks[track] > 1:
            left.append(RefusedCamera(label, "Its track fits someone else's files too."))
        elif len(person.chapter_groups) > 1:
            left.append(RefusedCamera(label, "Several recordings, maybe of several cameras."))
        else:
            paths = tuple(ws.path.parent / path for path in person.video_paths)
            cameras.append(CameraToImport(paths, label, track))
    return tuple(cameras), tuple(left)


def check_camera_paths(
    ws: ProjectWorkspace,
    paths: Sequence[Path],
    *,
    camera_id: str | None = None,
    storage_mode: str = "auto",
    new_person: bool = False,
) -> Mapping[str, Any]:
    """What an import would do with camera files, or with one folder. Changes nothing."""
    if len(paths) != 1 or not paths[0].is_dir():
        plan = plan_camera_import(
            ws,
            source_paths=paths,
            camera_id=camera_id,
            storage_mode=storage_mode,
            people_from=paths if new_person else (),
        )
        return plan.to_dict()
    if camera_id is not None:
        raise CodedValueError("A folder is not of one camera.", code="invalid_arguments")
    found = plan_vendor_video_folder(ws, paths[0], anywhere=True)
    cameras, left = cameras_in_folder(ws, found, new_people=new_person)
    files = [path for camera in cameras for path in camera.source_paths]
    new = [path for one in cameras if one.follows_track_id is None for path in one.source_paths]
    plan = plan_camera_import(ws, source_paths=files, storage_mode=storage_mode, people_from=new)
    refused = {Path(row.path): row.refusal for row in plan.files if row.refusal is not None}
    can_come = [
        camera for camera in cameras if not any(path in refused for path in camera.source_paths)
    ]
    return {
        **plan.to_dict(),
        "cameras": [
            {**asdict(row), "source_paths": [str(path) for path in row.source_paths]}
            for row in can_come
        ],
        "left_out": [
            *(asdict(row) for row in left),
            *(
                {
                    "label": camera.label,
                    "reason": next(refused[p] for p in camera.source_paths if p in refused),
                }
                for camera in cameras
                if camera not in can_come
            ),
        ],
        "ready": bool(can_come) and plan.enough_space is not False,
    }


def new_people_of(
    ws: ProjectWorkspace, paths: Sequence[Path], *, label: str | None = None
) -> tuple[tuple[CameraToImport, ...], tuple[RefusedCamera, ...]]:
    """Whom camera files make, one person for each name or all the one called *label*."""
    plan = plan_camera_import(ws, source_paths=paths, people_from=paths, label=label)
    people = tuple(
        CameraToImport(tuple(paths[at] for at in person.files), person.label, None)
        for person in plan.people
    )
    return people, tuple(
        RefusedCamera(Path(row.path).name, row.refusal) for row in plan.files if row.refusal
    )


def import_camera(
    project_path: Path | str,
    *,
    source_paths: Sequence[Path],
    follows_track_id: str | None = None,
    camera_id: str | None = None,
    label: str | None = None,
    storage_mode: str = "auto",
    offset_sec: float | None = None,
    lip_offset_ms: float = 0.0,
    options: VideoImportOptions | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> CameraImportResult:
    """``import_video_camera`` with a progress bar and a Cancel, then line it up by its sound.

    With *offset_sec* the file goes there instead. A cancel before the camera is in changes nothing. Lining it up can fail or be cancelled after that: the
    result says so.
    """
    opts = options if options is not None else VideoImportOptions()
    evidence = SyncEvidence(manual_offset_sec=offset_sec, lip_offset_ms=lip_offset_ms)
    with resolve_progress_task("video_import", "Import camera", total=100) as task:
        task.message("Checking the files")
        raise_if_cancel_requested(cancel_check, _CANCELLED)
        camera = import_video_camera(
            ProjectWorkspace.open(Path(project_path)),
            source_paths=source_paths,
            follows_track_id=follows_track_id,
            camera_id=camera_id,
            label=label,
            storage_mode=storage_mode,
            options=replace(
                opts, sync_evidence=evidence, on_progress=_on_progress(task, cancel_check)
            ),
        )
        task.advance_to(100)
    if offset_sec is not None:
        return CameraImportResult(camera, None)
    try:
        heard = sync_cameras_from_sound(
            project_path,
            camera_id=camera.camera_id,
            lip_offset_ms=lip_offset_ms,
            cancel_check=cancel_check,
        )
    except CancelledProgress:
        return CameraImportResult(camera, None, sync_cancelled=True)
    except _CAN_FAIL:
        log.warning("the imported camera can't be lined up", exc_info=True)
        return CameraImportResult(camera, None, sync_failed=True)
    return CameraImportResult(camera, heard)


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
    new_people: list[str] = []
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
            whose = f"{camera.label}, {n + 1} of {len(cameras)}: "
            on_progress = _on_progress(task, cancel_check, 100 * n, whose)
            task.message(f"Importing {camera.label}, {n + 1} of {len(cameras)}")
            raise_if_cancel_requested(cancel_check, _CANCELLED)
            try:
                ws = ProjectWorkspace.open(path)
                follows = camera.follows_track_id
                if follows is not None and not _has_track(ws.project, follows):
                    refused.append(RefusedCamera(camera.label, "Its track isn't in the show."))
                elif _in_show(ws.project, camera.source_paths):
                    present.append(camera.label)
                else:
                    import_video_camera(
                        ws,
                        source_paths=camera.source_paths,
                        follows_track_id=follows,
                        label=camera.label,
                        storage_mode=storage_mode,
                        new_person=follows is None,
                        options=replace(opts, sync_evidence=evidence, on_progress=on_progress),
                    )
                    imported.append(camera.label)
                    if follows is None:
                        new_people.append(camera.label)
            except _CAN_FAIL as exc:
                log.warning("camera %d of a folder can't be imported", n + 1, exc_info=True)
                refused.append(RefusedCamera(camera.label, _reason(exc)))
        task.advance_to(100 * len(cameras))
    result = CamerasImportResult(
        tuple(imported), tuple(present), tuple(refused), new_people=tuple(new_people)
    )
    if imported == new_people and not present:  # nobody's camera has to be lined up
        return result
    try:
        heard = sync_cameras_from_sound(
            path, lip_offset_ms=lip_offset_ms, cancel_check=cancel_check
        )
    except _CAN_FAIL:
        log.warning("the imported cameras can't be lined up", exc_info=True)
        return replace(result, sync_failed=True)
    return replace(
        result,
        synced=heard.synced,
        not_heard=heard.not_heard,
        missing=heard.missing,
        changed=heard.changed,
    )
