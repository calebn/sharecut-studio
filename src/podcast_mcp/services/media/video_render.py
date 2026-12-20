"""FFmpeg chunked video render, cache reuse, social clip render, and master audio mux service (VID-11)."""

from __future__ import annotations

import contextlib
import hashlib
import stat
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

from podcast_mcp.engines import video_export_orchestrator as _veo
from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines import video_overlays as _vo
from podcast_mcp.engines.ffmpeg import FFmpegEngine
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
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe, probe_video_encoder_tier
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_render_captions import (
    ResolvedLowerThird,
    chunk_lower_third_cache_key,
    lower_thirds_for_slices,
    render_clip_ass_text,
    resolve_project_lower_thirds,
    sync_social_sidecar,
    write_chunk_ass_text,
)
from podcast_mcp.services.media._video_render_overlays import (
    ResolvedRenderOverlay,
    chunk_overlay_cache_key,
    chunk_overlay_inputs,
    overlays_for_slices,
    resolve_project_render_overlays,
)
from podcast_mcp.services.media._video_render_sources import (
    ResolvedSlice,
    chunk_sync_cache_key,
    concat_line,
    resolve_camera_sources,
    resolve_chunk_shot_slices,
    resolve_master_audio,
    resolve_social_shot_slices,
    validate_cache_dir_rel,
)
from podcast_mcp.services.media.video_export import (
    _DEFAULT_CACHE_DIR_REL,
    EncoderProbeInput,
    ProjectChunkExportPlanResult,
    _program_fps,
    _require_video,
    _resolve_contained_path,
    _resolve_preset,
    check_video_export_readiness,
    plan_project_social_clip,
    plan_project_video_export,
)
from podcast_mcp.util import process
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.atomic_json import copy_file_atomic, write_json_atomic
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError

Runner = Callable[[Sequence[str]], None]

_RUN_TIMEOUT_SEC = 900.0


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
    brand_template: _vo.BrandTemplate | None = None


@dataclass(frozen=True)
class SocialClipRenderOptions:
    """Optional overrides for social clip rendering."""

    preset_id: _vp.PresetId | str = "social_vertical"
    burn_captions: bool = False
    highlight_active_word: bool = False
    write_sidecar: bool = True
    require_master_audio: bool = True
    allow_hevc_hardware: bool = False
    brand_template: _vo.BrandTemplate | None = None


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


@dataclass(frozen=True)
class _RenderTarget:
    preset: _vp.VideoExportPreset
    avail: _vp.PresetAvailability
    fps: _vp.FrameRate
    probe: VideoEncoderProbe
    allow_hevc: bool
    overlays: tuple[ResolvedRenderOverlay, ...] = ()
    lower_thirds: tuple[ResolvedLowerThird, ...] = ()
    brand_template: _vo.BrandTemplate | None = None

    def chunk_ass_cb(
        self, dest_dir: Path, base_ass: str | None = None
    ) -> Callable[[_vp.ExportChunk], Path | None] | None:
        if base_ass is None and not self.lower_thirds:
            return None
        geom = (self.avail.effective_width, self.avail.effective_height, self.preset.aspect)
        return lambda ch: write_chunk_ass_text(
            base_ass, self.lower_thirds, self.brand_template, ch, dest_dir=dest_dir, geometry=geom
        )


