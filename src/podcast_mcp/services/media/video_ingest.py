"""Import, relink and sync a video camera on a project (VID-06).

Orchestration only: the codec policy, storage choice, identity and sync maths live in
``engines/video_*``. Every project edit is one ``ProjectWorkspace.mutate`` step, so an
import, a relink and a sync are each atomic and undoable. A camera that has no sync
evidence is saved as an honest ``unsynced`` row; confidence is never invented.

``VideoImportOptions.probe`` defaults to ``FFmpegEngine().probe_video_json``, and
``clone`` storage attempts an atomic APFS copy-on-write clone on macOS before falling
back cleanly to ``copy_file_atomic``.
"""

from __future__ import annotations

import ctypes
import os
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal, TypeVar

from podcast_mcp.engines.camera_frame import PAD_SOURCE_PREFIXES
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_identity import (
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
from podcast_mcp.engines.video_probe_parser import VideoProbeMetadata, parse_video_probe_payload
from podcast_mcp.engines.video_sync import (
    AudioSyncEvidence,
    CameraSyncMeasurement,
    ClapFlashEvidence,
    LedgerAnchor,
    TimecodeInfo,
    measure_camera_sync,
)
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    EpisodeProject,
    MediaStorage,
    SourceRecording,
    Track,
    VideoStreamInfo,
)
from podcast_mcp.models.episode import TrackRole
from podcast_mcp.models.video import MAX_DRIFT_PPM, MAX_SYNC_STEPS, MediaKind, SyncStep
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_json import copy_file_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_paths import workspace_relpath

VIDEO_DIR = "video"
_INVALID = "invalid_arguments"
_T = TypeVar("_T")
_MODES: dict[str, StorageMode] = {"reference": "reference", "clone": "clone", "copy": "copy"}
_HDR_WIRE: dict[str, Literal["hlg", "pq", "dv"]] = {
    "hlg": "hlg",
    "hdr10_pq": "pq",
    "dolby_vision": "dv",
}

VideoProbeFn = Callable[[Path], Mapping[str, Any]]
MaterializeFn = Callable[[Path, Path], StorageMode]
VolumeProbeFn = Callable[[Path, Path], VolumeCapabilities]


@dataclass(frozen=True)
class SyncEvidence:
    """What the sync waterfall may use for one camera file against its lead recording."""

    ledger_anchors: Sequence[LedgerAnchor] | None = None
    audio: AudioSyncEvidence | None = None
    clap: ClapFlashEvidence | None = None
    timecode: TimecodeInfo | None = None
    manual_offset_sec: float | None = None
    lip_offset_ms: float = 0.0


SyncEvidenceLoader = Callable[
    [EpisodeProject, SourceRecording, SourceRecording], SyncEvidence | None
]
SyncEvidenceInput = SyncEvidence | SyncEvidenceLoader | None


@dataclass(frozen=True)
class VideoImportOptions:
    """Seams for ``import_video_camera``: optional ffprobe, sync, volume, and materializer overrides."""

    probe: VideoProbeFn | None = None
    sync_evidence: SyncEvidenceInput = None
    volume_probe: VolumeProbeFn | None = None
    materialize: MaterializeFn | None = None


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
class SyncCameraResult:
    camera_id: str
    media_id: str
    lead_source_id: str
    method: str
    confidence: float
    offset_sec: float
    synced: bool
    detail: str

    def to_dict(self) -> Mapping[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class _Inspected:
    path: Path
    size_bytes: int
    meta: VideoProbeMetadata
    quick_fp: str
    sha256: str


@dataclass(frozen=True)
class _Plan:
    inspected: tuple[_Inspected, ...]
    modes: tuple[StorageMode, ...]
    follows_track_id: str
    label: str
    materialize: MaterializeFn | None
    evidence: SyncEvidenceInput


def _refuse(message: str, code: str = _INVALID) -> CodedValueError:
    return CodedValueError(message, code=code)


def copy_into_project(source: Path, dest: Path) -> StorageMode:
    """Copy ``source`` to ``dest`` atomically, recording ``copy`` storage mode."""
    copy_file_atomic(source, dest)
    return "copy"


def _try_apfs_clone(source: Path, dest: Path) -> bool:
    if host_platform.current().kernel != "darwin":
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".clone-") as tmp_dir:
        staged = Path(tmp_dir) / dest.name
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            clonefile = libc.clonefile
            clonefile.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32)
            clonefile.restype = ctypes.c_int
            if clonefile(os.fsencode(source), os.fsencode(staged), 0) != 0:
                return False
            os.replace(staged, dest)
            return True
        except (OSError, AttributeError):
            return False


