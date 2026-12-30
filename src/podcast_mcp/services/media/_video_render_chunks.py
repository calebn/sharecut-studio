"""Slice-level FFmpeg render execution, temp publishing, and master mux helpers (VID-11)."""

from __future__ import annotations

import contextlib
import hashlib
import stat
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines.ffmpeg.video_args import (
    ChunkRenderOptions,
    build_chunk_render_args,
    build_concat_video_args,
    build_mux_master_args,
    ffmpeg_args_digest,
)
from podcast_mcp.engines.ffmpeg.video_composite_args import (
    CompositeTileInput,
    build_composite_chunk_render_args,
)
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.models.video import VideoColors
from podcast_mcp.services.media._video_ffmpeg_run import (
    LateAfterSleepError,
    SleptDuringRunError,
    run_video_ffmpeg,
)
from podcast_mcp.services.media._video_render_captions import (
    ResolvedLowerThird,
    write_chunk_ass_text,
)
from podcast_mcp.services.media._video_render_overlays import (
    ResolvedRenderOverlay,
    chunk_overlay_inputs,
)
from podcast_mcp.services.media._video_render_sources import ResolvedSlice, concat_line
from podcast_mcp.util import process
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.atomic_json import copy_file_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import raise_if_cancel_requested
from podcast_mcp.util.write_failure import is_disk_full

Runner = Callable[[Sequence[str]], None]
CancelCheck = Callable[[], bool]

#: A minute of 4K HDR at 60 frames a second can take most of this on a slow computer.
_RUN_TIMEOUT_SEC = 1800.0


