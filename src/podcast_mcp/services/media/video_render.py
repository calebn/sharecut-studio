"""FFmpeg chunked video render, cache reuse, social clip render, and master audio mux service (VID-11)."""

from __future__ import annotations

import contextlib
import hashlib
import re
import stat
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.engines import video_export_orchestrator as _vo
from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.video_args import (
    ChunkRenderOptions,
    build_chunk_render_args,
    build_mux_master_args,
    ffmpeg_args_digest,
)
from podcast_mcp.engines.video_captions import format_ass_timestamp
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe, probe_video_encoder_tier
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.video_export import (
    _DEFAULT_CACHE_DIR_REL,
    EncoderProbeInput,
    ProjectChunkExportPlanResult,
    _master_audio_file,
    _program_fps,
    _require_video,
    _resolve_contained_path,
    _resolve_preset,
    check_video_export_readiness,
    plan_project_social_clip,
    plan_project_video_export,
)
from podcast_mcp.services.media.video_reframe import render_project_captions
from podcast_mcp.util import process
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.atomic_json import copy_file_atomic, write_json_atomic
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError

Runner = Callable[[Sequence[str]], None]

_RUN_TIMEOUT_SEC = 900.0
_CACHE_DIR_RE = re.compile(
    r"\A[A-Za-z0-9][A-Za-z0-9_.-]{0,63}(?:/[A-Za-z0-9][A-Za-z0-9_.-]{0,63})*\Z"
)
_ASS_TIME_RE = re.compile(r"\A(\d+):(\d{2}):(\d{2})\.(\d{2})\Z")


def _err(message: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(message, code=code)


class _DictResult:
    def to_dict(self: Any) -> Mapping[str, Any]:
        def p(v: Any) -> Any:
            if hasattr(v, "to_dict"):
                return v.to_dict()
            return [p(x) for x in v] if isinstance(v, tuple) else v

        return {f.name: p(getattr(self, f.name)) for f in fields(self)}


@dataclass(frozen=True)
class VideoRenderOptions:
    """Optional overrides for chunked video export rendering."""

    preset_id: _vp.PresetId | str = "youtube_1080p"
    output_path: Path | str | None = None
    master_audio_path: Path | str | None = None
    cache_dir_rel: str = _DEFAULT_CACHE_DIR_REL
    allow_hevc_hardware: bool = False
    require_master_audio: bool = True


@dataclass(frozen=True)
class SocialClipRenderOptions:
    """Optional overrides for social clip rendering."""

    preset_id: _vp.PresetId | str = "social_vertical"
    burn_captions: bool = False
    highlight_active_word: bool = False
    write_sidecar: bool = True
    require_master_audio: bool = True
    allow_hevc_hardware: bool = False


@dataclass(frozen=True)
class VideoRenderResult(_DictResult):
    """Typed deliverable summary from chunked FFmpeg export and master audio mux."""

    preset_id: _vp.PresetId
    output_relpath: str
    total_chunks: int
    cache_hits: int
    chunks_rendered: int
    encoder_tier: str
    encoder_used: str
    plan_digest: str
    bytes_written: int
    duration_sec: float
    master_audio_muxed: bool


@dataclass(frozen=True)
class SocialClipRenderResult(_DictResult):
    """Typed deliverable summary for a rendered social clip and optional JSON sidecar."""

    clip_id: str
    preset_id: _vp.PresetId
    video_relpath: str
    sidecar_relpath: str | None
    captions_burned_in: bool
    encoder_used: str
    plan_digest: str
    bytes_written: int
    duration_sec: float
    master_audio_muxed: bool


def _default_runner(argv: Sequence[str]) -> None:
    process.run(argv, check=True, capture_output=True, timeout=_RUN_TIMEOUT_SEC)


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


def _validate_cache_dir_rel(cache_dir_rel: str) -> str:
    if (
        not isinstance(cache_dir_rel, str)
        or not _CACHE_DIR_RE.fullmatch(cache_dir_rel)
        or any(seg in {".", ".."} for seg in cache_dir_rel.split("/"))
    ):
        raise _err("cache_dir_rel must be a safe relative directory path.", "invalid_path")
    return cache_dir_rel


def _concat_line(chunk_path: Path) -> str:
    escaped = chunk_path.resolve().as_posix().replace("'", "'\\''")
    return f"file '{escaped}'\n"


def _parse_ass_timestamp(raw: str) -> float | None:
    m = _ASS_TIME_RE.fullmatch(raw.strip())
    if m is None:
        return None
    hrs, mins, secs, cs = (int(g) for g in m.groups())
    return hrs * 3600.0 + mins * 60.0 + secs + cs / 100.0


def _shift_ass_text(ass_text: str, *, start_sec: float, end_sec: float) -> str:
    """Filter, clamp, and shift ASS ``Dialogue:`` lines into ``[0.0, end_sec - start_sec]``."""
    out_lines: list[str] = []
    for line in ass_text.splitlines():
        if not line.startswith("Dialogue:"):
            out_lines.append(line)
            continue
        parts = line.split(",", 9)
        if len(parts) < 4:
            continue
        cue_s = _parse_ass_timestamp(parts[1])
        cue_e = _parse_ass_timestamp(parts[2])
        if cue_s is None or cue_e is None:
            continue
        clamped_s = max(cue_s, start_sec)
        clamped_e = min(cue_e, end_sec)
        if clamped_e <= clamped_s + 1e-6:
            continue
        parts[1] = format_ass_timestamp(max(0.0, clamped_s - start_sec))
        parts[2] = format_ass_timestamp(max(0.0, clamped_e - start_sec))
        out_lines.append(",".join(parts))
    return ("\n".join(out_lines) + "\n") if ass_text.endswith("\n") or out_lines else ""


def _resolve_social_clip_source(
    ws: ProjectWorkspace, start_sec: float, sources: Mapping[str, Path]
) -> Path:
    cams = {c.id: c for c in ws.project.timeline.cameras}
    for sh in sorted(ws.project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id)):
        if sh.start - 1e-9 <= start_sec < sh.end - 1e-9:
            cam = cams.get(sh.cam)
            if cam is not None and cam.media:
                return sources[cam.media[0].source_id]
    return next(iter(sources.values()))