def clone_into_project(source: Path, dest: Path) -> StorageMode:
    """Clone ``source`` atomically via APFS copy-on-write, falling back to an atomic copy."""
    if _try_apfs_clone(source, dest):
        return "clone"
    copy_file_atomic(source, dest)
    return "copy"


def _next_id(prefix: str, taken: set[str]) -> str:
    index = 1
    while f"{prefix}{index}" in taken:
        index += 1
    return f"{prefix}{index}"


def _dialogue_track(project: EpisodeProject, track_id: str) -> Track:
    track = project.track_by_id(track_id)
    if track is None or track.role != TrackRole.DIALOGUE:
        raise _refuse(f"{track_id!r} is not a dialogue track of this project.")
    return track


def _find_lead_source(project: EpisodeProject, track: Track) -> SourceRecording | None:
    """Locate an existing audio recording that ``track`` plays against."""
    for clip in project.timeline.clips:
        if not clip.source_id or clip.track_id != track.id:
            continue
        if clip.source_id.startswith(PAD_SOURCE_PREFIXES):
            continue
        source = project.source_by_id(clip.source_id)
        if source is not None and source.video is None:
            return source
    media_path = track.media.path if track.media is not None else None
    if media_path:
        match = next((s for s in project.sources if s.video is None and s.path == media_path), None)
        if match is not None:
            return match
    if track.speaker is not None:
        return next(
            (s for s in project.sources if s.video is None and s.speaker == track.speaker), None
        )
    return None


def _lead_source(project: EpisodeProject, track: Track, *, create: bool = False) -> SourceRecording:
    """Return (or materialize from ``track.media``) the audio recording for ``track``."""
    if (existing := _find_lead_source(project, track)) is not None:
        return existing
    if (
        track.media is not None
        and track.media.path
        and not any(s.path == track.media.path for s in project.sources)
    ):
        source = SourceRecording(
            id=_next_id(f"{track.id}_src", {s.id for s in project.sources}),
            path=track.media.path,
            label=track.label or track.id,
            speaker=track.speaker,
            duration_sec=track.media.duration_sec,
            sample_rate=track.media.sample_rate,
            channels=track.media.channels,
        )
        if create:
            project.sources.append(source)
        return source
    raise _refuse(f"Track {track.id!r} has no audio recording to sync a camera against.")


def _require_path_seq(raw: Sequence[Path], name: str) -> Sequence[Path]:
    if isinstance(raw, (str, bytes, bytearray, memoryview, Path)) or not isinstance(raw, Sequence):
        raise _refuse(f"{name} must be a sequence of paths.")
    for item in raw:
        if not isinstance(item, (str, Path)) or not str(item).strip():
            raise _refuse(f"{name} entries must be non-empty file paths.")
    return raw


def _checked_source_path(raw: Path) -> Path:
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


def _inspect(path: Path, probe: VideoProbeFn) -> _Inspected:
    meta = parse_video_probe_payload(probe(path))
    if meta.duration_sec is None:
        raise _refuse(f"{path.name} reports no duration; re-export it and import again.")
    fingerprint = compute_quick_fp(path)
    return _Inspected(
        path=path,
        size_bytes=fingerprint.size_bytes,
        meta=meta,
        quick_fp=fingerprint.digest,
        sha256=stream_sha256(path).sha256,
    )


def _stream_info(meta: VideoProbeMetadata) -> VideoStreamInfo:
    fps = Fraction(meta.frame_rate.nominal_fps).limit_denominator(1001)
    if fps.numerator <= 0 or fps.denominator <= 0:
        raise _refuse(f"Video frame rate {meta.frame_rate.nominal_fps!r} is not supported.")
    color = {
        key: value
        for key, value in (
            ("transfer", meta.color.color_transfer),
            ("primaries", meta.color.color_primaries),
            ("space", meta.color.color_space),
        )
        if value
    }
    return VideoStreamInfo(
        codec=meta.codec_name,
        width=meta.coded_width,
        height=meta.coded_height,
        fps_num=fps.numerator,
        fps_den=fps.denominator,
        vfr=meta.frame_rate.is_vfr,
        rotation=meta.rotation_deg,
        duration_sec=meta.duration_sec or 0.0,
        start_pts_sec=meta.start_time_sec or 0.0,
        pix_fmt=meta.color.pix_fmt,
        hdr=_HDR_WIRE.get(meta.color.hdr_kind),
        color=color or None,
        timecode=meta.timecode.value if meta.timecode is not None else None,
    )


