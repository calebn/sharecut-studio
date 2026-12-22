"""Mid-export encoder tier fallback and uniform-chunk orchestration helpers (VID-11)."""

from __future__ import annotations

import contextlib
import hashlib
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from podcast_mcp.engines import video_export_orchestrator as _veo
from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_piece_cache import mark_used
from podcast_mcp.services.media._video_render_captions import render_clip_ass_text
from podcast_mcp.services.media._video_render_chunks import (
    RenderTarget,
    Runner,
    _published_size,
    mux_chunks_to_dest,
    render_slices_to_dest,
)
from podcast_mcp.services.media._video_render_sources import (
    ResolvedSlice,
    validate_cache_dir_rel,
)
from podcast_mcp.services.media.video_export import _resolve_contained_path
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import ProgressTask, raise_if_cancel_requested

AvailabilityFn = Callable[..., _vp.PresetAvailability]
EntryKeyFn = Callable[
    [SessionTimeline, _veo.ExportChunkSpec, _veo.IncrementalChunkEntry, RenderTarget],
    tuple[tuple[ResolvedSlice, ...], str],
]


@dataclass(frozen=True)
class ChunkFallbackRun:
    """Resolved uniform chunk set and winning encoder tier after any fallback."""

    job: _veo.VideoExportJobState
    target: RenderTarget
    candidate: _veo.EncoderCandidate
    chunk_paths: tuple[Path, ...]


@dataclass(frozen=True)
class _TierCacheIndex:
    target: RenderTarget
    candidate: _veo.EncoderCandidate
    slices_by_idx: Mapping[int, tuple[ResolvedSlice, ...]]
    rel_by_idx: Mapping[int, str]
    cached_artifacts: Mapping[str, str]


@dataclass(frozen=True)
class ChunkRenderContext:
    """Invariant workspace, timeline, and progress collaborators for chunked export."""

    ws_root: Path
    cache_rel: str
    timeline: SessionTimeline
    bin_cmd: str
    runner: Runner
    base_target: RenderTarget
    entry_key_fn: EntryKeyFn
    availability_fn: AvailabilityFn
    prog: ProgressTask
    cancel_check: Callable[[], bool] | None


@dataclass(frozen=True)
class SocialClipAttemptContext:
    """Collaborators and bounds needed to attempt a social clip across encoder tiers."""

    bin_cmd: str
    runner: Runner
    slices: Sequence[ResolvedSlice]
    base_target: RenderTarget
    base_ass: str | None
    out_dest: Path
    master_audio: Path | None
    audio_window: tuple[float, float]
    availability_fn: AvailabilityFn
    prog: ProgressTask
    cancel_check: Callable[[], bool] | None


def build_render_ladder(
    probe: VideoEncoderProbe,
    preset: _vp.VideoExportPreset,
    avail: _vp.PresetAvailability,
    *,
    allow_hevc_hardware: bool,
) -> tuple[_veo.EncoderCandidate, ...]:
    """Build the legal encoder fallback ladder anchored at *preset.codec*."""
    # Anchor on preset.codec so H.264 presets start on H.264 even when allow_hevc_hardware is True.
    ladder = _veo.build_legal_encoder_ladder(
        probe,
        preferred_codec=preset.codec,
        allow_hevc_hardware=allow_hevc_hardware,
        hevc_legal_cleared=allow_hevc_hardware,
        width=avail.effective_width,
        height=avail.effective_height,
    )
    if not ladder:
        raise CodedValueError(
            "No compatible legal video encoder is available for this preset.",
            code="no_encoder",
        )
    return ladder


def target_for_candidate(
    cand: _veo.EncoderCandidate,
    base_target: RenderTarget,
    availability_fn: AvailabilityFn,
) -> RenderTarget:
    """Derive a RenderTarget scoped strictly to *cand*."""
    eff_preset = replace(base_target.preset, codec=cand.codec)
    eff_probe = replace(base_target.probe, tier=cand.tier, encoder=cand.encoder_name)
    eff_allow_hevc = base_target.allow_hevc and cand.codec == "hevc"
    eff_avail = availability_fn(
        eff_preset, eff_probe, allow_hevc=eff_allow_hevc, fps=base_target.fps
    )
    return RenderTarget(
        eff_preset,
        eff_avail,
        base_target.fps,
        eff_probe,
        eff_allow_hevc,
        base_target.overlays,
        base_target.lower_thirds,
        base_target.brand_template,
    )