def _sync_social_sidecar(
    base_sidecar: Mapping[str, Any],
    avail: _vp.PresetAvailability,
    *,
    burn_captions: bool,
) -> Mapping[str, Any]:
    tier: Literal["hw", "openh264"] = "hw" if avail.encoder_tier == "hw" else "openh264"
    enc_name = avail.encoder_name or ""
    codec: _vp.VideoCodec = "hevc" if enc_name.startswith("hevc_") else "h264"
    cand = _vo.EncoderCandidate(tier=tier, codec=codec, encoder_name=enc_name)
    out = dict(base_sidecar)
    out["encoder"] = cand.to_dict()
    out["captions_format"] = "burned_in" if burn_captions else "none"
    return out


def _resolve_camera_sources(ws: ProjectWorkspace, ws_root: Path) -> Mapping[str, Path]:
    sources: dict[str, Path] = {}
    for cam in ws.project.timeline.cameras:
        if not cam.media:
            raise _err(f"Camera {cam.id!r} has no media for render.", "missing_media")
        for media in cam.media:
            if media.source_id in sources:
                continue
            src = ws.project.source_by_id(media.source_id)
            if src is None:
                raise _err(f"Camera source {media.source_id!r} is missing.", "missing_media")
            resolved = _resolve_contained_path(ws_root, src.path, label=f"camera {cam.id}")
            if not resolved.is_file():
                raise _err(f"Camera {cam.id!r} source file is absent on disk.", "missing_media")
            sources[media.source_id] = resolved
    return sources


def _resolve_master_audio(
    ws: ProjectWorkspace,
    ws_root: Path,
    master_audio_path: Path | str | None,
    *,
    require_master_audio: bool,
) -> Path | None:
    if master_audio_path is not None:
        return _master_audio_file(ws.project, ws_root, master_audio_path, strict=True)
    resolved = _master_audio_file(ws.project, ws_root, None, strict=False)
    if resolved is None and require_master_audio:
        raise _err(
            "Master audio mix is absent on disk; render mix before video export.",
            "missing_media",
        )
    return resolved


def _run_ffmpeg_to_path(
    runner: Runner,
    argv_builder: Callable[[Path], tuple[str, ...]],
    temp: Path,
) -> tuple[int, str]:
    temp.unlink(missing_ok=True)
    argv = argv_builder(temp)
    digest = ffmpeg_args_digest(argv)
    try:
        runner(argv)
    except (process.CalledProcessError, process.TimeoutExpired, OSError) as exc:
        raise _err(f"Video render failed ({_failure_code(exc)}).", "video_render_failed") from exc
    size = _published_size(temp)
    if size <= 0:
        raise _err("Video render produced an empty output file.", "video_render_failed")
    return size, digest