def _validate_brand_template(tpl: _vo.BrandTemplate | None) -> _vo.BrandTemplate | None:
    if tpl is not None and not isinstance(tpl, _vo.BrandTemplate):
        raise _err("brand_template must be a BrandTemplate or None.")
    return tpl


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
        self,
        preset: _vp.VideoExportPreset,
        probe: VideoEncoderProbe,
        *,
        allow_hevc: bool,
        fps: _vp.FrameRate | None = None,
    ) -> _vp.PresetAvailability:
        avail = _vp.resolve_preset_availability(preset, probe, fps=fps, hevc_allowed=allow_hevc)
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

    def _entry_slices_and_key(
        self,
        ws: ProjectWorkspace,
        sources: Mapping[str, Path],
        timeline: SessionTimeline,
        spec: _veo.ExportChunkSpec,
        entry: _veo.IncrementalChunkEntry,
        target: _RenderTarget,
    ) -> tuple[tuple[ResolvedSlice, ...], str]:
        canvas = (target.avail.effective_width, target.avail.effective_height, target.preset.aspect)
        slices = resolve_chunk_shot_slices(
            ws.project, sources, timeline, spec, entry, canvas=canvas
        )
        key = chunk_sync_cache_key(entry.chunk_hash, slices)
        key = chunk_overlay_cache_key(key, overlays_for_slices(target.overlays, slices))
        return slices, chunk_lower_third_cache_key(
            key, lower_thirds_for_slices(target.lower_thirds, slices), target.brand_template
        )

    def _cached_chunk_map(
        self,
        ws: ProjectWorkspace,
        sources: Mapping[str, Path],
        opts: VideoRenderOptions,
        target: _RenderTarget,
    ) -> Mapping[str, str]:
        ws_root = ws.path.parent.expanduser().resolve()
        cache_rel = validate_cache_dir_rel(opts.cache_dir_rel)
        initial = plan_project_video_export(
            ws,
            preset_id=opts.preset_id,
            probe=target.probe,
            allow_hevc_hardware=opts.allow_hevc_hardware,
        )
        timeline = SessionTimeline(ws.project)
        found: dict[str, str] = {}
        for entry in initial.render_plan.entries:
            _, key = self._entry_slices_and_key(
                ws, sources, timeline, initial.chunks[entry.index], entry, target
            )
            rel = f"{cache_rel}/{key}.mp4"
            if _published_size(_resolve_contained_path(ws_root, rel, label="chunk_path")) > 0:
                found[entry.chunk_hash] = rel
        return found

    def _render_single_slice(
        self,
        sl: ResolvedSlice,
        target: _RenderTarget,
        dest: Path,
        *,
        ass_cb: Callable[[_vp.ExportChunk], Path | None] | None = None,
    ) -> tuple[int, str]:
        ass_path: Path | None = None
        try:
            if ass_cb is not None:
                ass_path = ass_cb(sl.chunk)
            ro = ChunkRenderOptions(
                fps=target.fps,
                source_start_sec=sl.source_start_sec,
                source_mode=sl.source_mode,
                subtitles_ass_path=ass_path,
                overlays=chunk_overlay_inputs(target.overlays, sl.chunk),
                allow_hevc_hardware=target.allow_hevc,
                hevc_legal_cleared=target.allow_hevc,
                ffmpeg_bin=self._bin(),
            )

            def _build_args(dest_path: Path) -> tuple[str, ...]:
                if sl.tiles:
                    tile_inputs = tuple(
                        CompositeTileInput(
                            camera_id=t.camera_id,
                            source_path=None if t.source_mode == "slate" else t.src_file,
                            source_start_sec=t.source_start_sec,
                            source_mode=t.source_mode,
                            crop=t.crop,
                            source_dims=t.source_dims,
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

            return _run_ffmpeg_to_dest(self._runner, _build_args, dest)
        finally:
            if ass_path is not None:
                with contextlib.suppress(OSError):
                    ass_path.unlink(missing_ok=True)

    def _render_slices_to_dest(
        self,
        slices: Sequence[ResolvedSlice],
        target: _RenderTarget,
        dest: Path,
        *,
        ass_cb: Callable[[_vp.ExportChunk], Path | None] | None = None,
    ) -> tuple[int, str]:
        if len(slices) == 1:
            return self._render_single_slice(slices[0], target, dest, ass_cb=ass_cb)
        dest.parent.mkdir(parents=True, exist_ok=True)
        bin_cmd = self._bin()
        sub_paths: list[Path] = []
        concat_path: Path | None = None
        try:
            for idx, sl in enumerate(slices):
                with tempfile.NamedTemporaryFile(
                    prefix=f".sub-{idx}-", suffix=".mp4", dir=dest.parent, delete=False
                ) as sf:
                    sub_p = Path(sf.name)
                sub_paths.append(sub_p)
                self._render_single_slice(sl, target, sub_p, ass_cb=ass_cb)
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
            return _run_ffmpeg_to_dest(
                self._runner,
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

    def _render_missing_chunks(
        self,
        ws: ProjectWorkspace,
        plan: ProjectChunkExportPlanResult,
        sources: Mapping[str, Path],
        opts: VideoRenderOptions,
        target: _RenderTarget,
    ) -> tuple[list[Path], int, int]:
        ws_root = ws.path.parent.expanduser().resolve()
        cache_rel = validate_cache_dir_rel(opts.cache_dir_rel)
        ass_cb = target.chunk_ass_cb((ws_root / cache_rel).resolve())
        timeline = SessionTimeline(ws.project)
        chunk_paths: list[Path] = []
        cache_hits = 0
        chunks_rendered = 0
        for entry in plan.render_plan.entries:
            slices, key = self._entry_slices_and_key(
                ws, sources, timeline, plan.chunks[entry.index], entry, target
            )
            cpath = _resolve_contained_path(ws_root, f"{cache_rel}/{key}.mp4", label="chunk_path")
            if _published_size(cpath) > 0:
                cache_hits += 1
                chunk_paths.append(cpath)
                continue
            self._render_slices_to_dest(slices, target, cpath, ass_cb=ass_cb)
            chunks_rendered += 1
            chunk_paths.append(cpath)
        return chunk_paths, cache_hits, chunks_rendered

    def _mux_chunks_to_dest(
        self,
        chunk_paths: Sequence[Path],
        master_audio: Path | None,
        out_dest: Path,
        concat_dir: Path,
        *,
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
        a_start, a_dur = audio_window if audio_window is not None else (None, None)
        try:
            size, digest = _run_ffmpeg_to_dest(
                self._runner,
                lambda temp: build_mux_master_args(
                    concat_path,
                    master_audio,
                    temp,
                    shortest=audio_window is not None,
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
        tpl = _validate_brand_template(opts.brand_template)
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
        master_audio = resolve_master_audio(
            ws, ws_root, opts.master_audio_path, require_master_audio=opts.require_master_audio
        )
        sources = resolve_camera_sources(ws, ws_root)
        fps = _program_fps(ws.project, preset)
        avail = self._availability(preset, probe, allow_hevc=opts.allow_hevc_hardware, fps=fps)
        overlays = resolve_project_render_overlays(ws, ws_root, preset=preset, availability=avail)
        lower_thirds = resolve_project_lower_thirds(ws, preset=preset, availability=avail)
        target = _RenderTarget(
            preset, avail, fps, probe, opts.allow_hevc_hardware, overlays, lower_thirds, tpl
        )
        cache_rel = validate_cache_dir_rel(opts.cache_dir_rel)
        cached_map = self._cached_chunk_map(ws, sources, opts, target)
        plan = plan_project_video_export(
            ws,
            preset_id=preset.id,
            probe=probe,
            cached_chunk_hashes=cached_map,
            allow_hevc_hardware=opts.allow_hevc_hardware,
        )
        chunk_paths, cache_hits, chunks_rendered = self._render_missing_chunks(
            ws, plan, sources, opts, target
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
        slices: Sequence[ResolvedSlice],
        target: _RenderTarget,
        out_media: tuple[Path, Path | None, tuple[float, float]],
        opts: SocialClipRenderOptions,
    ) -> tuple[int, str, bool]:
        out_dest, master_audio, audio_window = out_media
        out_dest.parent.mkdir(parents=True, exist_ok=True)
        base_ass: str | None = (
            render_clip_ass_text(
                ws,
                target.preset,
                target.avail,
                highlight_active_word=opts.highlight_active_word,
            )
            if opts.burn_captions
            else None
        )
        ass_cb = target.chunk_ass_cb(out_dest.parent, base_ass)
        with tempfile.NamedTemporaryFile(
            prefix=".clipchunk-", suffix=".mp4", dir=out_dest.parent, delete=False
        ) as cf:
            chunk_temp = Path(cf.name)
        try:
            _, clip_digest = self._render_slices_to_dest(slices, target, chunk_temp, ass_cb=ass_cb)
            size, mux_digest, muxed = self._mux_chunks_to_dest(
                (chunk_temp,),
                master_audio,
                out_dest,
                out_dest.parent,
                audio_window=audio_window,
            )
        finally:
            with contextlib.suppress(OSError):
                chunk_temp.unlink(missing_ok=True)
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
        tpl = _validate_brand_template(opts.brand_template)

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
        fps = _program_fps(ws.project, preset)
        probe = self._probe()
        avail = self._availability(preset, probe, allow_hevc=opts.allow_hevc_hardware, fps=fps)
        sources = resolve_camera_sources(ws, ws_root)
        overlays = resolve_project_render_overlays(
            ws,
            ws_root,
            preset=preset,
            availability=avail,
            window=(clip_plan.start_sec, clip_plan.end_sec),
        )
        lower_thirds = resolve_project_lower_thirds(
            ws,
            preset=preset,
            availability=avail,
            window=(clip_plan.start_sec, clip_plan.end_sec),
        )
        timeline = SessionTimeline(ws.project)
        slices = resolve_social_shot_slices(
            ws.project,
            sources,
            timeline,
            clip_plan,
            fps,
            canvas=(avail.effective_width, avail.effective_height, preset.aspect),
        )
        master_audio = resolve_master_audio(
            ws, ws_root, None, require_master_audio=opts.require_master_audio
        )
        target = _RenderTarget(
            preset,
            avail,
            fps,
            probe,
            opts.allow_hevc_hardware,
            overlays,
            lower_thirds,
            tpl,
        )
        size, final_digest, muxed = self._render_clip_with_optional_captions(
            ws,
            slices,
            target,
            (out_dest, master_audio, (clip_plan.start_sec, clip_plan.duration_sec)),
            opts,
        )
        if sc_dest is not None:
            synced = sync_social_sidecar(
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
