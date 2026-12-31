"""Import and sync a video camera on a project (VID-06).

Orchestration only: the codec policy, storage choice, identity and sync maths live in
``engines/video_*``. Every project edit is one ``ProjectWorkspace.mutate`` step, so an
import and a sync are each atomic and undoable. A camera that has no sync
evidence is saved as an honest ``unsynced`` row; confidence is never invented.

``VideoImportOptions.probe`` defaults to ``FFmpegEngine().probe_video_json``. The files are read,
copied or cloned before the project is held (``_camera_files``).
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from functools import partial
from itertools import chain, count, zip_longest
from pathlib import Path
from typing import Any, TypeVar

from podcast_mcp.edits.program_direct import redirect_after_media
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.probe import ProbeInvalidData
from podcast_mcp.engines.media_names import claim_path, reserved_raw_paths
from podcast_mcp.engines.video_identity import (
    VIDEO_MEDIA_EXTENSIONS,
    QuickFingerprint,
    compute_quick_fp,
    is_video_media_path,
)
from podcast_mcp.engines.video_ingest_plan import (
    REFUSED_RAW_EXTENSIONS,
    StorageMode,
    VideoIngestPreflight,
    VideoPreflightInput,
    VideoPreflightItem,
    VideoStreamDescriptor,
    VolumeCapabilities,
    group_camera_chapters,
    person_of,
    plan_video_ingest_preflight,
    short_name,
)
from podcast_mcp.engines.video_probe_parser import (
    VideoProbeMetadata,
    parse_video_probe_payload,
    video_stream_info_from_probe,
)
from podcast_mcp.engines.video_sync import (
    CameraSyncMeasurement,
)
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    EpisodeProject,
    MediaStorage,
    SourceRecording,
    Track,
)
from podcast_mcp.models.video import MediaKind, camera_name
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._camera_files import (
    FileToRead,
    HowFar,
    ReadyFile,
    ready_files,
    refuse_changed,
)
from podcast_mcp.services.media._video_file_check import is_another_file
from podcast_mcp.services.media._video_new_person import (
    NAME_NEEDED,
    add_person,
    known_start,
    refuse_long_name,
    sound_of_person,
)
from podcast_mcp.services.media.camera_sync import (
    SyncEvidence,
    by_file_clock,
    dialogue_track,
    lead_source,
    measure_sync,
    next_id,
    submit_camera_mutation,
    sync_row,
)
from podcast_mcp.services.media.video_sound_file import (
    MadeSound,
    SoundToMake,
    made_sounds,
    prepare_new_track,
)
from podcast_mcp.util.atomic_file import publish_completed_file, retry_windows_sharing
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import FileRevision, file_revision, project_commit_lock
from podcast_mcp.util.text import plain_name, size_of_text, sizes_apart
from podcast_mcp.util.workspace_admission import operation, project_ref
from podcast_mcp.util.workspace_paths import workspace_relpath
from podcast_mcp.util.write_failure import project_write_failed

VIDEO_DIR = "video"
#: What a camera file can be called, each with its dot.
CAMERA_FILE_TYPES = VIDEO_MEDIA_EXTENSIONS
log = logging.getLogger(__name__)

_INVALID = "invalid_arguments"
_T = TypeVar("_T")
_MODES: dict[str, StorageMode] = {"reference": "reference", "clone": "clone", "copy": "copy"}

VideoProbeFn = Callable[[Path], Mapping[str, Any]]
VolumeProbeFn = Callable[[Path, Path], VolumeCapabilities]


@dataclass(frozen=True)
class VideoImportOptions:
    """Seams for ``import_video_camera``: optional ffprobe, sync and volume overrides, and progress."""

    probe: VideoProbeFn | None = None
    sync_evidence: SyncEvidence | None = None
    volume_probe: VolumeProbeFn | None = None
    #: Told the share of the files that was read, 0 to 1, and in words which file it is at, and once
    #: more before the show is changed. What it raises ends the import.
    on_progress: Callable[[float, str], None] | None = None


@dataclass(frozen=True)
class ImportedCameraMediaResult:
    media_id: str
    source_id: str
    path: str
    kind: str
    storage_mode: str
    quick_fp: str
    sha256: str
    size_bytes: int
    sync_method: str
    sync_confidence: float
    synced: bool

    def to_dict(self) -> Mapping[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ImportVideoCameraResult:
    camera_id: str
    label: str
    #: What messages call it: the label, with a number where that is not enough.
    name: str
    follows_track_id: str
    lead_source_id: str
    media: tuple[ImportedCameraMediaResult, ...]
    #: For a new person: which sound track of several was used, and what is missing of the sound.
    sound_notes: tuple[str, ...] = ()

    def to_dict(self) -> Mapping[str, Any]:
        return {**asdict(self), "media": [m.to_dict() for m in self.media]}


@dataclass(frozen=True)
class _Inspected:
    path: Path
    #: Of the file when it was looked at, so that another one in its place is noticed.
    revision: FileRevision
    size_bytes: int
    meta: VideoProbeMetadata
    kind: MediaKind
    quick_fp: str
    #: Where the project has a file with the same bytes, so that no second copy is made of it.
    in_project: Path | None


@dataclass(frozen=True)
class _Checked:
    """What an import can tell from headers and samples, before a file is read in full."""

    inspected: tuple[_Inspected, ...]
    modes: Sequence[StorageMode]
    #: Where the show has each file already, or None for one that is copied in or stays outside.
    held: Sequence[Path | None]
    follows_track_id: str
    label: str
    #: The fingerprints of what the camera that gets the files has.
    had: Collection[str]
    #: The sound of each file, for a new person.
    sounds: tuple[SoundToMake, ...] = ()


@dataclass(frozen=True)
class _Plan:
    inspected: tuple[_Inspected, ...]
    follows_track_id: str
    label: str
    #: The camera that gets the files, or None for a new one.
    camera_id: str | None
    #: The fingerprints of what that camera had when the files were checked.
    had: Collection[str]
    ready: Sequence[ReadyFile]
    #: Where the show has each file already, or None for one that is copied in or stays outside.
    held: Sequence[Path | None]
    evidence: SyncEvidence | None
    #: The sound of each file for a new person's track, or none for someone who has one.
    sounds: Sequence[MadeSound] = ()


def _refuse(message: str, code: str = _INVALID) -> CodedValueError:
    return CodedValueError(message, code=code)


def require_path_seq(raw: Sequence[Path], name: str) -> Sequence[Path]:
    if isinstance(raw, (str, bytes, bytearray, memoryview, Path)) or not isinstance(raw, Sequence):
        raise _refuse(f"{name} must be a sequence of paths.")
    for item in raw:
        if not isinstance(item, (str, Path)) or not str(item).strip():
            raise _refuse(f"{name} entries must be non-empty file paths.")
    return raw


def checked_source_path(raw: Path) -> Path:
    raw_path = Path(raw)
    if ".." in raw_path.parts or ".." in (path := raw_path.expanduser()).parts:
        raise _refuse(f"{raw_path.name or str(raw_path)} must not contain '..' segments.")
    if path.suffix.lower() in REFUSED_RAW_EXTENSIONS:
        raise _refuse(
            f"{path.name} is a camera-RAW file. Transcode it to ProRes, H.264 or HEVC first.",
            "unsupported_codec",
        )
    if path.is_symlink() or not path.is_file():
        raise _refuse(f"{path.name} is not a regular video file on this computer.")
    if not is_video_media_path(path):
        raise _refuse(f"{path.name} is not a supported video file type.")
    return path.resolve()


def looked_at(path: Path, probe: VideoProbeFn) -> VideoProbeMetadata:
    """What the header of *path* says. Without a length in it, the picture is read to its end.

    A browser leaves the length out, and so does a recorder that crashed.
    """
    meta = parse_video_probe_payload(probe(path))
    if meta.duration_sec is not None:
        return meta
    _start, end = FFmpegEngine().video_packet_extent(path)
    if end <= meta.container_start_sec:
        raise ProbeInvalidData("the picture has no length")
    return replace(meta, duration_sec=end - meta.container_start_sec)


def _inspect(
    project: EpisodeProject,
    path: Path,
    kind: MediaKind,
    fingerprint: QuickFingerprint,
    probe: VideoProbeFn,
    revision: FileRevision,
) -> _Inspected:
    return _Inspected(
        path=path,
        revision=revision,
        size_bytes=fingerprint.size_bytes,
        meta=looked_at(path, probe),
        kind=kind,
        quick_fp=fingerprint.digest,
        in_project=file_in_project(project, path, fingerprint),
    )


def stream_descriptor(path: Path, meta: VideoProbeMetadata) -> VideoStreamDescriptor:
    """What the codec policy needs to know about one probed file."""
    return VideoStreamDescriptor(
        codec_name=meta.codec_name,
        codec_tag=meta.codec_tag or "",
        pix_fmt=meta.color.pix_fmt or "",
        color_transfer=meta.color.color_transfer or "",
        color_primaries=meta.color.color_primaries or "",
        color_space=meta.color.color_space or "",
        container_ext=path.suffix.lower(),
    )


def preflight_input(
    path: Path, size_bytes: int, meta: VideoProbeMetadata, *, in_project: bool
) -> VideoPreflightInput:
    """What the planner needs to know about one probed file."""
    return VideoPreflightInput(
        path=path,
        size_bytes=size_bytes,
        duration_sec=meta.duration_sec,
        stream=stream_descriptor(path, meta),
        in_project=in_project,
    )


def requested_storage_mode(storage_mode: str) -> StorageMode | None:
    """The mode the caller asked for, or ``None`` to let the planner pick per file."""
    if not isinstance(storage_mode, str) or (storage_mode != "auto" and storage_mode not in _MODES):
        raise _refuse("storage_mode must be one of auto, reference, clone or copy.")
    return _MODES.get(storage_mode)


def _preflight(
    items: Sequence[_Inspected],
    dest_dir: Path,
    volume_probe: VolumeProbeFn | None,
    requested: StorageMode | None,
    sounds: Sequence[SoundToMake],
) -> VideoIngestPreflight:
    plan = plan_video_ingest_preflight(
        [
            replace(
                preflight_input(
                    item.path, item.size_bytes, item.meta, in_project=item.in_project is not None
                ),
                sound_bytes=sound.bytes if sound is not None else 0,
            )
            for item, sound in zip_longest(items, sounds)
        ],
        dest_dir,
        volume_probe=volume_probe,
        requested_mode=requested,
    )
    refused = next((row for row in plan.items if not row.accepted), None)
    if refused is not None:
        raise _refuse(refused.refusal_reason or "Unsupported video codec.", "unsupported_codec")
    if plan.has_sufficient_space is False:
        need, free = sizes_apart(plan.total_additional_bytes, plan.destination_free_bytes or 0)
        raise _refuse(
            f"There isn't enough disk space. It needs {need}, and {free} is free.",
            "insufficient_disk_space",
        )
    return plan


def _chosen_mode(requested: StorageMode | None, row: VideoPreflightItem) -> StorageMode:
    mode = requested or row.storage_mode
    assert mode is not None
    return mode


def file_in_project(
    project: EpisodeProject, wanted: Path, fingerprint: QuickFingerprint
) -> Path | None:
    """Where the project has a file with the bytes of *wanted*, if it does."""
    raw = project.raw_dir()
    if wanted.is_relative_to(raw.resolve()):
        return wanted
    for path in sorted((raw / VIDEO_DIR).glob("*")):
        with contextlib.suppress(OSError):
            if (
                not path.is_symlink()
                and path.is_file()
                and path.stat().st_size == fingerprint.size_bytes
                and compute_quick_fp(path).digest == fingerprint.digest
            ):
                return path
    return None


def _destination(project: EpisodeProject, name: str, source_id: str) -> Path:
    directory = project.raw_dir() / VIDEO_DIR
    clash = (f"{source_id}_{'' if n == 1 else f'{n}_'}{name}" for n in count(1))
    return claim_path(
        project.workspace_path(),
        (directory / each for each in chain([name], clash)),
        reserved_raw_paths(project),
    )


def _add_media(
    project: EpisodeProject,
    plan: _Plan,
    camera: Camera,
    leads: Sequence[SourceRecording],
    created: list[Path],
) -> list[ImportedCameraMediaResult]:
    taken = {s.id for s in project.sources}
    rows: list[ImportedCameraMediaResult] = []
    media_ids = {m.id for m in camera.media}
    begun = 0.0
    files = zip(plan.inspected, plan.ready, plan.held, leads, strict=True)
    for item, ready, held, lead in files:
        source_id = next_id(f"{camera.id}_src", taken)
        taken.add(source_id)
        if ready.staged is None:
            stored_path = workspace_relpath(project, held or item.path)
        else:
            dest = _destination(project, item.path.name, source_id)
            created.append(dest)
            publish_completed_file(ready.staged, dest)
            stored_path = workspace_relpath(project, dest)
        audio = item.meta.audio_streams[0] if item.meta.audio_streams else None
        video = video_stream_info_from_probe(item.meta)
        source = SourceRecording(
            id=source_id,
            path=stored_path,
            label=item.path.name,
            duration_sec=video.duration_sec,
            sample_rate=audio.sample_rate if audio else None,
            channels=audio.channels if audio else None,
            video=video,
            storage=MediaStorage(
                mode="copy" if held is not None else ready.mode,
                quick_fp=item.quick_fp,
                sha256=ready.sha256,
                size_bytes=item.size_bytes,
            ),
        )
        media_id = next_id(f"{camera.id}_m", media_ids)
        media_ids.add(media_id)
        if plan.sounds:
            evidence: SyncEvidence | None = known_start(video, plan.evidence)
        else:  # a typed offset is that of the first chapter
            evidence = by_file_clock(plan.evidence, video.start_pts_sec - begun)
        measured = measure_sync(evidence, lead, media_id)
        begun += video.duration_sec
        project.sources.append(source)
        camera.media.append(
            CameraMedia(
                id=media_id,
                source_id=source_id,
                kind=item.kind,
                label=item.path.name,
                sync=[sync_row(measured, f"{media_id}_sync")],
            )
        )
        rows.append(_imported_row(media_id, source, measured, item, ready.sha256))
    return rows


def _imported_row(
    media_id: str,
    source: SourceRecording,
    measured: CameraSyncMeasurement,
    item: _Inspected,
    sha256: str,
) -> ImportedCameraMediaResult:
    assert source.storage is not None
    return ImportedCameraMediaResult(
        media_id=media_id,
        source_id=source.id,
        path=source.path,
        kind=item.kind,
        storage_mode=source.storage.mode,
        quick_fp=item.quick_fp,
        sha256=sha256,
        size_bytes=item.size_bytes,
        sync_method=measured.method,
        sync_confidence=measured.confidence,
        synced=measured.director_eligible,
    )


def known_camera(project: EpisodeProject, camera_id: str) -> Camera:
    camera = next((c for c in project.timeline.cameras if c.id == camera_id), None)
    if camera is None:
        raise _refuse(f"Unknown camera {camera_id!r} in this project.")
    return camera


def files_of(project: EpisodeProject, camera: Camera | None) -> Mapping[str, str]:
    """What the camera holds, by quick fingerprint, each with the words for why it can't go in."""
    if camera is None:
        return {}
    sources = (project.source_by_id(media.source_id) for media in camera.media)
    storage = (source.storage for source in sources if source is not None)
    held = f"is already in {camera_name(camera, project.timeline.cameras)}."
    return {row.quick_fp: held for row in storage if row is not None and row.quick_fp}