def _index_tier_cache(
    base_chunks: Sequence[_veo.ExportChunkSpec],
    cand: _veo.EncoderCandidate,
    ctx: ChunkRenderContext,
) -> _TierCacheIndex:
    target = (
        ctx.base_target
        if (
            cand.tier == ctx.base_target.avail.encoder_tier
            and cand.encoder_name == ctx.base_target.avail.encoder_name
            and cand.codec == ctx.base_target.preset.codec
        )
        else target_for_candidate(cand, ctx.base_target, ctx.availability_fn)
    )
    slices_by_idx: dict[int, tuple[ResolvedSlice, ...]] = {}
    rel_by_idx: dict[int, str] = {}
    cached: dict[str, str] = {}
    for spec in base_chunks:
        subhash = _veo.compute_chunk_subplan_hash(spec, cand)
        entry = _veo.IncrementalChunkEntry(
            index=spec.index,
            start_sec=spec.start_sec,
            end_sec=spec.end_sec,
            frame_count=spec.frame_count,
            chunk_hash=subhash,
            cache_hit=False,
            artifact_relpath=f"{ctx.cache_rel}/{subhash}.mp4",
        )
        slices, full_key = ctx.entry_key_fn(ctx.timeline, spec, entry, target)
        rel = f"{ctx.cache_rel}/{full_key}.mp4"
        cpath = _resolve_contained_path(ctx.ws_root, rel, label="chunk_path")
        slices_by_idx[spec.index] = slices
        rel_by_idx[spec.index] = rel
        if _published_size(cpath) > 0:
            mark_used(cpath)
            cached[subhash] = rel
    return _TierCacheIndex(target, cand, slices_by_idx, rel_by_idx, cached)


def _advance_chunk_step(
    prog: ProgressTask,
    done_count: int,
    pos: int,
    *,
    detail: str,
    advance_label: str,
) -> int:
    prog.set_phase("render_chunks", detail)
    if pos > done_count:
        prog.advance(1, message=advance_label)
        return pos
    return done_count


def _next_fitting_candidate_idx(
    job: _veo.VideoExportJobState,
) -> int | None:
    ti = job.active_tier_index
    px = job.chunks[0].width * job.chunks[0].height
    for i in range(ti + 1, len(job.encoder_ladder)):
        cand = job.encoder_ladder[i]
        if cand.max_pixels is None or px <= cand.max_pixels:
            return i
    return None


def render_chunks_with_fallback(
    base_chunks: Sequence[_veo.ExportChunkSpec],
    ladder: Sequence[_veo.EncoderCandidate],
    ctx: ChunkRenderContext,
) -> ChunkFallbackRun:
    """Render/reuse chunks under *ladder*, stepping down uniformly on render failure."""
    cache_rel = validate_cache_dir_rel(ctx.cache_rel)
    ass_dir = (ctx.ws_root / cache_rel).resolve()
    tier_idx = _index_tier_cache(base_chunks, ladder[0], ctx)
    job = _veo.create_export_job(
        "video_render",
        base_chunks,
        ladder,
        cached_artifacts=tier_idx.cached_artifacts,
        cache_dir_rel=cache_rel,
    )
    total = len(base_chunks)
    done_prog = 0
    while True:
        ass_cb = tier_idx.target.chunk_ass_cb(ass_dir)
        fallback_tag = (
            "" if job.active_tier_index == 0 else f"Fallback ({tier_idx.candidate.encoder_name}): "
        )
        restarted = False
        for idx in range(total):
            pos = idx + 1
            raise_if_cancel_requested(ctx.cancel_check, "Video render cancelled")
            if idx in job.cached_chunk_indices:
                msg = f"{fallback_tag}Reused cached chunk {pos} of {total}"
                done_prog = _advance_chunk_step(
                    ctx.prog, done_prog, pos, detail=msg, advance_label=msg
                )
                continue
            if idx not in job.pending_chunk_indices:
                continue
            rel = tier_idx.rel_by_idx[idx]
            cpath = _resolve_contained_path(ctx.ws_root, rel, label="chunk_path")
            ctx.prog.set_phase("render_chunks", f"{fallback_tag}Rendering chunk {pos} of {total}")
            try:
                render_slices_to_dest(
                    ctx.runner,
                    ctx.bin_cmd,
                    tier_idx.slices_by_idx[idx],
                    tier_idx.target,
                    cpath,
                    ass_cb=ass_cb,
                    cancel_check=ctx.cancel_check,
                )
            except CodedValueError as exc:
                raise_if_cancel_requested(ctx.cancel_check, "Video render cancelled")
                if exc.code != "video_render_failed":
                    raise
                nxt_i = _next_fitting_candidate_idx(job)
                if nxt_i is None:
                    raise
                nxt_idx = _index_tier_cache(base_chunks, ladder[nxt_i], ctx)
                job = _veo.record_chunk_failure_and_fallback(
                    job,
                    idx,
                    str(exc),
                    cached_artifacts=nxt_idx.cached_artifacts,
                    require_uniform_encoder_for_concat=True,
                )
                if job.phase == "failed":
                    raise
                tier_idx = nxt_idx
                restarted = True
                break
            job = _veo.advance_chunk_complete(job, idx, rel)
            rendered_msg = f"{fallback_tag}Rendered chunk {pos} of {total}"
            done_prog = _advance_chunk_step(
                ctx.prog, done_prog, pos, detail=rendered_msg, advance_label=rendered_msg
            )
        if not restarted:
            if job.phase != "muxing_master":
                raise CodedValueError(
                    "Video export did not complete all chunks.", code="invalid_state"
                )
            break

    artifact_map = dict(job.chunk_artifacts)
    paths = tuple(
        _resolve_contained_path(ctx.ws_root, artifact_map[i], label="chunk_path")
        for i in range(total)
    )
    return ChunkFallbackRun(job, tier_idx.target, tier_idx.candidate, paths)