def _run_ffmpeg_to_dest(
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


class VideoRenderService:
    """Lazy-FFmpeg video render service orchestrating chunk cache, captions, and master mux."""

    def __init__(
        self,
        *,
        ffmpeg_bin: str | None = None,
        probe: EncoderProbeInput = None,
        runner: Runner | None = None,
    ) -> None:
        if ffmpeg_bin is not None and (not isinstance(ffmpeg_bin, str) or not ffmpeg_bin.strip()):
            raise _err("ffmpeg_bin must be a non-empty command string or None.")
        if runner is not None and not callable(runner):
            raise _err("runner must be callable or None.")
        self._ffmpeg_bin = ffmpeg_bin
        self._probe_input = probe
        self._probe_cached: VideoEncoderProbe | None = None
        self._runner: Runner = runner if runner is not None else _default_runner
        self._engine: FFmpegEngine | None = None

    def _resolve_engine(self) -> FFmpegEngine:
        if self._engine is None:
            try:
                self._engine = FFmpegEngine(self._ffmpeg_bin)
            except FFmpegPairResolutionError:
                raise _err("ffmpeg is unavailable.", "ffmpeg_unavailable") from None
        return self._engine

    def _bin(self) -> str:
        if self._ffmpeg_bin is not None:
            return self._ffmpeg_bin
        return self._resolve_engine().ffmpeg

    def _probe(self) -> VideoEncoderProbe:
        if isinstance(self._probe_input, VideoEncoderProbe):
            return self._probe_input
        if self._probe_cached is None:
            if self._probe_input is not None:
                res = self._probe_input()
                if not isinstance(res, VideoEncoderProbe):
                    raise _err("probe callable must return VideoEncoderProbe.")
                self._probe_cached = res
            else:
                self._probe_cached = probe_video_encoder_tier(self._resolve_engine())
        return self._probe_cached

    def _availability(
        self, preset: _vp.VideoExportPreset, probe: VideoEncoderProbe, *, allow_hevc: bool
    ) -> _vp.PresetAvailability:
        avail = _vp.resolve_preset_availability(preset, probe, hevc_allowed=allow_hevc)
        if not avail.available:
            raise _err(
                avail.unavailable_reason or "Selected export preset is unavailable.",
                "no_encoder",
            )
        return avail

    def _validate_readiness(
        self,
        ws: ProjectWorkspace,
        opts: VideoRenderOptions,
        preset: _vp.VideoExportPreset,
        probe: VideoEncoderProbe,
    ) -> None:
        readiness = check_video_export_readiness(
            ws,
            preset_id=preset.id,
            probe=probe,
            master_audio_path=opts.master_audio_path,
        )
        if readiness.encoder_tier == "none":
            raise _err("No compatible video encoder available.", "no_encoder")
        if readiness.missing_media_count > 0:
            raise _err("Source video media file is missing on disk.", "missing_media")
        if readiness.unsynced_cameras > 0:
            raise _err("Active program camera angle is not yet time-synced.")

    def _cached_chunk_map(
        self, ws: ProjectWorkspace, opts: VideoRenderOptions, probe: VideoEncoderProbe
    ) -> Mapping[str, str]:
        ws_root = ws.path.parent.expanduser().resolve()
        cache_rel = _validate_cache_dir_rel(opts.cache_dir_rel)
        initial = plan_project_video_export(
            ws,
            preset_id=opts.preset_id,
            probe=probe,
            allow_hevc_hardware=opts.allow_hevc_hardware,
        )
        found: dict[str, str] = {}
        for entry in initial.render_plan.entries:
            rel = f"{cache_rel}/{entry.chunk_hash}.mp4"
            dest = _resolve_contained_path(ws_root, rel, label="chunk_path")
            if _published_size(dest) > 0:
                found[entry.chunk_hash] = rel
        return found

    def _render_missing_chunks(
        self,
        ws_root: Path,
        plan: ProjectChunkExportPlanResult,
        sources: Mapping[str, Path],
        probe: VideoEncoderProbe,
        opts: VideoRenderOptions,
    ) -> tuple[list[Path], int, int]:
        preset = _resolve_preset(opts.preset_id)
        avail = self._availability(preset, probe, allow_hevc=opts.allow_hevc_hardware)
        cache_rel = _validate_cache_dir_rel(opts.cache_dir_rel)
        chunk_paths: list[Path] = []
        cache_hits = 0
        chunks_rendered = 0
        for entry in plan.render_plan.entries:
            spec = plan.chunks[entry.index]
            cpath = _resolve_contained_path(
                ws_root, f"{cache_rel}/{entry.chunk_hash}.mp4", label="chunk_path"
            )
            if _published_size(cpath) > 0:
                cache_hits += 1
                chunk_paths.append(cpath)
                continue
            src_file = sources[spec.shot_spans[0].source_id]
            start_f = round(entry.start_sec * plan.fps.fps)
            chunk = _vp.ExportChunk(
                index=entry.index,
                start_frame=start_f,
                end_frame=start_f + entry.frame_count,
                frame_count=entry.frame_count,
                start_sec=entry.start_sec,
                end_sec=entry.end_sec,
                duration_sec=entry.end_sec - entry.start_sec,
                chunk_hash=entry.chunk_hash,
            )
            ro = ChunkRenderOptions(
                fps=plan.fps,
                allow_hevc_hardware=opts.allow_hevc_hardware,
                hevc_legal_cleared=opts.allow_hevc_hardware,
                ffmpeg_bin=self._bin(),
            )

            def _build_chunk_argv(
                temp: Path,
                *,
                s: Path = src_file,
                ch: _vp.ExportChunk = chunk,
                c_opts: ChunkRenderOptions = ro,
            ) -> tuple[str, ...]:
                return build_chunk_render_args(
                    s,
                    temp,
                    preset=preset,
                    availability=avail,
                    chunk=ch,
                    probe=probe,
                    options=c_opts,
                )

            _run_ffmpeg_to_dest(self._runner, _build_chunk_argv, cpath)
            chunks_rendered += 1
            chunk_paths.append(cpath)
        return chunk_paths, cache_hits, chunks_rendered

    def _mux_chunks_to_dest(
        self,
        chunk_paths: Sequence[Path],
        master_audio: Path | None,
        out_dest: Path,
        cache_dir: Path,
        *,
        shortest: bool = False,
        audio_window: tuple[float, float] | None = None,
    ) -> tuple[int, str, bool]:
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

        bin_cmd = self._bin()
        cache_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=".concat-",
            suffix=".txt",
            dir=cache_dir,
            delete=False,
        ) as tf:
            concat_path = Path(tf.name)
            for chunk_path in chunk_paths:
                tf.write(_concat_line(chunk_path))
        a_start, a_dur = audio_window if audio_window is not None else (None, None)
        try:
            size, digest = _run_ffmpeg_to_dest(
                self._runner,
                lambda temp: build_mux_master_args(
                    concat_path,
                    master_audio,
                    temp,
                    shortest=shortest,
                    ffmpeg_bin=bin_cmd,
                    audio_start_sec=a_start,
                    audio_duration_sec=a_dur,
                ),
                out_dest,
            )
            return size, digest, True
        finally:
            with contextlib.suppress(OSError):
                concat_path.unlink(missing_ok=True)

    def render_project_video(
        self,
        ws: ProjectWorkspace,
        options: VideoRenderOptions | None = None,
    ) -> VideoRenderResult:
        """Render missing 60s IDR chunks (reusing cached chunks) and mux with master audio."""
        if not isinstance(ws, ProjectWorkspace):
            raise _err("ws must be a ProjectWorkspace.")
        opts = options if options is not None else VideoRenderOptions()
        if not isinstance(opts, VideoRenderOptions):
            raise _err("options must be a VideoRenderOptions or None.")
        _require_video(ws)
        preset = _resolve_preset(opts.preset_id)
        ws_root = ws.path.parent.expanduser().resolve()
        out_dest = _resolve_contained_path(
            ws_root,
            f"{preset.id}.mp4" if opts.output_path is None else opts.output_path,
            sub_rel=Path("export"),
            label="output_path",
        )
        probe = self._probe()
        self._validate_readiness(ws, opts, preset, probe)
        master_audio = _resolve_master_audio(
            ws, ws_root, opts.master_audio_path, require_master_audio=opts.require_master_audio
        )
        sources = _resolve_camera_sources(ws, ws_root)
        cache_rel = _validate_cache_dir_rel(opts.cache_dir_rel)
        cached_map = self._cached_chunk_map(ws, opts, probe)
        plan = plan_project_video_export(
            ws,
            preset_id=preset.id,
            probe=probe,
            cached_chunk_hashes=cached_map,
            allow_hevc_hardware=opts.allow_hevc_hardware,
        )
        avail = self._availability(preset, probe, allow_hevc=opts.allow_hevc_hardware)
        chunk_paths, cache_hits, chunks_rendered = self._render_missing_chunks(
            ws_root, plan, sources, probe, opts
        )
        cache_dir = (ws_root / cache_rel).resolve()
        size, mux_digest, muxed = self._mux_chunks_to_dest(
            chunk_paths, master_audio, out_dest, cache_dir
        )
        combined = hashlib.sha256(
            f"{mux_digest}:{'|'.join(e.chunk_hash for e in plan.render_plan.entries)}".encode()
        ).hexdigest()
        rel_out = out_dest.relative_to(ws_root).as_posix()
        return VideoRenderResult(
            preset_id=preset.id,
            output_relpath=rel_out,
            total_chunks=len(plan.render_plan.entries),
            cache_hits=cache_hits,
            chunks_rendered=chunks_rendered,
            encoder_tier=avail.encoder_tier,
            encoder_used=avail.encoder_name or "",
            plan_digest=combined,
            bytes_written=size,
            duration_sec=plan.duration_sec,
            master_audio_muxed=muxed,
        )

    def _render_clip_with_optional_captions(
        self,
        ws: ProjectWorkspace,
        media_paths: tuple[Path, Path, Path | None],
        plan_ctx: tuple[
            _vp.VideoExportPreset,
            _vp.PresetAvailability,
            _vp.ExportChunk,
            _vp.FrameRate,
            VideoEncoderProbe,
        ],
        opts: SocialClipRenderOptions,
    ) -> tuple[int, str, bool]:
        src_file, out_dest, master_audio = media_paths
        preset, avail, chunk, fps, probe = plan_ctx
        out_dest.parent.mkdir(parents=True, exist_ok=True)
        ass_path: Path | None = None
        bin_cmd = self._bin()
        try:
            if opts.burn_captions:
                rendered = render_project_captions(
                    ws,
                    fmt="ass",
                    aspect=preset.aspect,
                    width=avail.effective_width,
                    height=avail.effective_height,
                    highlight_active_word=opts.highlight_active_word,
                )
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    prefix=".captions-",
                    suffix=".ass",
                    dir=out_dest.parent,
                    delete=False,
                ) as tf:
                    ass_path = Path(tf.name)
                    tf.write(
                        _shift_ass_text(
                            rendered.text,
                            start_sec=chunk.start_sec,
                            end_sec=chunk.end_sec,
                        )
                    )

            ro = ChunkRenderOptions(
                fps=fps,
                subtitles_ass_path=ass_path,
                allow_hevc_hardware=opts.allow_hevc_hardware,
                hevc_legal_cleared=opts.allow_hevc_hardware,
                ffmpeg_bin=bin_cmd,
            )
            with tempfile.NamedTemporaryFile(
                prefix=".clipchunk-", suffix=".mp4", dir=out_dest.parent, delete=False
            ) as cf:
                chunk_temp = Path(cf.name)
            try:
                _, clip_digest = _run_ffmpeg_to_path(
                    self._runner,
                    lambda t: build_chunk_render_args(
                        src_file,
                        t,
                        preset=preset,
                        availability=avail,
                        chunk=chunk,
                        probe=probe,
                        options=ro,
                    ),
                    chunk_temp,
                )
                size, mux_digest, muxed = self._mux_chunks_to_dest(
                    (chunk_temp,),
                    master_audio,
                    out_dest,
                    out_dest.parent,
                    shortest=True,
                    audio_window=(chunk.start_sec, chunk.duration_sec),
                )
            finally:
                with contextlib.suppress(OSError):
                    chunk_temp.unlink(missing_ok=True)
        finally:
            if ass_path is not None:
                with contextlib.suppress(OSError):
                    ass_path.unlink(missing_ok=True)
        digest = hashlib.sha256(f"{clip_digest}:{mux_digest}".encode()).hexdigest()
        return size, digest, muxed

    def render_project_social_clip(
        self,
        ws: ProjectWorkspace,
        *,
        clip_id: str,
        start_sec: float,
        end_sec: float,
        options: SocialClipRenderOptions | None = None,
    ) -> SocialClipRenderResult:
        """Render a social clip MP4 (with optional burned-in ASS captions) and JSON sidecar."""
        if not isinstance(ws, ProjectWorkspace):
            raise _err("ws must be a ProjectWorkspace.")
        opts = options if options is not None else SocialClipRenderOptions()
        if not isinstance(opts, SocialClipRenderOptions):
            raise _err("options must be a SocialClipRenderOptions or None.")
        if not isinstance(opts.burn_captions, bool):
            raise _err("burn_captions must be a bool.")
        if not isinstance(opts.allow_hevc_hardware, bool):
            raise _err("allow_hevc_hardware must be a bool.")

        clip_plan = plan_project_social_clip(
            ws,
            clip_id=clip_id,
            start_sec=start_sec,
            end_sec=end_sec,
            preset_id=opts.preset_id,
            write_sidecar=False,
        )
        ws_root = ws.path.parent.expanduser().resolve()
        sc_dest: Path | None = None
        if opts.write_sidecar:
            sc_dest = _resolve_contained_path(
                ws_root,
                f"{clip_plan.clip_id}.json",
                sub_rel=Path("export") / "clips",
                label="sidecar",
            )
        out_dest = _resolve_contained_path(ws_root, clip_plan.video_relpath, label="output_path")
        preset = _resolve_preset(clip_plan.preset_id)
        probe = self._probe()
        avail = self._availability(preset, probe, allow_hevc=opts.allow_hevc_hardware)
        sources = _resolve_camera_sources(ws, ws_root)
        clip_src = _resolve_social_clip_source(ws, clip_plan.start_sec, sources)
        master_audio = _resolve_master_audio(
            ws, ws_root, None, require_master_audio=opts.require_master_audio
        )
        fps = _program_fps(ws.project, preset)
        start_f = round(clip_plan.start_sec * fps.fps)
        nf = max(1, round(Fraction(str(clip_plan.duration_sec)) * fps.fraction))
        chunk = _vp.ExportChunk(
            index=0,
            start_frame=start_f,
            end_frame=start_f + nf,
            frame_count=nf,
            start_sec=clip_plan.start_sec,
            end_sec=clip_plan.end_sec,
            duration_sec=clip_plan.duration_sec,
            chunk_hash=str(clip_plan.plan.sidecar.get("subplan_hash", "0" * 64)),
        )
        size, final_digest, muxed = self._render_clip_with_optional_captions(
            ws, (clip_src, out_dest, master_audio), (preset, avail, chunk, fps, probe), opts
        )
        if sc_dest is not None:
            synced = _sync_social_sidecar(
                clip_plan.plan.sidecar, avail, burn_captions=opts.burn_captions
            )
            write_json_atomic(sc_dest, dict(synced))
        return SocialClipRenderResult(
            clip_id=clip_plan.clip_id,
            preset_id=clip_plan.preset_id,
            video_relpath=clip_plan.video_relpath,
            sidecar_relpath=clip_plan.sidecar_relpath if opts.write_sidecar else None,
            captions_burned_in=opts.burn_captions,
            encoder_used=avail.encoder_name or "",
            plan_digest=final_digest,
            bytes_written=size,
            duration_sec=clip_plan.duration_sec,
            master_audio_muxed=muxed,
        )


def render_project_video(
    ws: ProjectWorkspace,
    *,
    options: VideoRenderOptions | None = None,
    probe: EncoderProbeInput = None,
    runner: Runner | None = None,
    ffmpeg_bin: str | None = None,
) -> VideoRenderResult:
    """Render project video chunks (with cache reuse) and mux into final MP4 deliverable."""
    svc = VideoRenderService(ffmpeg_bin=ffmpeg_bin, probe=probe, runner=runner)
    return svc.render_project_video(ws, options=options)


def render_project_social_clip(
    ws: ProjectWorkspace,
    *,
    clip_id: str,
    start_sec: float,
    end_sec: float,
    options: SocialClipRenderOptions | None = None,
    probe: EncoderProbeInput = None,
    runner: Runner | None = None,
    ffmpeg_bin: str | None = None,
) -> SocialClipRenderResult:
    """Render a social clip MP4 (with optional burned-in ASS captions) and JSON sidecar."""
    svc = VideoRenderService(ffmpeg_bin=ffmpeg_bin, probe=probe, runner=runner)
    return svc.render_project_social_clip(
        ws, clip_id=clip_id, start_sec=start_sec, end_sec=end_sec, options=options
    )
