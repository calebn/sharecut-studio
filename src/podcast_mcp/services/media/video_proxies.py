"""Camera proxy, sprite-sheet, still and manifest service over the pure VID-07 engines (#6034).

Composes ``engines.video_cache`` (layout, cloud-sync redirect, LRU), ``engines.video_proxy_plan``
(queue, sprites, stills, manifests) and ``engines.ffmpeg.video_args`` (every argv) with
``engines.video_encoder_tier``. This module builds no ffmpeg argv: it picks a job, asks the engine
for its argv, renders to a ``part-*`` temp file beside the destination and publishes it atomically.
A segment over its tier's byte cap is deleted and reported ``segment_over_cap``: nothing over a
cap is ever listed. ``proxies/1080p`` is host-local and is never scanned for a share or bucket
manifest. ffmpeg and the encoder probe resolve lazily, so a fully cached rebuild, a manifest and
an eviction never spawn a process.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import stat
import threading
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import astuple, dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.video_args import build_full_res_still_args
from podcast_mcp.engines.video_cache import (
    CACHE_BUCKET_RELPATHS,
    CacheBucket,
    DiskUsageFn,
    VideoCacheLocation,
    evict_lru,
    inspect_cache_storage,
    limits_playback,
    resolve_cache_bucket_path,
    resolve_video_cache_location,
    touch_entry,
    validate_quick_fp,
)
from podcast_mcp.engines.video_cache import EvictionResult as CacheEvictionResult
from podcast_mcp.engines.video_cache_project import (
    clear_left_in_project,
    drop_everywhere,
    link_location,
    previews_left_in_project,
)
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe, probe_video_encoder_tier
from podcast_mcp.engines.video_proxy_plan import (
    PROXY_TIER_SPECS,
    FullResStillPlan,
    ManifestAudience,
    ManifestSegment,
    ManifestSpriteEntry,
    ManifestStillEntry,
    ProxyBuildJob,
    ProxyTier,
    ProxyTierSpec,
    SpriteGridPlan,
    VideoManifest,
    build_video_manifest,
    plan_full_res_still,
    plan_proxy_build_queue,
    plan_sprite_sheets,
    validate_relative_asset_key,
)
from podcast_mcp.engines.video_reframe import PixelCrop
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.services.media._video_file_check import require_file, require_same_file
from podcast_mcp.services.media._video_preview_room import (
    PreviewRoom,
    PreviewRoomKeeper,
    PreviewWish,
    previews_dropped,
)
from podcast_mcp.services.media._video_proxies_build import (
    MAX_PREVIEW_FPS,
    _default_runner,
    _invalid,
    _plain_path,
    _published_size,
    _published_stat,
    _run_and_publish,
    execute_proxy_build_queue,
    run_proxy_job,
    video_source,
)
from podcast_mcp.services.media._video_proxies_build import (
    MAX_SOURCE_DIMENSION as MAX_SOURCE_DIMENSION,
)
from podcast_mcp.services.media._video_proxies_build import (
    MAX_SOURCE_DURATION_SEC as MAX_SOURCE_DURATION_SEC,
)
from podcast_mcp.services.media._video_proxies_build import (
    MIN_SOURCE_FPS as MIN_SOURCE_FPS,
)
from podcast_mcp.services.media._video_proxies_build import (
    CameraVideoSource as CameraVideoSource,
)
from podcast_mcp.services.media._video_proxies_build import (
    JobStatus as JobStatus,
)
from podcast_mcp.services.media._video_proxies_build import (
    ProxyBuildResult as ProxyBuildResult,
)
from podcast_mcp.services.media._video_proxies_build import (
    ProxyJobOutcome as ProxyJobOutcome,
)
from podcast_mcp.services.media._video_proxies_build import (
    Runner as Runner,
)
from podcast_mcp.util import process
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.progress import ProgressReporter

if TYPE_CHECKING:
    from podcast_mcp.services.media.review_picture_plan import PicturePlan
    from podcast_mcp.services.media.video_caption_pictures import ProgramCaptionCue

_DEFAULT_TIERS: tuple[ProxyTier, ...] = ("proxy_540p", "proxy_360p")
_SEG_RE = re.compile(r"seg_(\d{5})\.mp4")
_SHEET_RE = re.compile(r"sheet_(\d{4})\.jpg")
_STILL_RE = re.compile(r"still_(\d{10})\.jpg")
_PAUSED_STILL = "paused"
_MAX_PAUSED_STILLS = 24
_BUCKET_BY_RELPATH: Mapping[tuple[str, ...], CacheBucket] = MappingProxyType(
    {rel: bucket for bucket, rel in CACHE_BUCKET_RELPATHS.items()}
)
_GUEST_REVIEW_PICTURE_BUCKETS: frozenset[CacheBucket] = frozenset(
    {"proxies_360p", "proxies_540p", "stills"}
)
_ASSET_MIME_TYPES: Mapping[str, str] = MappingProxyType(
    {
        ".mp4": "video/mp4",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }
)
_ENTRY_LOCKS: dict[tuple[str, str, str], threading.Lock] = {}
_ENTRY_LOCKS_GUARD = threading.Lock()


@dataclass(frozen=True, slots=True)
class StillExtractResult:
    quick_fp: str
    asset_key: str
    path: Path
    pts_ms: int
    byte_size: int
    cached: bool
    within_budget: bool


@dataclass(frozen=True, slots=True)
class CachedVideoAsset:
    path: Path
    media_type: str
    asset_key: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class VideoProxyStorageStatus:
    cache_root: Path
    redirected_for_cloud_sync: bool
    cloud_sync_provider: str | None
    budget_bytes: int
    volume_total_bytes: int
    volume_free_bytes: int
    total_used_bytes: int
    reclaimable_bytes: int
    pinned_bytes: int
    over_budget: bool
    entry_count: int
    proxies_540p_bytes: int
    proxies_360p_bytes: int
    proxies_1080p_bytes: int
    sprites_bytes: int
    stills_bytes: int
    other_bytes: int


@dataclass(frozen=True, slots=True)
class _Published:
    index: int
    name: str
    size: int
    mtime_ns: int

    @property
    def revision(self) -> str:
        """Another one once the file is made again; nothing has to read the file for it."""
        return short_digest(f"{self.size}:{self.mtime_ns}")


def _entry_lock(
    cache_root: Path, quick_fp: str, what: Literal["entry", "previews", "stills"]
) -> threading.Lock:
    """One build at a time of *what*: a paused monitor need not wait for a preview file."""
    with _ENTRY_LOCKS_GUARD:
        return _ENTRY_LOCKS.setdefault((str(cache_root), quick_fp, what), threading.Lock())


def _open_entry(loc: VideoCacheLocation, quick_fp: str) -> None:
    """Make the entry's folders and note its use; previews and stills share its manifest file."""
    with _entry_lock(loc.cache_root, quick_fp, "entry"):
        touch_entry(loc.cache_root, quick_fp, workspace_root=loc.workspace_root)