def files_in_cameras(project: EpisodeProject) -> Mapping[str, str]:
    """``files_of`` for every camera of the show."""
    cameras = project.timeline.cameras
    return {fp: told for camera in cameras for fp, told in files_of(project, camera).items()}


def _refuse_twice(held: Mapping[str, str], files: Iterable[tuple[Path, str]]) -> None:
    seen = dict(held)
    for path, digest in files:
        if digest in seen:
            raise _refuse(f"{path.name} {seen[digest]}")
        seen[digest] = f"is the same file as {path.name}."


def _whom_it_films(
    project: EpisodeProject, plan: _Plan, created: list[Path]
) -> tuple[Track, Sequence[SourceRecording]]:
    """The track that the camera follows, and the recording of it that each file goes with."""
    if plan.sounds:
        # Another import can have brought the files in while these were read.
        _refuse_twice(files_in_cameras(project), ((i.path, i.quick_fp) for i in plan.inspected))
        ends = [item.meta.duration_sec or 0.0 for item in plan.inspected]
        person = add_person(project, plan.label, plan.sounds, ends, created)
        return person.track, person.leads
    try:
        track = dialogue_track(project, plan.follows_track_id)
    except CodedValueError as exc:
        raise _refuse(
            f"The track that {plan.label} follows was removed while its files were read."
        ) from exc
    return track, [lead_source(project, track, create=True)] * len(plan.inspected)


