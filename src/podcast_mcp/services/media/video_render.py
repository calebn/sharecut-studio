"""FFmpeg chunked video render, cache reuse, social clip render, and master audio mux service (VID-11)."""

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any, TypeVar

from podcast_mcp.engines import video_export_orchestrator as _veo
from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe, probe_video_encoder_tier
from podcast_mcp.export.names import ExportFilesExistError
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_clip_range import AskedRange
from podcast_mcp.services.media._video_export_notes import (
    black_parts,
    black_warning,
    encoder_change,
)
from podcast_mcp.services.media._video_ffmpeg_run import disk_full_said_plainly
from podcast_mcp.services.media._video_master import (
    check_master,
    clip_edge_fade_sec,
    held_master,
)
from podcast_mcp.services.media._video_piece_cache import (
    PIECE_DIR_REL,
    drop_crashed_parts,
    drop_left_behind,
    piece_root,
    prune_pieces,
)
from podcast_mcp.services.media._video_render_captions import (
    chunk_caption_cache_key,
    chunk_lower_third_cache_key,
    lower_thirds_for_slices,
    render_burned_captions,
    resolve_project_lower_thirds,
    sync_social_sidecar,
)
from podcast_mcp.services.media._video_render_chunks import (
    RenderTarget,
    Runner,
    _default_runner,
    mux_chunks_to_dest,
)
from podcast_mcp.services.media._video_render_chunks import (
    _run_ffmpeg_to_path as _run_ffmpeg_to_path,
)
from podcast_mcp.services.media._video_render_fallback import (
    ChunkRenderContext,
    SocialClipAttemptContext,
    build_render_ladder,
    render_chunks_with_fallback,
    render_social_clip_with_fallback,
)
from podcast_mcp.services.media._video_render_overlays import (
    chunk_overlay_cache_key,
    overlays_for_slices,
    resolve_project_render_overlays,
)
from podcast_mcp.services.media._video_render_sources import (
    ResolvedSlice,
    chunk_file_cache_key,
    chunk_sync_cache_key,
    resolve_camera_sources,
    resolve_chunk_shot_slices,
    resolve_social_shot_slices,
    validate_cache_dir_rel,
)
from podcast_mcp.services.media._video_shown_camera import sync_refusal, unsynced_cameras_in
from podcast_mcp.services.media.video_export import (
    EncoderProbeInput,
    SocialVideoClipPlanResult,
    _program_fps,
    _require_video,
    _resolve_contained_path,
    _resolve_preset,
    check_video_export_readiness,
    plan_project_social_clip,
    plan_project_video_export,
    text_blocker,
)
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.atomic_render import render_atomic_new_all
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.export_marker import video_pieces_marker
from podcast_mcp.util.progress import (
    NullProgress,
    ProgressReporter,
    ProgressTask,
    raise_if_cancel_requested,
    resolve_progress_task,
)
from podcast_mcp.util.project_state import current_cancel_check, render_cancel_scope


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
    cache_dir_rel: str = PIECE_DIR_REL
    allow_hevc_hardware: bool = False
    require_master_audio: bool = True
    new_only: bool = False


@dataclass(frozen=True)
class SocialClipRenderOptions:
    """Optional overrides for social clip rendering."""

    preset_id: _vp.PresetId | str = "social_vertical"
    burn_captions: bool = False
    highlight_active_word: bool = False
    write_sidecar: bool = True
    require_master_audio: bool = True
    allow_hevc_hardware: bool = False
    master_audio_path: Path | str | None = None
    new_only: bool = False


_Rendered = TypeVar("_Rendered")


def _publish(out_dest: Path, new_only: bool, render: Callable[[Path], _Rendered]) -> _Rendered:
    """``render`` into ``out_dest``; with ``new_only``, never over a file that appeared."""
    if not new_only:
        return render(out_dest)
    made: list[_Rendered] = []
    try:
        render_atomic_new_all([out_dest], lambda temps: made.append(render(temps[0])))
    except FileExistsError as exc:
        raise ExportFilesExistError(
            f"Already in the export folder: {out_dest.name}.", code="export_files_exist"
        ) from exc
    return made[0]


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
    #: What to know about the file, such as parts where the picture is black.
    warnings: tuple[str, ...]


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
    #: What to know about the file, such as parts where the picture is black.
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class _ProgramRender:
    """A checked program render."""

    opts: VideoRenderOptions
    preset: _vp.VideoExportPreset
    out_dest: Path
    cache_dir: Path