def _limits_playback(loc: VideoCacheLocation, quick_fp: str) -> bool:
    with _entry_lock(loc.cache_root, quick_fp, "entry"):
        return limits_playback(loc.cache_root, quick_fp, workspace_root=loc.workspace_root)


def _scan_bucket(
    directory: Path, pattern: re.Pattern[str], max_bytes: int | None = None
) -> list[_Published]:
    """List published files matching *pattern*; skip temp, symlink, empty and over-cap files."""
    try:
        with os.scandir(directory) as entries:
            names = sorted(entry.name for entry in entries)
    except OSError:
        return []
    found: list[_Published] = []
    for name in names:
        match = pattern.fullmatch(name)
        info = _published_stat(directory / name) if match else None
        if match is None or info is None or (max_bytes is not None and info.size > max_bytes):
            continue
        found.append(_Published(int(match.group(1)), name, info.size, info.mtime_ns))
    return found


def _asset_key(bucket: CacheBucket, name: str) -> str:
    return validate_relative_asset_key("/".join((*CACHE_BUCKET_RELPATHS[bucket], name)))


def _bucket_dir(loc: VideoCacheLocation, quick_fp: str, bucket: CacheBucket) -> Path:
    return resolve_cache_bucket_path(
        loc.cache_root, quick_fp, bucket, workspace_root=loc.workspace_root
    )


def _tier_published(
    loc: VideoCacheLocation, quick_fp: str, spec: ProxyTierSpec
) -> list[_Published]:
    directory = _bucket_dir(loc, quick_fp, spec.cache_bucket)
    return _scan_bucket(directory, _SEG_RE, spec.max_segment_bytes)