def _apply_import(
    project: EpisodeProject, plan: _Plan, created: list[Path]
) -> ImportVideoCameraResult:
    track, leads = _whom_it_films(project, plan, created)
    if plan.camera_id is not None:
        found = next((c for c in project.timeline.cameras if c.id == plan.camera_id), None)
        held = files_of(project, found)
        # Its id goes to the next camera when it is removed, and a copy takes minutes.
        if found is None or (plan.had and held.keys().isdisjoint(plan.had)):
            raise _refuse(
                f"{plan.label} was removed or replaced while its files were read. Try again."
            )
        if found.follows_track_id != track.id:
            raise _refuse(
                f"{plan.label} was set to follow another track while its files were read. Try again."
            )
        camera = found
        _refuse_twice(held, ((i.path, i.quick_fp) for i in plan.inspected))
    else:
        camera = Camera(
            id=next_id("cam", {c.id for c in project.timeline.cameras}),
            label=plan.label,
            follows_track_id=track.id,
        )
    rows = _add_media(project, plan, camera, leads, created)
    if plan.camera_id is None:
        project.timeline.cameras.append(camera)
    redirect_after_media(project, {row.media_id for row in rows})
    name = camera_name(camera, project.timeline.cameras)
    return ImportVideoCameraResult(
        camera.id,
        camera.label,
        name,
        track.id,
        leads[0].id,
        tuple(rows),
        tuple(note for sound in plan.sounds for note in sound.notes),
    )