def _err(message: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(message, code=code)


def _default_runner(argv: Sequence[str]) -> None:
    run_video_ffmpeg(argv, _RUN_TIMEOUT_SEC)


def _published_size(path: Path) -> int:
    try:
        info = path.lstat()
    except OSError:
        return 0
    return info.st_size if stat.S_ISREG(info.st_mode) else 0


def _failure_code(exc: Exception) -> str:
    if isinstance(exc, process.CalledProcessError):
        return f"ffmpeg_exit_{exc.returncode}"
    if isinstance(exc, process.TimeoutExpired):
        return "ffmpeg_timeout"
    return "ffmpeg_unavailable"


@dataclass(frozen=True)
class RenderTarget:
    """Resolved export preset, availability, encoder, overlays, lower-third, and caption context."""

    preset: _vp.VideoExportPreset
    avail: _vp.PresetAvailability
    fps: _vp.FrameRate
    probe: VideoEncoderProbe
    allow_hevc: bool
    overlays: tuple[ResolvedRenderOverlay, ...] = ()
    lower_thirds: tuple[ResolvedLowerThird, ...] = ()
    colors: VideoColors = field(default_factory=VideoColors)
    #: The captions to burn in, on the program's clock; ``None`` burns none.
    captions_ass: str | None = None

    def chunk_ass_cb(self, dest_dir: Path) -> Callable[[_vp.ExportChunk], Path | None] | None:
        if self.captions_ass is None and not self.lower_thirds:
            return None
        geom = (self.avail.effective_width, self.avail.effective_height, self.preset.aspect)
        return lambda ch: write_chunk_ass_text(
            self.captions_ass,
            self.lower_thirds,
            self.colors,
            ch,
            dest_dir=dest_dir,
            geometry=geom,
        )


def _run_ffmpeg_to_path(
    runner: Runner,
    argv_builder: Callable[[Path], tuple[str, ...]],
    temp: Path,
) -> tuple[int, str]:
    argv = argv_builder(temp)
    digest = ffmpeg_args_digest(argv)
    for last_try in (False, True):
        temp.unlink(missing_ok=True)
        try:
            runner(argv)
            break
        except (process.CalledProcessError, process.TimeoutExpired, OSError) as exc:
            # Another encoder would fill the disk too, so this is no reason to fall back to one.
            if is_disk_full(exc):
                raise
            # Not the encoder's fault, maybe, and another one makes the whole show again.
            if not last_try and isinstance(exc, (LateAfterSleepError, SleptDuringRunError)):
                continue
            raise _err(
                f"Video render failed ({_failure_code(exc)}).", "video_render_failed"
            ) from exc
    size = _published_size(temp)
    if size <= 0:
        raise _err("Video render produced an empty output file.", "video_render_failed")
    return size, digest


def run_ffmpeg_to_dest(
    runner: Runner,
    argv_builder: Callable[[Path], tuple[str, ...]],
    dest: Path,
) -> tuple[int, str]:
    """Run FFmpeg into a hidden temp file beside *dest* and atomically publish it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=".part-", suffix=".mp4", dir=dest.parent, delete=False
    ) as tf:
        temp = Path(tf.name)
    try:
        size, digest = _run_ffmpeg_to_path(runner, argv_builder, temp)
        publish_completed_file(temp, dest)
        return size, digest
    finally:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)


def render_single_slice(
    runner: Runner,
    bin_cmd: str,
    sl: ResolvedSlice,
    target: RenderTarget,
    dest: Path,
    *,
    ass_cb: Callable[[_vp.ExportChunk], Path | None] | None = None,
) -> tuple[int, str]:
    """Render one single-camera or composite camera slice into *dest*."""
    ass_path: Path | None = None
    try:
        if ass_cb is not None:
            ass_path = ass_cb(sl.chunk)
        ro = ChunkRenderOptions(
            fps=target.fps,
            source_start_sec=sl.source_start_sec,
            source_mode=sl.source_mode,
            crop=sl.crop,
            colors=sl.colors,
            subtitles_ass_path=ass_path,
            overlays=chunk_overlay_inputs(target.overlays, sl.chunk),
            allow_hevc_hardware=target.allow_hevc,
            hevc_legal_cleared=target.allow_hevc,
            ffmpeg_bin=bin_cmd,
        )

        def _build_args(dest_path: Path) -> tuple[str, ...]:
            if sl.tiles:
                tile_inputs = tuple(
                    CompositeTileInput(
                        camera_id=t.camera_id,
                        source_path=t.src_file,
                        source_start_sec=t.source_start_sec,
                        source_mode=t.source_mode,
                        crop=t.crop,
                        source_dims=t.source_dims,
                        colors=t.colors,
                    )
                    for t in sl.tiles
                )
                return build_composite_chunk_render_args(
                    tile_inputs,
                    dest_path,
                    preset=target.preset,
                    availability=target.avail,
                    chunk=sl.chunk,
                    probe=target.probe,
                    options=ro,
                )
            return build_chunk_render_args(
                sl.src_file,
                dest_path,
                preset=target.preset,
                availability=target.avail,
                chunk=sl.chunk,
                probe=target.probe,
                options=ro,
            )

        return run_ffmpeg_to_dest(runner, _build_args, dest)
    finally:
        if ass_path is not None:
            with contextlib.suppress(OSError):
                ass_path.unlink(missing_ok=True)


def render_slices_to_dest(
    runner: Runner,
    bin_cmd: str,
    slices: Sequence[ResolvedSlice],
    target: RenderTarget,
    dest: Path,
    *,
    ass_cb: Callable[[_vp.ExportChunk], Path | None] | None = None,
    cancel_check: CancelCheck | None = None,
) -> tuple[int, str]:
    """Render one or more slices and concat-mux into *dest* cleanly."""
    raise_if_cancel_requested(cancel_check, "Video render cancelled")
    if len(slices) == 1:
        return render_single_slice(runner, bin_cmd, slices[0], target, dest, ass_cb=ass_cb)
    dest.parent.mkdir(parents=True, exist_ok=True)
    sub_paths: list[Path] = []
    concat_path: Path | None = None
    try:
        for idx, sl in enumerate(slices):
            raise_if_cancel_requested(cancel_check, "Video render cancelled")
            with tempfile.NamedTemporaryFile(
                prefix=f".sub-{idx}-", suffix=".mp4", dir=dest.parent, delete=False
            ) as sf:
                sub_p = Path(sf.name)
            sub_paths.append(sub_p)
            render_single_slice(runner, bin_cmd, sl, target, sub_p, ass_cb=ass_cb)
        raise_if_cancel_requested(cancel_check, "Video render cancelled")
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=".concat-",
            suffix=".txt",
            dir=dest.parent,
            delete=False,
        ) as tf:
            concat_file = Path(tf.name)
            concat_path = concat_file
            for sp in sub_paths:
                tf.write(concat_line(sp))
        return run_ffmpeg_to_dest(
            runner,
            lambda t: build_concat_video_args(concat_file, t, ffmpeg_bin=bin_cmd),
            dest,
        )
    finally:
        if concat_path is not None:
            with contextlib.suppress(OSError):
                concat_path.unlink(missing_ok=True)
        for sp in sub_paths:
            with contextlib.suppress(OSError):
                sp.unlink(missing_ok=True)


def mux_chunks_to_dest(
    runner: Runner,
    bin_cmd: str,
    chunk_paths: Sequence[Path],
    master_audio: Path | None,
    out_dest: Path,
    concat_dir: Path,
    *,
    picture_sec: float,
    audio_from: float | None = None,
    edge_fade_sec: float = 0.0,
) -> tuple[int, str, bool]:
    """Concatenate cached chunk MP4s and optionally mux mastered WAV audio into *out_dest*.

    The sound is the whole master, or as much as the picture lasts from *audio_from* on, with
    *edge_fade_sec* of fade at both ends of that range.
    """
    if master_audio is None:
        if len(chunk_paths) != 1:
            raise _err(
                "Master audio file is required when muxing multiple video chunks.",
                "missing_media",
            )
        out_dest.parent.mkdir(parents=True, exist_ok=True)
        copy_file_atomic(chunk_paths[0], out_dest)
        digest = hashlib.sha256(chunk_paths[0].name.encode("utf-8")).hexdigest()
        return _published_size(out_dest), digest, False

    # FFmpeg skips a missing file and still succeeds, with a hole in the picture.
    if any(_published_size(chunk_path) == 0 for chunk_path in chunk_paths):
        raise _err("A rendered piece went missing. Export again.", "video_render_failed")
    concat_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        prefix=".concat-",
        suffix=".txt",
        dir=concat_dir,
        delete=False,
    ) as tf:
        concat_path = Path(tf.name)
        for chunk_path in chunk_paths:
            tf.write(concat_line(chunk_path))
    try:
        size, digest = run_ffmpeg_to_dest(
            runner,
            lambda temp: build_mux_master_args(
                concat_path,
                master_audio,
                temp,
                ffmpeg_bin=bin_cmd,
                audio_start_sec=audio_from,
                audio_duration_sec=None if audio_from is None else picture_sec,
                picture_sec=picture_sec,
                edge_fade_sec=edge_fade_sec,
            ),
            out_dest,
        )
        return size, digest, True
    finally:
        with contextlib.suppress(OSError):
            concat_path.unlink(missing_ok=True)
