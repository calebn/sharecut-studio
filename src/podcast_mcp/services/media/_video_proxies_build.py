"""Internal execution & progress/cancellation loop for VideoProxyService (#6034, #6344)."""

from __future__ import annotations

import math
import os
import re
import stat
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from podcast_mcp.engines.ffmpeg.video_args import (
    build_proxy_transcode_args,
    build_sprite_sheet_args,
)
from podcast_mcp.engines.video_cache import (
    CacheBucket,
    VideoCacheLocation,
    resolve_cache_bucket_path,
    validate_quick_fp,
)
from podcast_mcp.engines.video_colors import SourceColors, source_colors
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.engines.video_proxy_plan import (
    PROXY_TIER_SPECS,
    ProxyBuildJob,
    ProxyTier,
    SpriteGridPlan,
    compute_proxy_dimensions,
    plan_proxy_build_queue,
)
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.services.media._video_ffmpeg_run import run_video_ffmpeg
from podcast_mcp.util import process
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.progress import (
    ProgressReporter,
    resolve_progress_task,
)
from podcast_mcp.util.project_state import current_cancel_check

JobStatus = Literal["built", "cached", "failed"]
Runner = Callable[[Sequence[str]], None]

MAX_SOURCE_DURATION_SEC = 48 * 3600.0
MIN_SOURCE_FPS = 1.0 / 1001.0
MAX_PREVIEW_FPS = 60.0  # enough to edit by; a slow-motion file has 120, 240 or more
MAX_SOURCE_DIMENSION = 32_768
# Phones and cameras write a keyframe every half second to two seconds; 29.97 fps lands just over.
MAX_SPRITE_KEYFRAME_GAP_SEC = 2.5
_RUN_TIMEOUT_SEC = 900.0
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _invalid(message: str) -> CodedValueError:
    return CodedValueError(message, code="invalid_arguments")


def _positive(value: float, name: str, maximum: float, *, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(f"{name} must be a finite number")
    try:
        out = float(value)
    except OverflowError:
        raise _invalid(f"{name} is out of range") from None
    too_small = out < minimum if minimum > 0.0 else out <= 0.0
    if not math.isfinite(out) or too_small or out > maximum:
        bound = f">= {minimum:g}" if minimum > 0.0 else "> 0"
        raise _invalid(f"{name} must be finite, {bound} and <= {maximum:g}")
    return out


def _dimension(value: int, name: str) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 2 <= value <= MAX_SOURCE_DIMENSION
    ):
        raise _invalid(f"{name} must be an integer in [2, {MAX_SOURCE_DIMENSION}]")
    return value


def _plain_path(raw: object) -> Path:
    text = str(raw) if isinstance(raw, (str, Path)) else ""
    if (
        not text.strip()
        or _CONTROL_RE.search(text)
        or text.lstrip().startswith("-")
        or ".." in Path(text).parts
    ):
        raise _invalid("source_path must be a plain file path")
    return Path(text)


@dataclass(frozen=True, slots=True)
class CameraVideoSource:
    """One camera source file plus the probed facts the planners need.

    *width* and *height* are those of the picture as it is shown, after its rotation.
    """

    quick_fp: str
    source_path: Path
    duration_sec: float
    width: int
    height: int
    fps: float = 30.0
    codec: str = ""
    colors: SourceColors | None = None
    #: The parts of the file that the show uses, in seconds, for a file that needs no more than
    #: those and no filmstrip. A camera's file is prepared whole.
    only_spans: tuple[tuple[float, float], ...] | None = None
    #: ``release-local`` freed the file: until it is fetched back only finished previews play.
    freed: bool = False

    def __post_init__(self) -> None:
        validate_quick_fp(self.quick_fp)
        set_attr = object.__setattr__
        set_attr(self, "source_path", _plain_path(self.source_path))
        set_attr(
            self,
            "duration_sec",
            _positive(self.duration_sec, "duration_sec", MAX_SOURCE_DURATION_SEC),
        )
        set_attr(self, "width", _dimension(self.width, "width"))
        set_attr(self, "height", _dimension(self.height, "height"))
        set_attr(self, "fps", _positive(self.fps, "fps", math.inf, minimum=MIN_SOURCE_FPS))

    def needs(self, job: ProxyBuildJob) -> bool:
        """Whether *job* makes something that is shown from this file."""
        if job.tier == "proxy_1080p_local":
            size, smaller = (
                compute_proxy_dimensions(self.width, self.height, tier)
                for tier in (job.tier, "proxy_540p")
            )
            if size == smaller:
                return False
        if self.only_spans is None:
            return True
        return job.kind != "sprite_sheet" and any(
            job.start_sec < end and job.end_sec > start for start, end in self.only_spans
        )

    def previews(self, *, include_1080p_local: bool = False) -> list[ProxyBuildJob]:
        """Everything that is made from this file, in order."""
        jobs = plan_proxy_build_queue(
            self.quick_fp, self.duration_sec, include_1080p_local=include_1080p_local
        )
        return [job for job in jobs if self.needs(job)]