def _preflight(
    items: Sequence[_Inspected], dest_dir: Path, volume_probe: VolumeProbeFn | None
) -> VideoIngestPreflight:
    inputs = [
        VideoPreflightInput(
            path=item.path,
            size_bytes=item.size_bytes,
            duration_sec=item.meta.duration_sec,
            stream=VideoStreamDescriptor(
                codec_name=item.meta.codec_name,
                codec_tag=item.meta.codec_tag or "",
                pix_fmt=item.meta.color.pix_fmt or "",
                color_transfer=item.meta.color.color_transfer or "",
                color_primaries=item.meta.color.color_primaries or "",
                color_space=item.meta.color.color_space or "",
                container_ext=item.path.suffix.lower(),
            ),
        )
        for item in items
    ]
    plan = plan_video_ingest_preflight(inputs, dest_dir, volume_probe=volume_probe)
    refused = next((row for row in plan.items if not row.accepted), None)
    if refused is not None:
        raise _refuse(refused.refusal_reason or "Unsupported video codec.", "unsupported_codec")
    if plan.has_sufficient_space is False:
        raise _refuse(plan.warnings[0], "insufficient_disk_space")
    return plan


def _chosen_mode(requested: str, row: VideoPreflightItem) -> StorageMode:
    if requested == "auto":
        assert row.storage_mode is not None
        return row.storage_mode
    return _MODES[requested]


def _measure(
    project: EpisodeProject,
    evidence: SyncEvidenceInput,
    lead: SourceRecording,
    cam: SourceRecording,
    media_id: str,
) -> CameraSyncMeasurement:
    found = evidence(project, lead, cam) if callable(evidence) else evidence
    ev = found or SyncEvidence()
    return measure_camera_sync(
        media_id=media_id,
        lead_source_id=lead.id,
        ledger_anchors=ev.ledger_anchors,
        audio=ev.audio,
        clap_evidence=ev.clap,
        timecode=ev.timecode,
        manual_offset_sec=ev.manual_offset_sec,
        lip_offset_ms=ev.lip_offset_ms,
    )


def _sync_row(measurement: CameraSyncMeasurement, row_id: str) -> CameraSync:
    alpha = 1.0 + measurement.drift_ppm * 1e-6
    if alpha <= 0.0:
        raise _refuse("Sync clock drift must keep time moving forward.")
    drift_ppm = max(-MAX_DRIFT_PPM, min(MAX_DRIFT_PPM, (1.0 / alpha - 1.0) * 1e6))
    row_scale = 1.0 + drift_ppm * 1e-6
    offset_sec = -measurement.offset_sec * row_scale
    cum_delta = 0.0
    steps: list[SyncStep] = []
    for step in sorted(measurement.steps, key=lambda s: s.at_sec):
        cum_delta += step.delta_sec
        lead_at = step.at_sec * alpha + measurement.offset_sec + cum_delta
        if lead_at <= 0.0:
            offset_sec -= step.delta_sec * row_scale
        elif steps and lead_at <= steps[-1].at_sec:
            steps[-1] = SyncStep(
                at_sec=steps[-1].at_sec,
                delta_sec=steps[-1].delta_sec - step.delta_sec,
            )
        else:
            steps.append(SyncStep(at_sec=lead_at, delta_sec=-step.delta_sec))
    if len(steps) > MAX_SYNC_STEPS:
        raise _refuse(f"Sync requires {len(steps)} steps (limit is {MAX_SYNC_STEPS}).")
    return CameraSync(
        id=row_id,
        lead_source_id=measurement.lead_source_id,
        offset_sec=offset_sec,
        drift_ppm=drift_ppm,
        steps=steps,
        lip_offset_ms=measurement.lip_offset_ms,
        method=measurement.method,
        confidence=measurement.confidence,
        confirmed=measurement.confirmed,
    )


def _destination(project: EpisodeProject, name: str, source_id: str) -> Path:
    directory = project.raw_dir() / VIDEO_DIR
    return directory / (f"{source_id}_{name}" if (directory / name).exists() else name)