def render_social_clip_with_fallback(
    ladder: Sequence[_veo.EncoderCandidate],
    ctx: SocialClipAttemptContext,
) -> tuple[int, str, bool, RenderTarget]:
    """Render social clip across legal *ladder* tiers on render error, then mux once."""
    ctx.out_dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=".clipchunk-", suffix=".mp4", dir=ctx.out_dest.parent, delete=False
    ) as cf:
        chunk_temp = Path(cf.name)
    winning_target = ctx.base_target
    clip_digest = ""
    try:
        for i, cand in enumerate(ladder):
            raise_if_cancel_requested(ctx.cancel_check, "Social clip render cancelled")
            target = (
                ctx.base_target
                if (
                    cand.tier == ctx.base_target.avail.encoder_tier
                    and cand.encoder_name == ctx.base_target.avail.encoder_name
                    and cand.codec == ctx.base_target.preset.codec
                )
                else target_for_candidate(cand, ctx.base_target, ctx.availability_fn)
            )
            ass_cb = target.chunk_ass_cb(ctx.out_dest.parent, ctx.base_ass)
            phase_msg = (
                "Rendering social clip video"
                if i == 0
                else f"Fallback ({cand.encoder_name}): rendering social clip video"
            )
            ctx.prog.set_phase("render", phase_msg)
            try:
                _, clip_digest = render_slices_to_dest(
                    ctx.runner,
                    ctx.bin_cmd,
                    ctx.slices,
                    target,
                    chunk_temp,
                    ass_cb=ass_cb,
                    cancel_check=ctx.cancel_check,
                )
                winning_target = target
                break
            except CodedValueError as exc:
                raise_if_cancel_requested(ctx.cancel_check, "Social clip render cancelled")
                if exc.code != "video_render_failed" or i + 1 >= len(ladder):
                    raise
                with contextlib.suppress(OSError):
                    chunk_temp.unlink(missing_ok=True)
        ctx.prog.advance(1, message="Rendered social clip video")
        ctx.prog.set_phase("mux", "Muxing social clip audio")
        raise_if_cancel_requested(ctx.cancel_check, "Social clip render cancelled")
        size, mux_digest, muxed = mux_chunks_to_dest(
            ctx.runner,
            ctx.bin_cmd,
            (chunk_temp,),
            ctx.master_audio,
            ctx.out_dest,
            ctx.out_dest.parent,
            audio_window=ctx.audio_window,
        )
        ctx.prog.advance(1, message="Social clip ready")
    finally:
        with contextlib.suppress(OSError):
            chunk_temp.unlink(missing_ok=True)
    digest = hashlib.sha256(f"{clip_digest}:{mux_digest}".encode()).hexdigest()
    return size, digest, muxed, winning_target


def compute_clip_ass_text(
    ws: ProjectWorkspace,
    target: RenderTarget,
    *,
    burn_captions: bool,
    highlight_active_word: bool,
) -> str | None:
    """Build base ASS subtitle text when *burn_captions* is enabled."""
    if not burn_captions:
        return None
    return render_clip_ass_text(
        ws,
        target.preset,
        target.avail,
        highlight_active_word=highlight_active_word,
    )
