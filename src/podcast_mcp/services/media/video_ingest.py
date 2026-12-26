"""Import, relink and sync a video camera on a project (VID-06).

Orchestration only: the codec policy, storage choice, identity and sync maths live in
``engines/video_*``. Every project edit is one ``ProjectWorkspace.mutate`` step, so an
import, a relink and a sync are each atomic and undoable. A camera that has no sync
evidence is saved as an honest ``unsynced`` row; confidence is never invented.

``VideoImportOptions.probe`` defaults to ``FFmpegEngine().probe_video_json``. The files are read,
copied or cloned before the project is held (``_camera_files``).
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from functools import partial
from itertools import chain, count
from pathlib import Path
from typing import Any, TypeVar

from podcast_mcp.edits.program_direct import redirect_after_media
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.media_names import claim_path, reserved_raw_paths
from podcast_mcp.engines.video_identity import (
    VIDEO_MEDIA_EXTENSIONS,
    QuickFingerprint,
    RelinkTarget,
    compute_quick_fp,
    is_video_media_path,
    relink_by_quick_fp,
    stream_sha256,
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
    plan_video_ingest_preflight,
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
)
from podcast_mcp.models.video import MediaKind, camera_name
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._camera_files import FileToRead, ReadyFile, ready_files
from podcast_mcp.services.media._video_file_check import is_another_file
from podcast_mcp.services.media.camera_sync import (
    SyncEvidence,
    by_file_clock,
    dialogue_track,
    lead_source,
    locate_camera_media,
    measure_sync,
    next_id,
    submit_camera_mutation,
    sync_row,
)
from podcast_mcp.services.media.video_proxies import VideoProxyService
from podcast_mcp.util.atomic_file import publish_completed_file, retry_windows_sharing
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import project_commit_lock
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
    #: Told the share of the files that was read, 0 to 1. What it raises ends the import.
    on_progress: Callable[[float], None] | None = None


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
    follows_track_id: str
    lead_source_id: str
    media: tuple[ImportedCameraMediaResult, ...]
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> Mapping[str, Any]:
        return {**asdict(self), "media": [m.to_dict() for m in self.media]}


@dataclass(frozen=True)
class RelinkVideoMediaResult:
    camera_id: str
    media_id: str
    source_id: str
    previous_path: str
    path: str
    verified_by: str

    def to_dict(self) -> Mapping[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class _Inspected:
    path: Path
    size_bytes: int
    meta: VideoProbeMetadata
    kind: MediaKind
    quick_fp: str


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


def _refuse(message: str, code: str = _INVALID) -> CodedValueError:
    return CodedValueError(message, code=code)


def _require_path_seq(raw: Sequence[Path], name: str) -> Sequence[Path]:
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


def _inspect(
    path: Path,
    kind: MediaKind,
    fingerprint: QuickFingerprint,
    probe: VideoProbeFn,
) -> _Inspected:
    meta = parse_video_probe_payload(probe(path))
    if meta.duration_sec is None:
        raise _refuse(f"{path.name} reports no duration; re-export it and import again.")
    return _Inspected(
        path=path,
        size_bytes=fingerprint.size_bytes,
        meta=meta,
        kind=kind,
        quick_fp=fingerprint.digest,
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


def preflight_input(path: Path, size_bytes: int, meta: VideoProbeMetadata) -> VideoPreflightInput:
    """What the planner needs to know about one probed file."""
    return VideoPreflightInput(
        path=path,
        size_bytes=size_bytes,
        duration_sec=meta.duration_sec,
        stream=stream_descriptor(path, meta),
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
) -> VideoIngestPreflight:
    plan = plan_video_ingest_preflight(
        [preflight_input(item.path, item.size_bytes, item.meta) for item in items],
        dest_dir,
        volume_probe=volume_probe,
        requested_mode=requested,
    )
    refused = next((row for row in plan.items if not row.accepted), None)
    if refused is not None:
        raise _refuse(refused.refusal_reason or "Unsupported video codec.", "unsupported_codec")
    if plan.has_sufficient_space is False:
        raise _refuse(plan.warnings[0], "insufficient_disk_space")
    return plan


def _chosen_mode(requested: StorageMode | None, row: VideoPreflightItem) -> StorageMode:
    mode = requested or row.storage_mode
    assert mode is not None
    return mode


def _already_held(project: EpisodeProject, item: _Inspected, mode: StorageMode) -> Path | None:
    """The file of the show with the bytes of *item*, so that no second copy is made of it."""
    if mode == "reference":
        return None
    raw = project.raw_dir()
    if item.path.is_relative_to(raw.resolve()):
        return item.path
    for path in sorted((raw / VIDEO_DIR).glob("*")):
        with contextlib.suppress(OSError):
            if (
                not path.is_symlink()
                and path.is_file()
                and path.stat().st_size == item.size_bytes
                and compute_quick_fp(path).digest == item.quick_fp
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
    project: EpisodeProject, plan: _Plan, camera: Camera, lead: SourceRecording, created: list[Path]
) -> list[ImportedCameraMediaResult]:
    taken = {s.id for s in project.sources}
    rows: list[ImportedCameraMediaResult] = []
    media_ids = {m.id for m in camera.media}
    begun = 0.0
    for item, ready, held in zip(plan.inspected, plan.ready, plan.held, strict=True):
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
        # A typed offset is that of the first chapter.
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


def _refuse_twice(held: Mapping[str, str], files: Iterable[tuple[Path, str]]) -> None:
    seen = dict(held)
    for path, digest in files:
        if digest in seen:
            raise _refuse(f"{path.name} {seen[digest]}")
        seen[digest] = f"is the same file as {path.name}."


def _apply_import(
    project: EpisodeProject, plan: _Plan, created: list[Path]
) -> ImportVideoCameraResult:
    track = dialogue_track(project, plan.follows_track_id)
    lead = lead_source(project, track, create=True)
    if plan.camera_id is not None:
        camera = known_camera(project, plan.camera_id)
        held = files_of(project, camera)
        # Its id goes to the next camera when it is removed, and a copy takes minutes.
        if camera.follows_track_id != plan.follows_track_id or (
            plan.had and held.keys().isdisjoint(plan.had)
        ):
            raise _refuse(f"{plan.label} was replaced while its files were read. Try again.")
        _refuse_twice(held, ((i.path, i.quick_fp) for i in plan.inspected))
    else:
        camera = Camera(
            id=next_id("cam", {c.id for c in project.timeline.cameras}),
            label=plan.label,
            follows_track_id=track.id,
        )
    rows = _add_media(project, plan, camera, lead, created)
    if plan.camera_id is None:
        project.timeline.cameras.append(camera)
    redirect_after_media(project, {row.media_id for row in rows})
    return ImportVideoCameraResult(camera.id, camera.label, track.id, lead.id, tuple(rows))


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


def import_video_camera(
    ws: ProjectWorkspace,
    *,
    source_paths: Sequence[Path],
    follows_track_id: str | None = None,
    camera_id: str | None = None,
    options: VideoImportOptions | None = None,
    label: str | None = None,
    storage_mode: str = "auto",
) -> ImportVideoCameraResult:
    """Add one camera to the project, or more files to the camera ``camera_id``.

    Every file is of that one camera: a recording that was stopped and started again, or the
    chapters a camera splits a long one into. Each gets a sync of its own. A new camera needs
    ``follows_track_id``; a known one keeps its track and label.
    ``storage_mode`` is ``auto`` (the engine picks per file), ``reference``, ``clone`` or
    ``copy``. Copies and clones land in ``raw/video/``. The whole import is one undoable
    step; a failure removes any file it materialized. Without sync evidence each file is
    saved ``unsynced`` (confidence 0).
    """
    requested = requested_storage_mode(storage_mode)
    if label is not None and (not isinstance(label, str) or not label.strip()):
        raise _refuse("label must be a non-empty string.")
    known = known_camera(ws.project, camera_id) if camera_id is not None else None
    if known is not None:
        if follows_track_id is not None or label is not None:
            raise _refuse("More files of a camera keep its track and label. Leave both out.")
        follows_track_id = known.follows_track_id
    if not isinstance(follows_track_id, str) or not follows_track_id.strip():
        raise _refuse("follows_track_id must be a non-empty string.")
    lead_source(ws.project, dialogue_track(ws.project, follows_track_id))
    paths = [checked_source_path(p) for p in _require_path_seq(source_paths, "source_paths")]
    if len(set(paths)) != len(paths):
        raise _refuse("Duplicate video source paths are not allowed.")
    opts = options if options is not None else VideoImportOptions()
    typed = opts.sync_evidence.manual_offset_sec if opts.sync_evidence is not None else None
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
    prints = {path: compute_quick_fp(path) for group in groups for path in group.files}
    # Before the files are read in full, which takes minutes for a large one.
    held = files_of(ws.project, known)
    _refuse_twice(held, ((p, row.digest) for p, row in prints.items()))
    probe_fn = opts.probe if opts.probe is not None else FFmpegEngine().probe_video_json
    inspected = tuple(
        _inspect(path, "chapter" if len(group.files) > 1 else "file", prints[path], probe_fn)
        for group in groups
        for path in group.files
    )
    dest_dir = ws.project.raw_dir() / VIDEO_DIR
    preflight = _preflight(inspected, dest_dir, opts.volume_probe, requested)
    name = known.label if known is not None else (label or inspected[0].path.stem).strip()
    files = "1 file" if len(inspected) == 1 else f"{len(inspected)} files"
    what = f"camera {name}" if known is None else f"{files} for camera {name}"
    whole = sum(item.size_bytes for item in inspected) or 1

    def on_bytes(read: int) -> None:
        if opts.on_progress is not None:
            opts.on_progress(min(1.0, read / whole))

    created: list[Path] = []
    modes = [_chosen_mode(requested, row) for row in preflight.items]
    already = [
        _already_held(ws.project, item, mode) for item, mode in zip(inspected, modes, strict=True)
    ]
    files_to_read = [
        FileToRead(item.path, mode, item.size_bytes)
        if held is None
        else FileToRead(held, "reference", item.size_bytes)
        for item, mode, held in zip(inspected, modes, already, strict=True)
    ]
    try:
        # The folder can't be moved or duplicated in the middle; edits go on.
        with (
            operation(project_ref(ws.project)),
            ready_files(files_to_read, dest_dir, on_bytes) as ready,
        ):
            plan = _Plan(
                inspected=inspected,
                ready=ready,
                held=already,
                follows_track_id=follows_track_id,
                label=name,
                camera_id=camera_id,
                had=held.keys(),
                evidence=opts.sync_evidence,
            )
            result = submit_camera_mutation(
                ws,
                f"import {what}",
                f"imported {what}",
                lambda project: _apply_import(project, plan, created),
                operation="import_video_camera",
            )
    except BaseException as exc:
        _remove_unsaved(ws, created)
        if failed := project_write_failed(exc, ws.path.parent):
            raise failed from exc
        raise
    return ImportVideoCameraResult(
        result.camera_id,
        result.label,
        result.follows_track_id,
        result.lead_source_id,
        result.media,
        preflight.warnings,
    )


def _search_roots(roots: Sequence[Path]) -> list[Path]:
    checked: list[Path] = []
    for raw in _require_path_seq(roots, "search_roots"):
        root = Path(raw).expanduser()
        if ".." in root.parts or root.is_symlink() or not root.is_dir():
            raise _refuse(
                f"ShareCut can't search {root.name or root}. Choose the folder itself, not a link "
                "to it, on a drive that is connected."
            )
        checked.append(root.resolve())
    if not checked:
        raise _refuse("Give at least one folder to search.")
    return checked


def relink_camera_media(
    ws: ProjectWorkspace, *, camera_id: str, media_id: str, search_roots: Sequence[Path]
) -> RelinkVideoMediaResult:
    """Point a camera file at the moved copy found under ``search_roots`` (undoable).

    A candidate must match the recorded size and quick fingerprint (and SHA-256 when one
    was recorded), be a regular file and not a symbolic link, and sit inside a search folder.
    """
    _, _, source = locate_camera_media(ws.project, camera_id, media_id)
    stored = source.storage
    if stored is None or stored.quick_fp is None or stored.size_bytes is None:
        raise _refuse(
            "ShareCut has no record of this file to know it again by. Remove it and import it again."
        )
    roots = _search_roots(search_roots)
    target = RelinkTarget(
        media_id=media_id,
        quick_fp=stored.quick_fp,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        original_name=Path(source.path).name,
    )
    (match,) = relink_by_quick_fp([target], roots)
    if match.status != "matched" or match.matched_path is None:
        raise _refuse(match.reason, f"relink_{match.status}")
    found = _verified_match(match.matched_path, roots, stored)
    previous = source.path
    replaced = _was_replaced(ws.path.parent / Path(previous).expanduser(), found, stored.quick_fp)

    def apply(project: EpisodeProject) -> str:
        _, _, current = locate_camera_media(project, camera_id, media_id)
        current.path = workspace_relpath(project, found)
        return current.path

    new_path = submit_camera_mutation(
        ws,
        f"relink {media_id}",
        f"relinked {media_id}",
        apply,
        operation="relink_camera_media",
    )
    if replaced:
        VideoProxyService(ws.path.parent).drop_previews(stored.quick_fp)
    return RelinkVideoMediaResult(
        camera_id, media_id, source.id, previous, new_path, match.verified_by
    )


def _was_replaced(previous: Path, found: Path, quick_fp: str) -> bool:
    """Whether a relink tells that previews may show another film, made before that was checked.

    That is when another file is where the camera's was, or the camera's own is back there. A
    file that only moved keeps its previews: they can take hours to make.
    """
    try:
        return previous.is_file() and (
            previous.samefile(found) or is_another_file(previous, quick_fp)
        )
    except OSError:
        return False


def _inside_without_symlinks(path: Path, roots: Sequence[Path]) -> Path | None:
    resolved = path.resolve()
    for root in roots:
        if not resolved.is_relative_to(root):
            continue
        cur = root
        for part in resolved.relative_to(root).parts:
            cur = cur / part
            if cur.is_symlink():
                break
        else:
            return resolved
    return None


def _verified_match(found: Path, roots: Sequence[Path], stored: MediaStorage) -> Path:
    if found.is_symlink() or not found.is_file() or not is_video_media_path(found):
        raise _refuse(
            "The matching file is not a regular video file or sits outside search folders."
        )
    resolved = _inside_without_symlinks(found, roots)
    if resolved is None:
        raise _refuse("The matching file is a link or sits outside the search folders.")
    fingerprint = compute_quick_fp(resolved)
    if fingerprint.digest != stored.quick_fp or fingerprint.size_bytes != stored.size_bytes:
        raise _refuse("The matching file changed while it was being checked.", "relink_missing")
    if stored.sha256 is not None and stream_sha256(resolved).sha256 != stored.sha256:
        raise _refuse("The matching file changed while it was being checked.", "relink_missing")
    return resolved