def _cached_assets(loc: VideoCacheLocation, quick_fp: str) -> Mapping[str, int]:
    """Map each already-published relative asset key to its byte size."""
    cached: dict[str, int] = {}
    for spec in PROXY_TIER_SPECS.values():
        for item in _tier_published(loc, quick_fp, spec):
            cached[_asset_key(spec.cache_bucket, item.name)] = item.size
    for item in _scan_bucket(_bucket_dir(loc, quick_fp, "sprites"), _SHEET_RE):
        cached[_asset_key("sprites", item.name)] = item.size
    return cached


def _require_source(source: CameraVideoSource) -> str:
    if not isinstance(source, CameraVideoSource):
        raise _invalid("source must be a CameraVideoSource")
    return validate_quick_fp(source.quick_fp)


def _validate_active_quick_fps(active_quick_fps: Iterable[str]) -> tuple[str, ...]:
    if isinstance(active_quick_fps, (str, bytes, bytearray)) or not isinstance(
        active_quick_fps, Iterable
    ):
        raise _invalid("active_quick_fps must be an iterable of quick_fp strings")
    return tuple(validate_quick_fp(fp) for fp in active_quick_fps)


def _validate_target_bytes(target_bytes: int | None) -> int | None:
    if target_bytes is not None and (
        isinstance(target_bytes, bool) or not isinstance(target_bytes, int) or target_bytes < 0
    ):
        raise _invalid("target_bytes must be a non-negative integer")
    return target_bytes


def project_has_cameras(project: EpisodeProject) -> bool:
    """Return whether *project* has any registered cameras on its timeline."""
    return bool(project.timeline.cameras)


def project_camera_quick_fps(project: EpisodeProject) -> tuple[str, ...]:
    """Return unique valid ``quick_fp`` keys for camera media referenced by *project*."""
    ids = {media.source_id for cam in project.timeline.cameras for media in cam.media}
    fps: list[str] = []
    for src in project.sources:
        raw = src.storage.quick_fp if src.id in ids and src.storage is not None else None
        if raw:
            try:
                fps.append(validate_quick_fp(raw))
            except CodedValueError:
                continue
    return tuple(dict.fromkeys(fps))


def resolve_project_camera_source(
    project: EpisodeProject, workspace: Path, quick_fp: str
) -> CameraVideoSource:
    """Resolve one camera-referenced ``SourceRecording`` in *project* into a ``CameraVideoSource``."""
    fp = validate_quick_fp(quick_fp)
    if not project.timeline.cameras:
        raise CodedValueError("This project has no video.", code="no_video")
    ids = {media.source_id for cam in project.timeline.cameras for media in cam.media}
    src = next(
        (s for s in project.sources if s.id in ids and s.storage and s.storage.quick_fp == fp),
        None,
    )
    if src is None:
        raise CodedValueError("Camera media missing from project.", code="camera_media_missing")
    raw_path = _plain_path(src.path)
    return video_source(src, raw_path if raw_path.is_absolute() else workspace / raw_path, fp)


def project_camera_sources(project: EpisodeProject, workspace: Path) -> list[CameraVideoSource]:
    """Every camera file previews can be built from; one without video metadata is left out."""
    sources = []
    for fp in project_camera_quick_fps(project):
        try:
            sources.append(resolve_project_camera_source(project, workspace, fp))
        except CodedValueError:
            continue
    return sources


def _still_filename(plan: FullResStillPlan, crop: PixelCrop | None, *, keep: bool) -> str:
    if keep:
        base = f"still_{plan.pts_ms:010d}"
    else:
        base = f"{_PAUSED_STILL}_{round(plan.source_sec * 1_000_000):013d}"
    if crop is None:
        return f"{base}.jpg"
    return f"{base}_crop_{crop.x}x{crop.y}_{crop.width}x{crop.height}.jpg"


def _drop_old_paused_stills(directory: Path) -> None:
    """Keep the newest stills of a paused picture; an original's frame can be megabytes."""
    made: list[tuple[int, Path]] = []
    for path in directory.glob(f"{_PAUSED_STILL}_*.jpg"):
        with contextlib.suppress(OSError):
            made.append((file_stamp(path.lstat()).mtime_ns, path))
    for _made_ns, path in sorted(made)[:-_MAX_PAUSED_STILLS]:
        with contextlib.suppress(OSError):
            path.unlink()