def _remove_unsaved(ws: ProjectWorkspace, created: Sequence[Path]) -> None:
    """Remove the files of a failed import, except where the show was saved with them.

    A save can go through and the step after it fail. When the show can't be read, they stay.
    """
    if not created:
        return
    try:
        with project_commit_lock(ws.project):
            saved = ProjectWorkspace.open(ws.path, adopt=False).project
            kept = {source.path for source in saved.sources}
            for path in created:
                if workspace_relpath(ws.project, path) not in kept:
                    with contextlib.suppress(OSError):
                        retry_windows_sharing(partial(path.unlink, missing_ok=True))
    except Exception as exc:
        log.warning("the files of a failed import stay: %s", type(exc).__name__)


def check_camera_import(
    ws: ProjectWorkspace,
    *,
    source_paths: Sequence[Path],
    follows_track_id: str | None = None,
    camera_id: str | None = None,
    options: VideoImportOptions | None = None,
    label: str | None = None,
    storage_mode: str = "auto",
    new_person: bool = False,
) -> _Checked:
    """Refuse at once what ``import_video_camera`` can't import. Reads no file in full."""
    requested = requested_storage_mode(storage_mode)
    if label is not None and (not isinstance(label, str) or not plain_name(label)):
        raise _refuse(NAME_NEEDED)
    known = known_camera(ws.project, camera_id) if camera_id is not None else None
    if known is not None:
        if follows_track_id is not None or label is not None:
            raise _refuse("More files of a camera keep its track and label. Leave both out.")
        follows_track_id = known.follows_track_id
    opts = options if options is not None else VideoImportOptions()
    typed = opts.sync_evidence.manual_offset_sec if opts.sync_evidence is not None else None
    if new_person:
        if follows_track_id is not None or typed is not None:
            raise _refuse("A new person has no track yet, and their camera needs no offset.")
        follows_track_id = ""
    elif not isinstance(follows_track_id, str) or not follows_track_id.strip():
        raise _refuse("follows_track_id must be a non-empty string.")
    else:
        lead_source(ws.project, dialogue_track(ws.project, follows_track_id))
    paths = [checked_source_path(p) for p in require_path_seq(source_paths, "source_paths")]
    if len(set(paths)) != len(paths):
        raise _refuse("Duplicate video source paths are not allowed.")
    groups = group_camera_chapters(paths)
    if typed is not None and len(groups) > 1:
        raise _refuse(
            "An offset fits one recording. Leave it empty to find each file by its sound, or "
            "import the files one at a time."
        )
    if typed is not None and not groups[0].complete:
        raise _refuse(
            "A chapter between these files is missing, so an offset can't place the later ones. "
            "Leave it empty to find each file by its sound."
        )
    seen = {path: file_revision(path) for group in groups for path in group.files}
    prints = {path: compute_quick_fp(path) for path in seen}
    held = files_in_cameras(ws.project) if new_person else files_of(ws.project, known)
    _refuse_twice(held, ((p, row.digest) for p, row in prints.items()))
    probe_fn = opts.probe if opts.probe is not None else FFmpegEngine().probe_video_json
    inspected = tuple(
        _inspect(
            ws.project,
            path,
            "chapter" if len(group.files) > 1 else "file",
            prints[path],
            probe_fn,
            seen[path],
        )
        for group in groups
        for path in group.files
    )
    default = short_name(person_of(groups[0])) if new_person else inspected[0].path.stem
    name = plain_name(label or default)
    if new_person:
        refuse_long_name(name)
    dest_dir = ws.project.raw_dir() / VIDEO_DIR
    sounds = tuple(sound_of_person(i.path, i.meta) for i in inspected) if new_person else ()
    preflight = _preflight(inspected, dest_dir, opts.volume_probe, requested, sounds)
    modes = [_chosen_mode(requested, row) for row in preflight.items]
    return _Checked(
        inspected=inspected,
        modes=modes,
        held=[
            None if mode == "reference" else item.in_project
            for item, mode in zip(inspected, modes, strict=True)
        ],
        follows_track_id=follows_track_id,
        label=(camera_name(known, ws.project.timeline.cameras) if known is not None else name),
        had=held.keys(),
        sounds=sounds,
    )