def video_source(
    src: SourceRecording,
    media_path: Path,
    quick_fp: str,
    only_spans: tuple[tuple[float, float], ...] | None = None,
) -> CameraVideoSource:
    """What building previews of the file *src* at *media_path* needs to know."""
    v = src.video
    duration = (src.duration_sec if src.duration_sec is not None else v.duration_sec) if v else 0.0
    if v is None or duration <= 0.0:
        raise CodedValueError(
            "Camera video metadata is unavailable.", code="video_metadata_missing"
        )
    return CameraVideoSource(
        quick_fp,
        media_path,
        duration,
        *v.shown_size,
        v.fps_num / v.fps_den,
        v.codec.lower(),
        colors=source_colors(v),
        only_spans=only_spans,
        freed=bool(src.storage and src.storage.remote and src.storage.remote.released),
    )


@dataclass(frozen=True, slots=True)
class ProxyJobOutcome:
    asset_key: str
    kind: str
    tier: ProxyTier | None
    status: JobStatus
    byte_size: int
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class ProxyBuildResult:
    quick_fp: str
    outcomes: tuple[ProxyJobOutcome, ...]
    cancelled: bool
    cache_root: Path
    redirected_for_cloud_sync: bool

    def _count(self, status: JobStatus) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == status)

    @property
    def built(self) -> int:
        return self._count("built")

    @property
    def cached(self) -> int:
        return self._count("cached")

    @property
    def failed(self) -> int:
        return self._count("failed")


def _published_stat(path: Path) -> FileStamp | None:
    """The stamp of a regular, non-symlink file with something in it."""
    try:
        info = path.lstat()
    except OSError:
        return None
    return file_stamp(info) if stat.S_ISREG(info.st_mode) and info.st_size else None


def _published_size(path: Path) -> int:
    """Byte size of a regular, non-symlink file; ``0`` for anything else (or a missing path)."""
    stamp = _published_stat(path)
    return 0 if stamp is None else stamp.size


def _failure_reason(exc: Exception) -> str:
    if isinstance(exc, process.CalledProcessError):
        return f"ffmpeg_exit_{exc.returncode}"
    if isinstance(exc, process.TimeoutExpired):
        return "ffmpeg_timeout"
    return "ffmpeg_unavailable"


def _default_runner(argv: Sequence[str]) -> None:
    run_video_ffmpeg(argv, _RUN_TIMEOUT_SEC)


def _run_and_publish(
    runner: Runner,
    argv: Sequence[str],
    temp: Path,
    dest: Path,
    cap: int | None,
    *,
    publish_fn: Callable[[Path, Path], Path] = publish_completed_file,
) -> tuple[int, str | None]:
    """Render to *temp*, then publish to *dest*; return ``(byte_size, failure_reason)``."""
    try:
        try:
            temp.unlink(missing_ok=True)  # never render through a planted link or stale temp
            runner(argv)
        except (process.CalledProcessError, process.TimeoutExpired, OSError) as exc:
            return 0, _failure_reason(exc)
        size = _published_size(temp)
        if size == 0:
            return 0, "empty_output"
        if cap is not None and size > cap:
            return size, "segment_over_cap"
        try:
            publish_fn(temp, dest)
        except OSError:
            return 0, "publish_failed"
        return size, None
    finally:
        temp.unlink(missing_ok=True)


def build_job_argv(
    job: ProxyBuildJob,
    source: CameraVideoSource,
    temp: Path,
    grid: SpriteGridPlan,
    *,
    bin_fn: Callable[[], str],
    probe_fn: Callable[[], VideoEncoderProbe],
    keyframe_gap_fn: Callable[[ProxyBuildJob], float | None],
) -> tuple[str, ...]:
    """Build deterministic FFmpeg command argv for a sprite sheet or proxy segment job."""
    if job.tier is None:
        sheet = grid.sheets[job.index]
        # Only HEVC: FFmpeg drops the keyframes of some open-GOP H.264 files with `nokey`.
        gap = keyframe_gap_fn(job) if source.codec == "hevc" else None
        return build_sprite_sheet_args(
            source.source_path,
            temp,
            sheet,
            keyframes_only=gap is not None and gap <= MAX_SPRITE_KEYFRAME_GAP_SEC,
            colors=source.colors,
            ffmpeg_bin=bin_fn(),
        )
    probe = probe_fn()
    if probe.tier == "none":
        raise CodedValueError("no video encoder is available", code="video_encoder_unavailable")
    return build_proxy_transcode_args(
        source.source_path,
        temp,
        tier=job.tier,
        source_dims=(source.width, source.height),
        probe=probe,
        fps=source.fps,
        start_sec=job.start_sec,
        duration_sec=job.end_sec - job.start_sec,
        colors=source.colors,
        ffmpeg_bin=bin_fn(),
    )