class VideoProxyService:
    """Builds, lists and evicts derived camera media for one workspace."""

    def __init__(
        self,
        workspace: Path | str,
        *,
        ffmpeg_bin: str | None = None,
        probe: VideoEncoderProbe | None = None,
        runner: Runner | None = None,
        local_cache_base: Path | None = None,
        disk_usage: DiskUsageFn = shutil.disk_usage,
    ) -> None:
        if not isinstance(workspace, (str, Path)) or not str(workspace).strip():
            raise _invalid("workspace must be a directory path")
        self._workspace = Path(workspace)
        self._ffmpeg_bin = ffmpeg_bin
        self._probe_result = probe
        self._runner: Runner = runner if runner is not None else _default_runner
        self._local_cache_base = local_cache_base
        self._disk_usage = disk_usage
        self._engine: FFmpegEngine | None = None

    def cache_location(self) -> VideoCacheLocation:
        """Resolve the cache root; a cloud-synced workspace redirects to the local cache."""
        return resolve_video_cache_location(
            self._workspace, local_cache_base=self._local_cache_base
        )

    def _bin(self) -> str:
        if self._ffmpeg_bin is not None:
            return self._ffmpeg_bin
        return self._resolve_engine().ffmpeg

    def _resolve_engine(self) -> FFmpegEngine:
        if self._engine is None:
            try:
                self._engine = FFmpegEngine(self._ffmpeg_bin)
            except FFmpegPairResolutionError:
                raise CodedValueError("ffmpeg is unavailable", code="ffmpeg_unavailable") from None
        return self._engine

    def _probe(self) -> VideoEncoderProbe:
        if self._probe_result is None:
            self._probe_result = probe_video_encoder_tier(self._resolve_engine())
        return self._probe_result

    def _keyframe_gap(self, source: CameraVideoSource, job: ProxyBuildJob) -> float | None:
        """Longest wait for a keyframe within *job*, or None when the file cannot tell."""
        try:
            return self._resolve_engine().video_keyframe_gap_sec(
                source.source_path,
                start_sec=max(0.0, job.start_sec - 1.0),  # where the build's read seeks to
                end_sec=job.end_sec,
            )
        except CodedValueError:
            return None

    def _runner_for(self, source: CameraVideoSource) -> Runner:
        """Run ffmpeg on *source*, and drop what it made when another file took its place."""

        def run(argv: Sequence[str]) -> None:
            if source.freed and not source.source_path.is_file():
                raise CodedValueError(
                    "This camera file is only in your bucket.", code="source_released"
                )
            require_same_file(source.source_path, source.quick_fp)
            try:
                self._runner(argv)
            except (process.CalledProcessError, process.TimeoutExpired, OSError):
                require_file(source.source_path)
                raise
            require_same_file(source.source_path, source.quick_fp)

        return run

    def _run_job(
        self,
        job: ProxyBuildJob,
        source: CameraVideoSource,
        loc: VideoCacheLocation,
        grid: SpriteGridPlan,
    ) -> ProxyJobOutcome:
        return run_proxy_job(
            job,
            source,
            loc,
            grid,
            runner=self._runner_for(source),
            bin_fn=self._bin,
            probe_fn=self._probe,
            keyframe_gap_fn=lambda job: self._keyframe_gap(source, job),
            publish_fn=publish_completed_file,
        )

    def build_camera_proxies(
        self,
        source: CameraVideoSource,
        *,
        playhead_sec: float = 0.0,
        include_1080p_local: bool = False,
        tiers: Sequence[ProxyTier] = _DEFAULT_TIERS,
        should_cancel: Callable[[], bool] | None = None,
        max_jobs: int | None = None,
        skip_keys: Collection[str] = (),
        progress: ProgressReporter | None = None,
    ) -> ProxyBuildResult:
        """Build sprites, then base proxies outward from the playhead, then optional 1080p.

        Assets in *skip_keys* are left out, so a caller building one asset at a time can move
        past one that keeps failing.
        """
        fp = _require_source(source)
        if max_jobs is not None and (
            isinstance(max_jobs, bool) or not isinstance(max_jobs, int) or max_jobs < 0
        ):
            raise _invalid("max_jobs must be a non-negative integer")
        loc = self.cache_location()
        with _entry_lock(loc.cache_root, fp, "previews"):
            _open_entry(loc, fp)
            if source.fps > MAX_PREVIEW_FPS and _limits_playback(loc, fp):
                source = replace(source, fps=MAX_PREVIEW_FPS)
            cached = _cached_assets(loc, fp)
            queue = tuple(
                job
                for job in plan_proxy_build_queue(
                    fp,
                    source.duration_sec,
                    playhead_sec=playhead_sec,
                    tiers=tiers,
                    include_1080p_local=include_1080p_local,
                )
                if source.needs(job) and job.asset_key not in skip_keys
            )
            grid = plan_sprite_sheets(fp, source.duration_sec)
            outcomes, cancelled = execute_proxy_build_queue(
                queue,
                cached,
                lambda job: self._run_job(job, source, loc, grid),
                max_jobs=max_jobs,
                should_cancel=should_cancel,
                progress=progress,
            )
        return ProxyBuildResult(
            fp, outcomes, cancelled, loc.cache_root, loc.redirected_for_cloud_sync
        )

    def preview_counts(
        self, source: CameraVideoSource, *, include_1080p_local: bool = False
    ) -> tuple[int, int]:
        """``(published, planned)`` sprite sheets and proxy segments for *source*."""
        fp = _require_source(source)
        cached = _cached_assets(self.cache_location(), fp)
        planned = source.previews(include_1080p_local=include_1080p_local)
        return sum(job.asset_key in cached for job in planned), len(planned)

    @staticmethod
    def _plan_still(
        source: CameraVideoSource, at_sec: float, decode_ms: float | None = None
    ) -> FullResStillPlan:
        return plan_full_res_still(
            source.quick_fp,
            at_sec,
            duration_sec=source.duration_sec,
            estimated_decode_ms=decode_ms,
        )

    def extract_full_res_still(
        self,
        source: CameraVideoSource,
        at_sec: float,
        *,
        crop: PixelCrop | None = None,
        keep: bool = True,
    ) -> StillExtractResult:
        """Extract (or re-use) the full-resolution still of the frame on screen at *at_sec*.

        Without *keep* it is only for the paused monitor: no manifest lists it, no guest gets it,
        and only the newest ``_MAX_PAUSED_STILLS`` of a camera file stay on disk.
        """
        fp = _require_source(source)
        if crop is not None and not isinstance(crop, PixelCrop):
            raise _invalid("crop must be a PixelCrop or None")
        plan = self._plan_still(source, at_sec)
        loc = self.cache_location()
        name = _still_filename(plan, crop, keep=keep)
        with _entry_lock(loc.cache_root, fp, "stills"):
            _open_entry(loc, fp)
            dest = resolve_cache_bucket_path(
                loc.cache_root, fp, "stills", name, workspace_root=loc.workspace_root
            )
            key = _asset_key("stills", name)
            existing = _published_size(dest)
            if existing:
                return StillExtractResult(
                    fp, key, dest, plan.pts_ms, existing, True, plan.within_budget
                )
            temp = dest.with_name(f"part-{Path(name).stem}-{os.getpid()}.jpg")
            argv = build_full_res_still_args(
                source.source_path,
                temp,
                plan,
                crop=crop,
                colors=source.colors,
                ffmpeg_bin=self._bin(),
            )
            started = time.monotonic()
            size, failure = _run_and_publish(
                self._runner_for(source), argv, temp, dest, None, publish_fn=publish_completed_file
            )
            elapsed_ms = (time.monotonic() - started) * 1000.0
            if not keep:
                _drop_old_paused_stills(dest.parent)
        if failure is not None:
            raise CodedValueError(
                f"full-resolution still extraction failed: {failure}", code="video_still_failed"
            )
        within = self._plan_still(source, at_sec, elapsed_ms).within_budget
        return StillExtractResult(fp, key, dest, plan.pts_ms, size, False, within)

    def build_camera_manifest(
        self, source: CameraVideoSource, audience: ManifestAudience
    ) -> VideoManifest:
        """List the published assets for one audience (never 1080p to guests)."""
        fp = _require_source(source)
        loc = self.cache_location()
        dropped = previews_dropped(loc, fp)  # first: one that goes meanwhile makes the list old
        duration = source.duration_sec
        tiers: dict[ProxyTier, tuple[ManifestSegment, ...]] = {}
        for spec in PROXY_TIER_SPECS.values():
            if spec.local_only and audience != "host":
                continue
            segments = []
            for item in _tier_published(loc, fp, spec):
                start = item.index * spec.segment_duration_sec
                if start >= duration:
                    continue
                end = min(duration, start + spec.segment_duration_sec)
                key = _asset_key(spec.cache_bucket, item.name)
                segments.append(ManifestSegment(item.index, start, end, item.size, key))
            if segments:
                tiers[spec.tier] = tuple(segments)
        sheet_count = len(plan_sprite_sheets(fp, duration).sheets)
        sprites = tuple(
            ManifestSpriteEntry(item.index, item.size, _asset_key("sprites", item.name))
            for item in _scan_bucket(_bucket_dir(loc, fp, "sprites"), _SHEET_RE)
            if item.index < sheet_count
        )
        stills = tuple(
            ManifestStillEntry(item.index, item.size, _asset_key("stills", item.name))
            for item in _scan_bucket(_bucket_dir(loc, fp, "stills"), _STILL_RE)
        )
        return build_video_manifest(
            audience,
            fp,
            duration,
            segments_by_tier=tiers,
            sprites=sprites,
            stills=stills,
            dropped=dropped,
        )

    def evict_video_cache(
        self,
        *,
        target_bytes: int | None = None,
        active_quick_fps: Iterable[str] = (),
        linked_quick_fps: Iterable[str] | None = None,
        keep_1080p: bool = True,
    ) -> CacheEvictionResult:
        """Evict least-recently-used inactive entries; raw media and exports are never touched.

        Without *keep_1080p*, the 1080p files of active entries go next, if that is not enough.
        *linked_quick_fps* are the active ones that review links show. With them, what a synced
        project still has in its own folder goes too.
        """
        loc = self.cache_location()
        result = evict_lru(
            loc.cache_root,
            target_bytes=_validate_target_bytes(target_bytes),
            active_quick_fps=_validate_active_quick_fps(active_quick_fps),
            disk_usage=self._disk_usage,
            workspace_root=loc.workspace_root,
            keep_1080p=keep_1080p,
        )
        if linked_quick_fps is not None:
            linked = _validate_active_quick_fps(linked_quick_fps)
            result = clear_left_in_project(loc, linked, result, keep_1080p=keep_1080p)
        return result

    def drop_previews(self, quick_fp: str) -> None:
        """Remove what was made from *quick_fp*, for a file that has to be read again."""
        loc = self.cache_location()
        with _entry_lock(loc.cache_root, quick_fp, "previews"):
            drop_everywhere(loc, quick_fp)

    def _room_keeper(self) -> PreviewRoomKeeper:
        loc = self.cache_location()
        return PreviewRoomKeeper(
            loc,
            self._disk_usage,
            lambda fp: _cached_assets(loc, fp),
            lambda target, in_use: self.evict_video_cache(
                target_bytes=target, active_quick_fps=in_use
            ),
        )

    def make_room(self, wish: PreviewWish, *, files_ahead: int) -> PreviewRoom:
        """Make room for the next *files_ahead* previews of *wish* near its playhead.

        The answer names the ones to leave out: ``video_cache_full`` when the files in use fill
        the budget, and ``video_disk_low`` when more would leave the disk too full for recording
        and saving.
        """
        return self._room_keeper().make(wish, files_ahead=files_ahead)

    def has_better_previews(self, wish: PreviewWish, *, files_ahead: int) -> bool:
        """Whether a build that ran out of room should go on, after a move or with new space."""
        return self._room_keeper().has_better(wish, files_ahead=files_ahead)

    def previews_dropped(self, quick_fp: str) -> int:
        """How many previews of *quick_fp* made room for others since Studio started."""
        return previews_dropped(self.cache_location(), quick_fp)

    def inspect_video_cache_storage(
        self,
        *,
        active_quick_fps: Iterable[str] = (),
        linked_quick_fps: Iterable[str] = (),
        keep_1080p: bool = True,
    ) -> VideoProxyStorageStatus:
        """Report per-bucket usage, the budget and what `evict_video_cache` could reclaim."""
        loc = self.cache_location()
        linked = _validate_active_quick_fps(linked_quick_fps)
        summary = inspect_cache_storage(
            loc,
            active_quick_fps=_validate_active_quick_fps(active_quick_fps),
            left_in_project=previews_left_in_project(loc, linked),
            disk_usage=self._disk_usage,
            keep_1080p=keep_1080p,
        )
        return VideoProxyStorageStatus(
            summary.cache_root,
            summary.redirected_for_cloud_sync,
            summary.cloud_sync_provider,
            summary.budget_bytes,
            summary.volume_total_bytes,
            summary.volume_free_bytes,
            summary.total_used_bytes,
            summary.reclaimable_bytes,
            summary.pinned_bytes,
            summary.over_budget,
            summary.entry_count,
            *astuple(summary.buckets),
        )

    def resolve_cached_video_asset(
        self, quick_fp: str, asset_key: str, *, location: VideoCacheLocation | None = None
    ) -> CachedVideoAsset:
        """Resolve and validate a regular proxy/sprite/still file inside ``{quick_fp}`` cache."""
        fp = validate_quick_fp(quick_fp)
        key = validate_relative_asset_key(asset_key)
        parts = tuple(key.split("/"))
        bucket = _BUCKET_BY_RELPATH.get(parts[:-1])
        if bucket is None:
            raise _invalid(f"asset_key must target a derived video bucket: {key!r}")
        filename = parts[-1]
        if filename.lower().startswith("part-"):
            raise _invalid(f"staging temp video assets cannot be served: {key!r}")
        ext = Path(filename).suffix.lower()
        media_type = _ASSET_MIME_TYPES.get(ext)
        if media_type is None:
            raise _invalid(f"unsupported video asset extension for {key!r}")
        loc = location or self.cache_location()
        asset_path = resolve_cache_bucket_path(
            loc.cache_root, fp, bucket, filename, workspace_root=loc.workspace_root
        )
        try:
            info = asset_path.lstat()
        except FileNotFoundError:
            raise CodedValueError(
                f"Cached video asset not found: {key}", code="not_found"
            ) from None
        except OSError as exc:
            raise _invalid(f"unable to inspect cached video asset: {key}") from exc
        if stat.S_ISLNK(info.st_mode):
            raise CodedValueError(
                f"refusing symlinked cache path: {filename}",
                code="unsafe_video_cache_path",
            )
        if not stat.S_ISREG(info.st_mode):
            raise _invalid(f"cached video asset is not a regular file: {key}")
        return CachedVideoAsset(asset_path, media_type, key, info.st_size)

    def encoding_tools(self) -> tuple[FFmpegEngine, VideoEncoderProbe, Runner]:
        return self._resolve_engine(), self._probe(), self._runner

    def resolve_guest_review_picture_asset(self, quick_fp: str, asset_key: str) -> CachedVideoAsset:
        """Resolve a guest-safe (360p/540p proxy or still) asset inside ``{quick_fp}`` cache."""
        fp = validate_quick_fp(quick_fp)
        key = validate_relative_asset_key(asset_key)
        parts = tuple(key.split("/"))
        bucket = _BUCKET_BY_RELPATH.get(parts[:-1])
        if bucket is None:
            raise _invalid(f"asset_key must target a derived video bucket: {key!r}")
        if bucket not in _GUEST_REVIEW_PICTURE_BUCKETS or parts[-1].lower().startswith(
            _PAUSED_STILL
        ):
            raise CodedValueError(f"asset not allowed for guest: {key!r}", code="forbidden")
        loc = link_location(self.cache_location(), fp)
        return self.resolve_cached_video_asset(fp, key, location=loc)

    def build_guest_review_picture(
        self,
        shown: EpisodeProject | PicturePlan,
        *,
        token: str,
        video_enabled: bool,
        deliver_listen: bool,
        capabilities: Sequence[str] | None,
        guest_mode: str | None,
        frozen_review: bool,
        review_version_id: str | None = None,
        review_version_label: str | None = None,
        captions: Sequence[ProgramCaptionCue] = (),
    ) -> Mapping[str, Any] | None:
        """Assemble sanitized guest Review Picture payload from the cached previews."""
        from podcast_mcp.services.media import _video_review_picture_project as _picture

        return _picture.build_project_guest_review_picture(
            shown,
            self.cache_location(),
            token,
            video_enabled,
            deliver_listen,
            capabilities,
            guest_mode,
            frozen_review,
            review_version_id,
            review_version_label,
            captions,
        )