def _add_media(
    project: EpisodeProject, plan: _Plan, camera: Camera, lead: SourceRecording, created: list[Path]
) -> list[ImportedCameraMediaResult]:
    taken = {s.id for s in project.sources}
    rows: list[ImportedCameraMediaResult] = []
    kind: MediaKind = "chapter" if len(plan.inspected) > 1 else "file"
    for index, (item, mode) in enumerate(zip(plan.inspected, plan.modes, strict=True), start=1):
        source_id = _next_id(f"{camera.id}_src", taken)
        taken.add(source_id)
        if mode == "reference":
            stored_path = workspace_relpath(project, item.path)
        else:
            dest = _destination(project, item.path.name, source_id)
            if plan.materialize is not None:
                mode = plan.materialize(item.path, dest)
            elif mode == "clone":
                mode = clone_into_project(item.path, dest)
            else:
                mode = copy_into_project(item.path, dest)
            created.append(dest)
            stored_path = workspace_relpath(project, dest)
        audio = item.meta.audio_streams[0] if item.meta.audio_streams else None
        source = SourceRecording(
            id=source_id,
            path=stored_path,
            label=item.path.name,
            duration_sec=item.meta.duration_sec,
            sample_rate=audio.sample_rate if audio else None,
            channels=audio.channels if audio else None,
            video=_stream_info(item.meta),
            storage=MediaStorage(
                mode=mode, quick_fp=item.quick_fp, sha256=item.sha256, size_bytes=item.size_bytes
            ),
        )
        media_id = f"{camera.id}_m{index}"
        measured = _measure(project, plan.evidence, lead, source, media_id)
        project.sources.append(source)
        camera.media.append(
            CameraMedia(
                id=media_id,
                source_id=source_id,
                kind=kind,
                label=item.path.name,
                sync=[_sync_row(measured, f"{media_id}_sync")],
            )
        )
        rows.append(_imported_row(media_id, source, measured, item, kind))
    return rows


def _imported_row(
    media_id: str,
    source: SourceRecording,
    measured: CameraSyncMeasurement,
    item: _Inspected,
    kind: MediaKind,
) -> ImportedCameraMediaResult:
    assert source.storage is not None
    return ImportedCameraMediaResult(
        media_id=media_id,
        source_id=source.id,
        path=source.path,
        kind=kind,
        storage_mode=source.storage.mode,
        quick_fp=item.quick_fp,
        sha256=item.sha256,
        size_bytes=item.size_bytes,
        sync_method=measured.method,
        sync_confidence=measured.confidence,
        synced=measured.director_eligible,
    )


def _submit_mutation(
    ws: ProjectWorkspace,
    label_before: str,
    label_after: str,
    fn: Callable[[EpisodeProject], _T],
    *,
    operation: str,
) -> _T:
    from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

    return submit_system_mutation(
        ws,
        label_after,
        fn,
        mode="mutate",
        client_id="system:video_ingest",
        projection="full",
        history=SystemHistorySpec(before=label_before, after=label_after, operation=operation),
    )


def _apply_import(
    project: EpisodeProject, plan: _Plan, created: list[Path]
) -> ImportVideoCameraResult:
    track = _dialogue_track(project, plan.follows_track_id)
    lead = _lead_source(project, track, create=True)
    camera = Camera(
        id=_next_id("cam", {c.id for c in project.timeline.cameras}),
        label=plan.label,
        follows_track_id=track.id,
    )
    rows = _add_media(project, plan, camera, lead, created)
    project.timeline.cameras.append(camera)
    return ImportVideoCameraResult(camera.id, camera.label, track.id, lead.id, tuple(rows))


def import_video_camera(
    ws: ProjectWorkspace,
    *,
    source_paths: Sequence[Path],
    follows_track_id: str,
    options: VideoImportOptions | None = None,
    label: str | None = None,
    storage_mode: str = "auto",
) -> ImportVideoCameraResult:
    """Add one camera, made of one file or an ordered set of chapters, to the project.

    ``storage_mode`` is ``auto`` (the engine picks per file), ``reference``, ``clone`` or
    ``copy``. Copies and clones land in ``raw/video/``. The whole import is one undoable
    step; a failure removes any file it materialized. Without sync evidence each file is
    saved ``unsynced`` (confidence 0).
    """
    if not isinstance(storage_mode, str) or (storage_mode != "auto" and storage_mode not in _MODES):
        raise _refuse("storage_mode must be one of auto, reference, clone or copy.")
    if not isinstance(follows_track_id, str) or not follows_track_id.strip():
        raise _refuse("follows_track_id must be a non-empty string.")
    if label is not None and (not isinstance(label, str) or not label.strip()):
        raise _refuse("label must be a non-empty string.")
    _lead_source(ws.project, _dialogue_track(ws.project, follows_track_id))
    paths = [_checked_source_path(p) for p in _require_path_seq(source_paths, "source_paths")]
    if len(set(paths)) != len(paths):
        raise _refuse("Duplicate video source paths are not allowed.")
    groups = group_camera_chapters(paths)
    if len(groups) != 1:
        raise _refuse(f"Import one camera at a time; these files make {len(groups)} cameras.")
    opts = options if options is not None else VideoImportOptions()
    probe_fn = opts.probe if opts.probe is not None else FFmpegEngine().probe_video_json
    inspected = tuple(_inspect(p, probe_fn) for p in groups[0].files)
    dest_dir = ws.project.raw_dir() / VIDEO_DIR
    preflight = _preflight(inspected, dest_dir, opts.volume_probe)
    plan = _Plan(
        inspected=inspected,
        modes=tuple(_chosen_mode(storage_mode, row) for row in preflight.items),
        follows_track_id=follows_track_id,
        label=label.strip() if label is not None else inspected[0].path.stem,
        materialize=opts.materialize,
        evidence=opts.sync_evidence,
    )
    created: list[Path] = []
    try:
        result = _submit_mutation(
            ws,
            f"import camera {plan.label}",
            f"imported camera {plan.label}",
            lambda project: _apply_import(project, plan, created),
            operation="import_video_camera",
        )
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return ImportVideoCameraResult(
        result.camera_id,
        result.label,
        result.follows_track_id,
        result.lead_source_id,
        result.media,
        preflight.warnings,
    )


