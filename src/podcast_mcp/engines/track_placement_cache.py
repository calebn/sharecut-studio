"""Batch-scoped incremental prefix/suffix cache for plain ``track_placement`` graphs."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from podcast_mcp.engines.audio import (
    At,
    Audio,
    MixAudio,
    SequenceAudio,
    SourceAudio,
)
from podcast_mcp.engines.clip_sources import _cached_gate_fill, _placement_source_path
from podcast_mcp.engines.mute_regions import IgnoredWordRegions
from podcast_mcp.engines.track_grid import TrackGrid
from podcast_mcp.models import Clip, ClipJoinMode, EpisodeProject, FadeCurve, Track
from podcast_mcp.util.batch_scope import scoped
from podcast_mcp.util.coded_error import CodedValueError

_USE_PLAIN_TRACK_CACHE = len(Clip.model_fields) == 17
_PrefixSnap = tuple[float, Audio, float, float] | None
_PlainTrackMemo = tuple[
    tuple[Any, ...],
    tuple[tuple[Any, ...], ...],
    list[int],
    list[tuple[float, float]],
    list[Any],
    list[_PrefixSnap],
]


def _new_tp_plain_memo() -> tuple[threading.Lock, dict[str, _PlainTrackMemo]]:
    return threading.Lock(), {}


def _is_plain_clean_track(sorted_clips: list[Clip], resolved_ignored: IgnoredWordRegions) -> bool:
    seen_sources: set[tuple[str, str | None]] = set()
    for clip in sorted_clips:
        if (
            clip.timing is not None
            or clip.mute_regions
            or clip.join_in_mode == ClipJoinMode.CROSSFADE
            or not clip.auto_reduction
            or clip.bleed_restore is not None
        ):
            return False
        key = (clip.track_id, clip.source_id)
        if key not in seen_sources:
            seen_sources.add(key)
            if resolved_ignored.silences(clip.track_id, clip.source_id):
                return False
    return True


def _plain_clip_body_key(clip: Clip) -> tuple[Any, ...]:
    return (
        clip.id,
        clip.source_id,
        clip.source_start,
        clip.source_end,
        clip.fade_in_ms,
        clip.fade_out_ms,
        clip.fade_in_curve,
        clip.fade_out_curve,
        clip.gain_db,
        clip.join_in_mode,
    )


def _plain_clip_sig(clip: Clip) -> tuple[Any, ...]:
    return (clip.timeline_start, _plain_clip_body_key(clip))


def _build_plain_leaf(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    grid: TrackGrid,
    s_frames: int,
    fade_pair: tuple[float, float],
    *,
    source_paths: dict[Any, Any],
    gate_fills: dict[tuple[str | None, Path], Path | None],
) -> SourceAudio:
    grid_rate = grid.rate
    path = _placement_source_path(project, track, clip, source_paths)
    seek = grid.seeks[path]
    source_origin = seek.first_sample(clip.source_start, grid_rate)
    src_start = seek.sample_time(source_origin, grid_rate)
    src_end = seek.sample_time(source_origin + s_frames, grid_rate)
    fill_key = (clip.source_id, path)
    if (fill := gate_fills.get(fill_key)) is None and fill_key not in gate_fills:
        fill = gate_fills[fill_key] = _cached_gate_fill(project, track, path, source_paths)
    fade_in_sec, fade_out_sec = fade_pair
    return SourceAudio(
        path=path,
        src_start=src_start,
        src_end=src_end,
        fade_in_sec=fade_in_sec,
        fade_out_sec=fade_out_sec,
        fade_in_curve=clip.fade_in_curve if fade_in_sec > 0 else FadeCurve.LINEAR,
        fade_out_curve=clip.fade_out_curve if fade_out_sec > 0 else FadeCurve.LINEAR,
        mute_spans=(),
        fill_path=fill,
        gain_db=clip.gain_db,
        clip_id=clip.id,
        piece=0,
        source_id=clip.source_id,
        reach_in=0.0,
        reach_out=0.0,
        stored_fades=None,
    )


def _assemble_plain_components(
    prepared: list[Any],
    grid_rate: int,
    s_pre: int,
    prev_prefix: list[_PrefixSnap],
) -> tuple[list[tuple[float, Audio, float, float]], list[_PrefixSnap]]:
    components: list[list[Any]] = []
    prefix_snap: list[_PrefixSnap] = []
    previous_component: int | None = None
    if s_pre > 0 and (snap := prev_prefix[s_pre - 1]) is not None:
        components.append([snap[0], snap[1], snap[2], snap[3]])
        previous_component = 0
        prefix_snap.extend(prev_prefix[:s_pre])
        start_at = s_pre
    else:
        start_at = 0
    for item in prepared[start_at:]:
        content = item.content
        if content is None or content.body is None:
            previous_component = None
            prefix_snap.append(None)
            continue
        body = content.body
        body_duration = float(round((body.src_end - body.src_start) * grid_rate))
        start = max(0.0, float(round(content.timeline_start * grid_rate)))
        decl_end = float(round(content.timeline_end * grid_rate))
        if previous_component is not None and start == components[previous_component][2]:
            left = components[previous_component]
            left[1] = SequenceAudio(left[1], (body,))
            left[2] += body_duration
            left[3] = decl_end
        else:
            components.append([start, body, start + body_duration, decl_end])
            previous_component = len(components) - 1
        if len(components) == 1 and previous_component == 0:
            c0 = components[0]
            prefix_snap.append((c0[0], c0[1], c0[2], c0[3]))
        else:
            prefix_snap.append(None)
    if not components:
        raise CodedValueError(
            "no clips to render. Add a clip to the track first.", code="missing_argument"
        )
    return [(c[0], c[1], c[2], c[3]) for c in components], prefix_snap


class PlainTrackHooks(NamedTuple):
    """Factories for constructing ``track_placement`` result types without circular imports."""

    fades_fn: Callable[[list[Clip], list[float], int], list[tuple[float, float]]]
    make_prepared: Callable[[Clip, Any], Any]
    make_content: Callable[[float, float, Audio], Any]
    make_placed: Callable[[Audio], Any]


def _match_prefix_and_suffix(
    prev: _PlainTrackMemo | None,
    ctx_sig: tuple[Any, ...],
    clip_sigs: tuple[tuple[Any, ...], ...],
    fades: list[tuple[float, float]],
) -> tuple[int, dict[int, int], _PlainTrackMemo | None]:
    if prev is None or prev[0] != ctx_sig:
        return 0, {}, None
    _, prev_sigs, _, prev_fades, _, _ = prev
    n = len(clip_sigs)
    p_len = len(prev_sigs)
    limit = min(n, p_len)
    k_pre = 0
    while k_pre < limit and clip_sigs[k_pre] == prev_sigs[k_pre]:
        k_pre += 1
    s_pre = max(0, k_pre - 1)
    # Earlier clips overlapping a downstream gap-edge clip can change fade_out_sec via edges_facing_gaps.
    s_pre = next((i for i in range(s_pre) if prev_fades[i] != fades[i]), s_pre)
    suf_map: dict[int, int] = {}
    if s_pre < n:
        k_suf = 0
        max_suf = min(n - s_pre - 1, p_len - s_pre - 1)
        while k_suf < max_suf:
            ni, oi = n - 1 - k_suf, p_len - 1 - k_suf
            if clip_sigs[ni][1] != prev_sigs[oi][1]:
                break
            k_suf += 1
        if k_suf > 1:
            for ni in range(n - k_suf + 1, n):
                suf_map[ni] = p_len - (n - ni)
    return s_pre, suf_map, prev


def plain_fast_placed_track(
    project: EpisodeProject,
    track: Track,
    sorted_clips: list[Clip],
    grid: TrackGrid,
    micro_fade_ms: int,
    resolved_ignored: IgnoredWordRegions,
    *,
    hooks: PlainTrackHooks,
) -> Any | None:
    """Build a clean, non-crossfaded plain ``_PlacedTrack`` reusing prefix/suffix subtrees."""
    if (
        not _USE_PLAIN_TRACK_CACHE
        or not sorted_clips
        or not _is_plain_clean_track(sorted_clips, resolved_ignored)
    ):
        return None
    n = len(sorted_clips)
    clip_sigs = tuple(_plain_clip_sig(c) for c in sorted_clips)
    ctx_sig: tuple[Any, ...] = (
        project.meta.workspace_dir,
        track,
        tuple(project.tracks),
        tuple(project.sources),
        project.processing_chains,
        grid.rate,
        tuple(sorted(grid.seeks.items(), key=lambda item: str(item[0]))),
        micro_fade_ms,
    )
    lock, memo = scoped("tp_plain_track_memo", _new_tp_plain_memo)
    with lock:
        prev = memo.get(track.id)
    blends = [0.0] * n
    fades = hooks.fades_fn(sorted_clips, blends, micro_fade_ms)
    s_pre, suf_map, matched = _match_prefix_and_suffix(prev, ctx_sig, clip_sigs, fades)
    prev_lens = matched[2] if matched is not None else []
    prev_fades = matched[3] if matched is not None else []
    prev_prepared = matched[4] if matched is not None else []
    prev_prefix = matched[5] if matched is not None else []
    grid_rate = grid.rate
    grid_frame = grid.frame
    source_paths: dict[Any, Any] = {}
    gate_fills: dict[tuple[str | None, Path], Path | None] = {}
    prepared: list[Any] = list(prev_prepared[:s_pre]) if s_pre else []
    frame_lens: list[int] = list(prev_lens[:s_pre]) if s_pre else []
    for index in range(s_pre, n):
        clip = sorted_clips[index]
        first = grid_frame(clip.timeline_start)
        last = grid_frame(clip.timeline_end)
        s_frames = last - first
        frame_lens.append(s_frames)
        if s_frames <= 0:
            prepared.append(hooks.make_prepared(clip, None))
            continue
        placed_start, placed_end = first / grid_rate, last / grid_rate
        oi = suf_map.get(index)
        if (
            oi is not None
            and prev_lens[oi] == s_frames
            and prev_fades[oi] == fades[index]
            and prev_prepared[oi].content is not None
        ):
            leaf = prev_prepared[oi].content.body
        else:
            leaf = _build_plain_leaf(
                project,
                track,
                clip,
                grid,
                s_frames,
                fades[index],
                source_paths=source_paths,
                gate_fills=gate_fills,
            )
        prepared.append(
            hooks.make_prepared(clip, hooks.make_content(placed_start, placed_end, leaf))
        )
    components, prefix_snap = _assemble_plain_components(prepared, grid_rate, s_pre, prev_prefix)
    ctx_snap = (
        matched[0]
        if matched is not None
        else (
            ctx_sig[0],
            track.model_copy(deep=True),
            tuple(t.model_copy(deep=True) for t in project.tracks),
            tuple(s.model_copy(deep=True) for s in project.sources),
            [c.model_copy(deep=True) for c in project.processing_chains],
            ctx_sig[5],
            ctx_sig[6],
            ctx_sig[7],
        )
    )
    with lock:
        memo[track.id] = (ctx_snap, clip_sigs, frame_lens, fades, prepared, prefix_snap)
    ats = [At(c_start / grid_rate, c_audio) for c_start, c_audio, _, _ in components]
    return hooks.make_placed(MixAudio(ats[0], tuple(ats[1:])))