@dataclass(frozen=True)
class _ClipRender:
    """A checked clip render; ``plan`` plans a range from the edit as it is when called."""

    opts: SocialClipRenderOptions
    plan: Callable[[Path | str | None, tuple[float, float]], SocialVideoClipPlanResult]


def _refuse_undrawn_clip_text(
    ws: ProjectWorkspace,
    probe: VideoEncoderProbe,
    opts: SocialClipRenderOptions,
    span: tuple[float, float],
) -> None:
    captions = "Burn captions" if opts.burn_captions else None
    blocker = text_blocker(ws.project, probe, captions=captions, span=span)
    if blocker is not None:
        raise _err(blocker, "no_text_drawing")


def _file_warnings(
    ws: ProjectWorkspace,
    span: tuple[float, float],
    planned: _veo.EncoderCandidate,
    encoder_used: str,
) -> tuple[str, ...]:
    notes = (black_warning(ws.project, *span), encoder_change(planned, encoder_used))
    return tuple(note for note in notes if note is not None)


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
            raise _err(_vp.NO_ENCODER, "no_encoder")
        if readiness.episode_blockers:
            code = "no_text_drawing"
            if readiness.unsynced_cameras > 0:
                code = "invalid_arguments"
            if readiness.missing_media_count > 0:
                code = "missing_media"
            raise _err(readiness.episode_blockers[0], code)

    def _entry_slices_and_key(
        self,
        ws: ProjectWorkspace,
        sources: Mapping[str, Path],
        timeline: SessionTimeline,
        spec: _veo.ExportChunkSpec,
        entry: _veo.IncrementalChunkEntry,
        target: RenderTarget,
    ) -> tuple[tuple[ResolvedSlice, ...], str]:
        canvas = (target.avail.effective_width, target.avail.effective_height, target.preset.aspect)
        slices = resolve_chunk_shot_slices(
            ws.project, sources, timeline, spec, entry, canvas=canvas
        )
        key = chunk_sync_cache_key(entry.chunk_hash, slices)
        key = chunk_file_cache_key(key, ws.project, slices)
        key = chunk_overlay_cache_key(
            key, overlays_for_slices(target.overlays, slices), piece_start_sec=spec.start_sec
        )
        key = chunk_lower_third_cache_key(
            key,
            lower_thirds_for_slices(target.lower_thirds, slices),
            target.colors,
            piece_start_sec=spec.start_sec,
        )
        return slices, chunk_caption_cache_key(key, target.captions_ass, slices)

    def check_project_video(
        self, ws: ProjectWorkspace, options: VideoRenderOptions | None = None
    ) -> _ProgramRender:
        """Refuse options or an episode that can't be rendered; else what to render and where."""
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
        cache_dir = (piece_root(ws_root) / validate_cache_dir_rel(opts.cache_dir_rel)).resolve()
        self._validate_readiness(ws, opts, preset, self._probe())
        fps = _program_fps(ws.project, preset)
        self._availability(preset, self._probe(), allow_hevc=opts.allow_hevc_hardware, fps=fps)
        check_master(ws, opts.master_audio_path, required=opts.require_master_audio)
        return _ProgramRender(opts, preset, out_dest, cache_dir)

    def render_project_video(
        self,
        ws: ProjectWorkspace,
        options: VideoRenderOptions | None = None,
        *,
        progress: ProgressReporter | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> VideoRenderResult:
        """Render missing 60s IDR chunks (reusing cached chunks) and mux with master audio."""
        cancel_cb = cancel_check if cancel_check is not None else current_cancel_check()
        choice = self.check_project_video(ws, options)
        opts = choice.opts
        raise_if_cancel_requested(cancel_cb, "Video render cancelled")
        drop_crashed_parts(ws.path.parent)
        with (
            disk_full_said_plainly(),
            render_cancel_scope(cancel_cb),
            video_pieces_marker(ws.path.parent),
            held_master(
                ws,
                opts.master_audio_path,
                choice.cache_dir,
                required=opts.require_master_audio,
                cancel_check=cancel_cb,
            ) as master_audio,
        ):
            # Mixing takes minutes and adopts an edit saved meanwhile, so check that one too.
            self._validate_readiness(ws, opts, choice.preset, self._probe())
            raise_if_cancel_requested(cancel_cb, "Video render cancelled")
            return self._render_and_mux(ws, choice, master_audio, progress, cancel_cb)

    def _render_and_mux(
        self,
        ws: ProjectWorkspace,
        choice: _ProgramRender,
        master_audio: Path | None,
        progress: ProgressReporter | None,
        cancel_cb: Callable[[], bool] | None,
    ) -> VideoRenderResult:
        opts, preset, out_dest = choice.opts, choice.preset, choice.out_dest
        probe = self._probe()
        ws_root = ws.path.parent.expanduser().resolve()
        cache_rel = validate_cache_dir_rel(opts.cache_dir_rel)
        sources = resolve_camera_sources(ws, ws_root)
        fps = _program_fps(ws.project, preset)
        avail = self._availability(preset, probe, allow_hevc=opts.allow_hevc_hardware, fps=fps)
        ladder = build_render_ladder(
            probe, preset, avail, allow_hevc_hardware=opts.allow_hevc_hardware
        )
        overlays = resolve_project_render_overlays(ws, ws_root, preset=preset, availability=avail)
        lower_thirds = resolve_project_lower_thirds(ws, preset=preset, availability=avail)
        target = RenderTarget(
            preset,
            avail,
            fps,
            probe,
            opts.allow_hevc_hardware,
            overlays,
            lower_thirds,
            ws.project.timeline.program.colors,
        )
        raise_if_cancel_requested(cancel_cb, "Video render cancelled")
        if ws.project.timeline.program.captions.enabled:
            captions = render_burned_captions(ws, preset, avail, lower_thirds=lower_thirds)
            target = replace(target, captions_ass=captions)
            raise_if_cancel_requested(cancel_cb, "Video render cancelled")
        plan = plan_project_video_export(
            ws,
            preset_id=preset.id,
            probe=probe,
            allow_hevc_hardware=opts.allow_hevc_hardware,
        )
        cache_dir = choice.cache_dir
        timeline = SessionTimeline(ws.project, frozen=True)
        with resolve_progress_task(
            "video_render",
            "Exporting the video",
            total=len(plan.chunks) + 1,
            progress=progress,
        ) as prog:
            ctx = ChunkRenderContext(
                piece_root(ws_root),
                cache_rel,
                timeline,
                self._bin(),
                self._runner,
                target,
                lambda tl, sp, en, tg: self._entry_slices_and_key(ws, sources, tl, sp, en, tg),
                self._availability,
                prog,
                cancel_cb,
            )
            run = render_chunks_with_fallback(plan.chunks, ladder, ctx)
            prog.set_phase("mux", "Joining the parts and adding the sound")
            raise_if_cancel_requested(cancel_cb, "Video render cancelled")
            size, mux_digest, muxed = _publish(
                out_dest,
                opts.new_only,
                lambda dest: mux_chunks_to_dest(
                    self._runner,
                    self._bin(),
                    run.chunk_paths,
                    master_audio,
                    dest,
                    cache_dir,
                    picture_sec=plan.chunks[-1].end_sec,
                ),
            )
            _veo.mark_mux_complete(run.job)
            with contextlib.suppress(OSError):
                prune_pieces(cache_dir, run.chunk_paths)
                drop_left_behind(ws_root)
            prog.advance(1, message="Video ready")
        chunk_hashes = "|".join(
            _veo.compute_chunk_subplan_hash(c, run.candidate) for c in plan.chunks
        )
        combined = hashlib.sha256(f"{mux_digest}:{chunk_hashes}".encode()).hexdigest()
        rel_out = out_dest.relative_to(ws_root).as_posix()
        return VideoRenderResult(
            preset_id=preset.id,
            output_relpath=rel_out,
            total_chunks=len(plan.chunks),
            cache_hits=len(run.job.cached_chunk_indices),
            chunks_rendered=len(run.job.rendered_chunk_indices),
            encoder_tier=run.target.avail.encoder_tier,
            encoder_used=run.target.avail.encoder_name or "",
            plan_digest=combined,
            bytes_written=size,
            duration_sec=plan.duration_sec,
            master_audio_muxed=muxed,
            warnings=_file_warnings(
                ws, (0.0, plan.duration_sec), ladder[0], run.candidate.encoder_name
            ),
        )

    def _social_clip_setup(
        self,
        ws: ProjectWorkspace,
        clip_plan: Any,
        opts: SocialClipRenderOptions,
    ) -> tuple[
        RenderTarget,
        tuple[ResolvedSlice, ...],
        tuple[_veo.EncoderCandidate, ...],
    ]:
        ws_root = ws.path.parent.expanduser().resolve()
        preset = _resolve_preset(clip_plan.preset_id)
        fps = _program_fps(ws.project, preset)
        probe = self._probe()
        avail = self._availability(preset, probe, allow_hevc=opts.allow_hevc_hardware, fps=fps)
        win = (clip_plan.start_sec, clip_plan.end_sec)
        sources = resolve_camera_sources(ws, ws_root, win)
        overlays = resolve_project_render_overlays(
            ws, ws_root, preset=preset, availability=avail, window=win
        )
        lower_thirds = resolve_project_lower_thirds(
            ws, preset=preset, availability=avail, window=win
        )
        slices = resolve_social_shot_slices(
            ws.project,
            sources,
            SessionTimeline(ws.project, frozen=True),
            clip_plan,
            fps,
            canvas=(avail.effective_width, avail.effective_height, preset.aspect),
        )
        target = RenderTarget(
            preset,
            avail,
            fps,
            probe,
            opts.allow_hevc_hardware,
            overlays,
            lower_thirds,
            ws.project.timeline.program.colors,
        )
        ladder = build_render_ladder(
            probe, preset, avail, allow_hevc_hardware=opts.allow_hevc_hardware
        )
        return target, slices, ladder

    def check_project_social_clip(
        self,
        ws: ProjectWorkspace,
        clip_id: str,
        start_sec: float,
        end_sec: float,
        options: SocialClipRenderOptions | None = None,
    ) -> _ClipRender:
        """Refuse a clip that can't be rendered; else how to plan it."""
        if not isinstance(ws, ProjectWorkspace):
            raise _err("ws must be a ProjectWorkspace.")
        opts = options if options is not None else SocialClipRenderOptions()
        if not isinstance(opts, SocialClipRenderOptions):
            raise _err("options must be a SocialClipRenderOptions or None.")
        if not isinstance(opts.burn_captions, bool):
            raise _err("burn_captions must be a bool.")
        if not isinstance(opts.allow_hevc_hardware, bool):
            raise _err("allow_hevc_hardware must be a bool.")

        def plan(
            master_audio_path: Path | str | None, span: tuple[float, float]
        ) -> SocialVideoClipPlanResult:
            return plan_project_social_clip(
                ws,
                clip_id=clip_id,
                start_sec=span[0],
                end_sec=span[1],
                preset_id=opts.preset_id,
                probe=self._probe,
                allow_hevc_hardware=opts.allow_hevc_hardware,
                master_audio_path=master_audio_path,
                name_master=opts.write_sidecar,
            )

        planned = plan(opts.master_audio_path, (start_sec, end_sec))
        self._refuse_clip_picture(ws, opts, (planned.start_sec, planned.end_sec))
        check_master(ws, opts.master_audio_path, required=opts.require_master_audio)
        return _ClipRender(opts, plan)

    def _refuse_clip_picture(
        self, ws: ProjectWorkspace, opts: SocialClipRenderOptions, span: tuple[float, float]
    ) -> None:
        """Refuse a range whose picture or text can't be made in the edit that ``ws`` has now."""
        ws_root = ws.path.parent.expanduser().resolve()
        resolve_camera_sources(ws, ws_root, span, to_fetch=True)
        refusal = sync_refusal(ws.project, unsynced_cameras_in(ws.project, *span))
        if refusal is not None:
            raise _err(refusal)
        if black_parts(ws.project, *span) == [span]:
            raise _err("No synced camera recorded this part of the episode.", "missing_media")
        _refuse_undrawn_clip_text(ws, self._probe(), opts, span)

    def render_project_social_clip(
        self,
        ws: ProjectWorkspace,
        *,
        clip_id: str,
        start_sec: float,
        end_sec: float,
        options: SocialClipRenderOptions | None = None,
        asked: AskedRange | None = None,
        progress: ProgressReporter | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> SocialClipRenderResult:
        """Render a social clip MP4 (with optional burned-in ASS captions) and JSON sidecar.

        ``asked`` is the range in the edit it was asked for in, by default the one ``ws`` has. It
        is rendered, and refused, where it is in the edit that ``ws`` has by then.
        """
        if isinstance(ws, ProjectWorkspace):
            asked = asked or AskedRange.of(ws.project, clip_id, start_sec, end_sec)
            start_sec, end_sec = asked.now(ws.project)
        choice = self.check_project_social_clip(ws, clip_id, start_sec, end_sec, options)
        opts = choice.opts
        cancel_cb = cancel_check if cancel_check is not None else current_cancel_check()
        drop_crashed_parts(ws.path.parent)
        with (
            disk_full_said_plainly(),
            render_cancel_scope(cancel_cb),
            video_pieces_marker(ws.path.parent),
            held_master(
                ws,
                opts.master_audio_path,
                piece_root(ws.path.parent) / PIECE_DIR_REL,
                required=opts.require_master_audio,
                cancel_check=cancel_cb,
            ) as master_audio,
        ):
            # Mixing adopts an edit saved meanwhile: find the clip in it, and check that one too.
            span = asked.now(ws.project) if asked else (start_sec, end_sec)
            plan = choice.plan(master_audio, span)
            span = (plan.start_sec, plan.end_sec)
            self._refuse_clip_picture(ws, opts, span)
            with resolve_progress_task(
                "video_social_clip_render", "Exporting the clip", total=2, progress=progress
            ) as prog:
                done, planned = self._render_clip(ws, (opts, plan), master_audio, prog, cancel_cb)
            return replace(done, warnings=_file_warnings(ws, span, planned, done.encoder_used))

    def render_clip_with_mix(
        self,
        ws: ProjectWorkspace,
        clip_id: str,
        span: tuple[float, float],
        options: SocialClipRenderOptions,
        master_audio: Path | None,
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> tuple[SocialClipRenderResult, _veo.EncoderCandidate]:
        """Render one of several clips from the mix they share, and name the encoder it was
        planned with. The caller holds the mix, shows the progress and adds the warnings."""
        choice = self.check_project_social_clip(ws, clip_id, *span, options)
        silent = ProgressTask("video_social_clip_render", "", total=2, reporter=NullProgress())
        clip = (options, choice.plan(master_audio, span))
        return self._render_clip(ws, clip, master_audio, silent, cancel_check)

    def _render_clip(
        self,
        ws: ProjectWorkspace,
        choice: tuple[SocialClipRenderOptions, SocialVideoClipPlanResult],
        master_audio: Path | None,
        prog: ProgressTask,
        cancel_cb: Callable[[], bool] | None,
    ) -> tuple[SocialClipRenderResult, _veo.EncoderCandidate]:
        opts, clip_plan = choice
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
        target, slices, ladder = self._social_clip_setup(ws, clip_plan, opts)
        if opts.burn_captions:
            captions = render_burned_captions(
                ws,
                target.preset,
                target.avail,
                lower_thirds=target.lower_thirds,
                highlight_active_word=opts.highlight_active_word,
                window=(clip_plan.start_sec, clip_plan.end_sec),
            )
            target = replace(target, captions_ass=captions)
        ctx = SocialClipAttemptContext(
            self._bin(),
            self._runner,
            slices,
            target,
            out_dest,
            master_audio,
            (clip_plan.start_sec, clip_plan.duration_sec),
            clip_edge_fade_sec(ws),
            self._availability,
            prog,
            cancel_cb,
        )
        size, final_digest, muxed, win_target = _publish(
            out_dest,
            opts.new_only,
            lambda dest: render_social_clip_with_fallback(ladder, replace(ctx, out_dest=dest)),
        )
        win_avail = win_target.avail
        if sc_dest is not None:
            synced = sync_social_sidecar(
                clip_plan.plan.sidecar, win_avail, burn_captions=opts.burn_captions
            )
            write_json_atomic(sc_dest, dict(synced))
        done = SocialClipRenderResult(
            clip_id=clip_plan.clip_id,
            preset_id=clip_plan.preset_id,
            video_relpath=clip_plan.video_relpath,
            sidecar_relpath=clip_plan.sidecar_relpath if opts.write_sidecar else None,
            captions_burned_in=opts.burn_captions,
            encoder_used=win_avail.encoder_name or "",
            plan_digest=final_digest,
            bytes_written=size,
            duration_sec=clip_plan.duration_sec,
            master_audio_muxed=muxed,
            warnings=(),
        )
        return done, ladder[0]


def render_project_video(
    ws: ProjectWorkspace,
    *,
    options: VideoRenderOptions | None = None,
    probe: EncoderProbeInput = None,
    runner: Runner | None = None,
    ffmpeg_bin: str | None = None,
    progress: ProgressReporter | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> VideoRenderResult:
    """Render project video chunks (with cache reuse) and mux into final MP4 deliverable."""
    svc = VideoRenderService(ffmpeg_bin=ffmpeg_bin, probe=probe, runner=runner)
    return svc.render_project_video(
        ws, options=options, progress=progress, cancel_check=cancel_check
    )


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
    progress: ProgressReporter | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> SocialClipRenderResult:
    """Render a social clip MP4 (with optional burned-in ASS captions) and JSON sidecar."""
    svc = VideoRenderService(ffmpeg_bin=ffmpeg_bin, probe=probe, runner=runner)
    return svc.render_project_social_clip(
        ws,
        clip_id=clip_id,
        start_sec=start_sec,
        end_sec=end_sec,
        options=options,
        progress=progress,
        cancel_check=cancel_check,
    )