def run_proxy_job(
    job: ProxyBuildJob,
    source: CameraVideoSource,
    loc: VideoCacheLocation,
    grid: SpriteGridPlan,
    *,
    runner: Runner,
    bin_fn: Callable[[], str],
    probe_fn: Callable[[], VideoEncoderProbe],
    keyframe_gap_fn: Callable[[ProxyBuildJob], float | None],
    publish_fn: Callable[[Path, Path], Path] = publish_completed_file,
) -> ProxyJobOutcome:
    """Execute one proxy transcode or sprite extraction job into atomic cache storage."""
    spec = None if job.tier is None else PROXY_TIER_SPECS[job.tier]
    bucket: CacheBucket = "sprites" if spec is None else spec.cache_bucket
    name = job.asset_key.rsplit("/", 1)[1]
    failure: str | None
    size = 0
    try:
        dest = resolve_cache_bucket_path(
            loc.cache_root, source.quick_fp, bucket, name, workspace_root=loc.workspace_root
        )
        temp = dest.with_name(f"part-{Path(name).stem}-{os.getpid()}{Path(name).suffix}")
        argv = build_job_argv(
            job,
            source,
            temp,
            grid,
            bin_fn=bin_fn,
            probe_fn=probe_fn,
            keyframe_gap_fn=keyframe_gap_fn,
        )
    except CodedValueError as exc:
        failure = exc.code
    else:
        cap = None if spec is None else spec.max_segment_bytes
        size, failure = _run_and_publish(runner, argv, temp, dest, cap, publish_fn=publish_fn)
    status: JobStatus = "built" if failure is None else "failed"
    return ProxyJobOutcome(job.asset_key, job.kind, job.tier, status, size, failure)


def _plan_budgeted_jobs(
    queue: Sequence[ProxyBuildJob], cached: Mapping[str, int], max_jobs: int | None
) -> tuple[ProxyBuildJob, ...]:
    planned: list[ProxyBuildJob] = []
    planned_uncached = 0
    for job in queue:
        if job.asset_key in cached:
            planned.append(job)
            continue
        if max_jobs is not None and planned_uncached >= max_jobs:
            break
        planned.append(job)
        planned_uncached += 1
    return tuple(planned)


def _job_progress_copy(job: ProxyBuildJob) -> tuple[str, str]:
    if job.tier is None:
        return "sprites", f"sprite sheet {job.index + 1}"
    return "proxies", f"{job.tier.removeprefix('proxy_')} segment {job.index + 1}"


def execute_proxy_build_queue(
    queue: Sequence[ProxyBuildJob],
    cached: Mapping[str, int],
    run_job: Callable[[ProxyBuildJob], ProxyJobOutcome],
    *,
    max_jobs: int | None,
    should_cancel: Callable[[], bool] | None,
    progress: ProgressReporter | None,
) -> tuple[tuple[ProxyJobOutcome, ...], bool]:
    """Execute *queue* with honest capped progress updates and unified cancel checks."""
    planned = _plan_budgeted_jobs(queue, cached, max_jobs)
    planned_total = len(planned)
    ambient_cancel = current_cancel_check()
    outcomes: list[ProxyJobOutcome] = []
    cancelled = False

    def _cancel_requested() -> bool:
        return bool(
            (should_cancel is not None and should_cancel())
            or (ambient_cancel is not None and ambient_cancel())
        )

    last_phase: str | None = None
    with resolve_progress_task(
        "video_proxies_build",
        "Building video proxies",
        total=planned_total,
        prefer_parent=False,
        progress=progress,
    ) as prog:
        for pos, job in enumerate(planned, start=1):
            phase, noun = _job_progress_copy(job)
            if job.asset_key in cached:
                outcomes.append(
                    ProxyJobOutcome(
                        job.asset_key, job.kind, job.tier, "cached", cached[job.asset_key]
                    )
                )
                detail = f"Cached {noun} ({pos} of {planned_total})"
                if phase != last_phase:
                    prog.set_phase(phase, detail)
                    last_phase = phase
                prog.advance(1, message=detail)
                continue
            if _cancel_requested():
                prog.cancel("Video proxy build cancelled")
                cancelled = True
                break
            prog.set_phase(phase, f"Building {noun} ({pos} of {planned_total})")
            last_phase = phase
            outcome = run_job(job)
            outcomes.append(outcome)
            verb = "Built" if outcome.status == "built" else "Failed"
            prog.advance(1, message=f"{verb} {noun} ({pos} of {planned_total})")

    return tuple(outcomes), cancelled