def import_video_camera(
    ws: ProjectWorkspace,
    *,
    source_paths: Sequence[Path],
    follows_track_id: str | None = None,
    camera_id: str | None = None,
    options: VideoImportOptions | None = None,
    label: str | None = None,
    storage_mode: str = "auto",
    new_person: bool = False,
) -> ImportVideoCameraResult:
    """Add one camera to the project, or more files to the camera ``camera_id``.

    Every file is of that one camera: a recording that was stopped and started again, or the
    chapters a camera splits a long one into. Each gets a sync of its own. A new camera needs
    ``follows_track_id``; a known one keeps its track and label. With ``new_person`` the camera
    follows a track of its own, made from the sound of its files.
    ``storage_mode`` is ``auto`` (the engine picks per file), ``reference``, ``clone`` or
    ``copy``. Copies and clones land in ``raw/video/``. The whole import is one undoable
    step; a failure removes any file it materialized. Without sync evidence each file is
    saved ``unsynced`` (confidence 0).
    """
    opts = options if options is not None else VideoImportOptions()
    checked = check_camera_import(
        ws,
        source_paths=source_paths,
        follows_track_id=follows_track_id,
        camera_id=camera_id,
        options=opts,
        label=label,
        storage_mode=storage_mode,
        new_person=new_person,
    )
    inspected, name = checked.inspected, checked.label
    files = "1 file" if len(inspected) == 1 else f"{len(inspected)} files"
    what = f"camera {name}" if camera_id is None else f"{files} for camera {name}"
    if new_person:
        what = f"{name}, with sound and camera"
    whole = sum(item.size_bytes for item in inspected) or 1
    # Taking the sound out reads each file once more.
    rounds = 2 if checked.sounds else 1

    def on_bytes(now: HowFar) -> None:
        if opts.on_progress is not None:
            doing = "Copying" if now.copying else "Reading"
            far = size_of_text(now.done_bytes, now.size_bytes)
            share = min(1.0, now.done_of_all / whole) / rounds
            opts.on_progress(share, f"{doing} {now.name}, {far}")

    def on_sound(share: float, text: str) -> None:
        if opts.on_progress is not None:
            opts.on_progress((1.0 + share) / rounds, text)

    created: list[Path] = []

    def save(project: EpisodeProject, plan: _Plan) -> ImportVideoCameraResult:
        # Writing the copy out and waiting for the project can take a while, so a last look here.
        if opts.on_progress is not None:
            opts.on_progress(1.0, "Saving the show")
        return _apply_import(project, plan, created)

    files_to_read = [
        FileToRead(item.path, mode, item.size_bytes)
        if held is None
        else FileToRead(held, "reference", item.size_bytes)
        for item, mode, held in zip(inspected, checked.modes, checked.held, strict=True)
    ]
    try:
        # The folder can't be moved or duplicated in the middle; edits go on.
        with (
            operation(project_ref(ws.project)),
            ready_files(files_to_read, ws.project.raw_dir() / VIDEO_DIR, on_bytes) as ready,
            made_sounds(
                [
                    replace(sound, path=one.staged or file.path)
                    for sound, one, file in zip(checked.sounds, ready, files_to_read, strict=False)
                ],
                ws.project.raw_dir(),
                on_sound,
            ) as sounds,
        ):
            for item, one, held in zip(inspected, ready, checked.held, strict=True):
                if one.staged is None and held is None:
                    refuse_changed(item.path, item.revision)
            plan = _Plan(
                inspected=inspected,
                ready=ready,
                held=checked.held,
                follows_track_id=checked.follows_track_id,
                label=name,
                camera_id=camera_id,
                had=checked.had,
                evidence=opts.sync_evidence,
                sounds=sounds,
            )
            result = submit_camera_mutation(
                ws,
                f"import {what}",
                f"imported {what}",
                lambda project: save(project, plan),
                operation="import_video_camera",
            )
    except BaseException as exc:
        _remove_unsaved(ws, created)
        if failed := project_write_failed(exc, ws.path.parent):
            raise failed from exc
        raise
    for row in result.media:
        is_another_file(ws.path.parent / row.path, row.quick_fp, ws.path.parent)
    if checked.sounds:
        prepare_new_track(ws, result.follows_track_id)
    return result