def _locate(
    project: EpisodeProject, camera_id: str, media_id: str
) -> tuple[Camera, CameraMedia, SourceRecording]:
    if not isinstance(camera_id, str) or not isinstance(media_id, str):
        raise _refuse("camera_id and media_id must be strings.")
    camera = next((c for c in project.timeline.cameras if c.id == camera_id), None)
    media = next((m for m in camera.media if m.id == media_id), None) if camera else None
    source = project.source_by_id(media.source_id) if media else None
    if camera is None or media is None or source is None:
        raise _refuse(f"Camera {camera_id!r} has no media {media_id!r} in this project.")
    return camera, media, source


def _search_roots(roots: Sequence[Path]) -> list[Path]:
    checked: list[Path] = []
    for raw in _require_path_seq(roots, "search_roots"):
        root = Path(raw).expanduser()
        if ".." in root.parts or root.is_symlink() or not root.is_dir():
            raise _refuse(f"{root.name or str(root)!r} is not a plain folder to search.")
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
    _, _, source = _locate(ws.project, camera_id, media_id)
    stored = source.storage
    if stored is None or stored.quick_fp is None or stored.size_bytes is None:
        raise _refuse("This file has no recorded fingerprint, so it cannot be relinked.")
    roots = _search_roots(search_roots)
    target = RelinkTarget(
        media_id=media_id,
        quick_fp=stored.quick_fp,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        original_name=Path(source.path).name,
    )
    (match,) = relink_by_quick_fp([target], roots, verify_unique_sha256=stored.sha256 is not None)
    if match.status != "matched" or match.matched_path is None:
        raise _refuse(match.reason, f"relink_{match.status}")
    found = _verified_match(match.matched_path, roots, stored)
    previous = source.path

    def apply(project: EpisodeProject) -> str:
        _, _, current = _locate(project, camera_id, media_id)
        current.path = workspace_relpath(project, found)
        return current.path

    new_path = _submit_mutation(
        ws,
        f"relink {media_id}",
        f"relinked {media_id}",
        apply,
        operation="relink_camera_media",
    )
    return RelinkVideoMediaResult(
        camera_id, media_id, source.id, previous, new_path, match.verified_by
    )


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


def sync_camera_to_track(
    ws: ProjectWorkspace, *, camera_id: str, media_id: str, evidence: SyncEvidenceInput = None
) -> SyncCameraResult:
    """Run the sync waterfall for one camera file against its followed track (undoable)."""
    camera, _, _ = _locate(ws.project, camera_id, media_id)
    _lead_source(ws.project, _dialogue_track(ws.project, camera.follows_track_id))

    def apply(project: EpisodeProject) -> tuple[CameraSync, str]:
        current, media, cam = _locate(project, camera_id, media_id)
        lead = _lead_source(
            project, _dialogue_track(project, current.follows_track_id), create=True
        )
        measured = _measure(project, evidence, lead, cam, media.id)
        row = _sync_row(measured, f"{media.id}_sync")
        slot = next((i for i, r in enumerate(media.sync) if r.lead_source_id == lead.id), None)
        if slot is None:
            media.sync.append(row)
        else:
            media.sync[slot] = row.model_copy(update={"id": media.sync[slot].id})
        return row, measured.detail

    row, detail = _submit_mutation(
        ws,
        f"sync {media_id}",
        f"synced {media_id}",
        apply,
        operation="sync_camera_to_track",
    )
    return SyncCameraResult(
        camera_id,
        media_id,
        row.lead_source_id,
        row.method,
        row.confidence,
        row.offset_sec,
        row.usable,
        detail,
    )
