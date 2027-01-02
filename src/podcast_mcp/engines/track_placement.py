"""Place a track's clips, fades, blends and hole fills into its audio graph."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import DEFAULT_MICRO_FADE_MS, EffectiveConfig, join_micro_fade_ms
from podcast_mcp.engines.audio import (
    At,
    Audio,
    BoundaryClock,
    CrossfadeAudio,
    FrameTransform,
    MaskAudio,
    MixAudio,
    RequestedExtent,
    SequenceAudio,
    SourceAudio,
    StoredFades,
    duration,
)
from podcast_mcp.engines.clip_sources import _cached_gate_fill, _placement_source_path
from podcast_mcp.engines.clips_ops import JOIN_GAP_TOLERANCE_SEC, MuteIndex, crossfade_borrow_sec
from podcast_mcp.engines.mute_regions import (
    IgnoredWordRegions,
    ignored_word_regions,
    mute_spans_for_source_window,
)
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.engines.room_tone_layout import _hole_room_tone, _room_tone_under_mutes
from podcast_mcp.engines.session_timeline import clip_timeline_overlap_to_source
from podcast_mcp.engines.timed_pieces import TimingHole, expand_timed_pieces
from podcast_mcp.engines.track_grid import TrackGrid
from podcast_mcp.engines.track_placement_cache import PlainTrackHooks, plain_fast_placed_track
from podcast_mcp.engines.varispeed import drift_body, source_frames
from podcast_mcp.models import Clip, ClipJoinMode, EpisodeProject, FadeCurve, Track
from podcast_mcp.util.batch_scope import scoped_get
from podcast_mcp.util.coded_error import CodedValueError


def _segment_fade_in(prev: Clip | None, clip: Clip, *, first: bool, blended: bool) -> float:
    # A cut is per join: a track's first clip has no join, so a leftover cut
    # mode (e.g. after its left neighbour was deleted) keeps its fade-in.
    if not first or (prev is not None and clip.join_in_mode == ClipJoinMode.CUT):
        return 0.0
    if blended:
        return 0.0
    return clip.fade_in_ms / 1000.0


def edges_facing_gaps(clips: list[Clip]) -> tuple[list[bool], list[bool]]:
    """Which edges of a lane's start-sorted clips face a short gap rather than another clip.

    Render plays a gap as the silence the timeline shows (#2496). A gap no longer than the
    join tolerance used to be closed on render, so its two edges played as a cut; now that
    it stays open, each edge that meets it gets a declick fade whatever its join says. An
    edge faces a gap when no earlier clip reaches the clip's start; the edge facing it from
    the left is the end of the clip that reached furthest. A longer gap keeps each edge's
    own fade, as it always has, and the pieces a timing map cuts one clip into keep the
    fades that cut gave them.
    """
    gap_in = [False] * len(clips)
    gap_out = [False] * len(clips)
    reach_index: int | None = None
    for index, clip in enumerate(clips):
        if reach_index is not None:
            reach = clips[reach_index]
            gap = clip.timeline_start - reach.timeline_end
            if SPAN_EPS_S < gap <= JOIN_GAP_TOLERANCE_SEC + SPAN_EPS_S and reach.id != clip.id:
                gap_in[index] = True
                gap_out[reach_index] = True
        if reach_index is None or clip.timeline_end > clips[reach_index].timeline_end:
            reach_index = index
    return gap_in, gap_out


def _gap_edge_fade(stored_ms: int, clip: Clip, micro_fade_ms: int) -> float:
    """An edge facing a gap keeps its own fade, but never less than the declick fade."""
    declick = min(micro_fade_ms / 1000.0, (clip.timeline_end - clip.timeline_start) / 2)
    return max(stored_ms / 1000.0, declick)


def _segment_fade_out(clip: Clip, nxt: Clip | None, *, last: bool, blended: bool) -> float:
    # A cut is per join: the next clip's cut drops this clip's fade-out.
    if not last or (nxt is not None and nxt.join_in_mode == ClipJoinMode.CUT):
        return 0.0
    if blended:
        return 0.0
    return clip.fade_out_ms / 1000.0


def played_fades(
    clips: list[Clip], blends: Sequence[float], micro_fade_ms: int
) -> list[tuple[float, float]]:
    """The fades, in seconds, that a lane's start-sorted clips play, before they are cut to fit.

    None at a blended seam or a cut join, the declick at least where an edge faces a short
    gap, else the stored fade. ``blends`` is what each clip borrows to blend with the one before.
    """
    gap_in, gap_out = edges_facing_gaps(clips)
    blended = [blend > 0 for blend in (*blends, 0.0)]
    neighbours = [None, *clips, None]
    return [
        (
            _gap_edge_fade(clip.fade_in_ms, clip, micro_fade_ms)
            if gap_in[i]
            else _segment_fade_in(neighbours[i], clip, first=True, blended=blended[i]),
            _gap_edge_fade(clip.fade_out_ms, clip, micro_fade_ms)
            if gap_out[i]
            else _segment_fade_out(clip, neighbours[i + 2], last=True, blended=blended[i + 1]),
        )
        for i, clip in enumerate(clips)
    ]


@dataclass(frozen=True)
class _ClipContent:
    timeline_start: float
    timeline_end: float
    body: Audio | None  # None: silence a timing hole leaves, which plays nothing


@dataclass(frozen=True)
class _PreparedClip:
    clip: Clip
    content: _ClipContent | None
    borrow_in: float = 0.0
    piece: int = 0


@dataclass
class _Component:
    start: float  # frames on a track grid, else seconds
    audio: Audio
    end: float  # same units as start
    declared_end: float = 0.0


@dataclass(frozen=True)
class _PlacedTrack:
    audio: Audio
    extent: RequestedExtent | None
    bodies: tuple[tuple[tuple[str, int], Audio], ...] = ()


def _place_clips(
    prepared: list[_PreparedClip],
    *,
    window_length: float | None = None,
    rate: int | None = None,
    include_bodies: bool = True,
) -> _PlacedTrack:
    """Lay the prepared clips out in components and mix them.

    Every clip plays where the timeline puts it, so a gap between two clips renders as the
    silence the timeline shows, however short it is (#2496). Only an explicit tighten edit
    closes a gap. Clips that touch chain into one component, and a blending crossfade
    overlaps its two bodies on the seam, which adds and removes no time. A blend whose
    clips overlap on the timeline also spans that overlap, so the lane keeps its clock (#4885).

    With ``rate`` (a track grid) every position and length below is a whole number of
    frames, so the microsecond residual of ``duration()`` cannot accumulate and move a
    later component one sample (#2456). Without it they are float seconds, and a clip
    within a microsecond of the end before it still chains onto it.
    """
    scale = rate or 1
    join_epsilon = 0.0 if rate else 1e-6

    def to_units(seconds: float) -> float:
        return float(round(seconds * scale)) if rate else seconds

    components: list[_Component] = []
    silent_tail = 0.0
    previous_component: int | None = None
    before_hole: int | None = None
    for item in prepared:
        content = item.content
        if content is None:
            previous_component = None
            before_hole = None
            continue
        hole = item.piece < 0
        after_hole = before_hole
        before_hole = previous_component if hole else None
        body = content.body
        if body is None:
            previous_component = None
            silent_tail = max(silent_tail, to_units(content.timeline_end))
            continue
        anchored_hole = hole and rate is not None and isinstance(body, MixAudio) and bool(body.tail)
        body_duration = to_units(
            body.src_end - body.src_start if type(body) is SourceAudio else duration(body)
        )
        blend_into = previous_component
        if item.borrow_in > 0 and after_hole is not None:
            blend_into = after_hole
        if item.borrow_in > 0 and blend_into is not None:
            left = components[blend_into]
            shared = max(0.0, left.declared_end - to_units(content.timeline_start))
            overlap_sec = 2 * item.borrow_in
            overlap_units = to_units(overlap_sec)
            if shared > join_epsilon:
                overlap_units += shared
                overlap_sec = overlap_units / scale
            left.audio = CrossfadeAudio(left.audio, body, overlap_sec)
            left.end += body_duration - overlap_units
            left.declared_end = max(left.declared_end, to_units(content.timeline_end))
            previous_component = blend_into
            continue
        start = max(0.0, to_units(content.timeline_start))
        if (
            previous_component is not None
            and not anchored_hole
            and abs(start - components[previous_component].end) <= join_epsilon
        ):
            left = components[previous_component]
            left.audio = SequenceAudio(left.audio, (body,))
            left.end += body_duration
            left.declared_end = to_units(content.timeline_end)
        else:
            components.append(
                _Component(start, body, start + body_duration, to_units(content.timeline_end))
            )
            # FFmpeg can produce one fewer sample than the planned extent
            # of a tiled fill. Keep the next shell at its own grid position.
            previous_component = None if anchored_hole else len(components) - 1
    if not components:
        raise CodedValueError(
            "no clips to render. Add a clip to the track first.", code="missing_argument"
        )
    ats = [At(component.start / scale, component.audio) for component in components]
    extent = None
    if window_length is not None:
        extent = RequestedExtent(to_units(window_length) / scale)
    elif silent_tail > max(component.end for component in components):
        extent = RequestedExtent(silent_tail / scale)
    bodies = (
        tuple(
            ((item.clip.id, item.piece), item.content.body)
            for item in prepared
            if item.content is not None and item.content.body is not None and item.piece >= 0
        )
        if include_bodies
        else ()
    )
    return _PlacedTrack(
        MixAudio(ats[0], tuple(ats[1:])),
        extent,
        bodies,
    )


def shell_micro_fade_ms(clips: list[Clip], defaults: EffectiveConfig) -> int:
    """The declick fade of a mapped clip's piece joins; defaults are read only when a clip is mapped."""
    if any(clip.timing is not None for clip in clips):
        return max(0, join_micro_fade_ms(defaults))
    return DEFAULT_MICRO_FADE_MS


def _spans_and_borrow(
    project: EpisodeProject,
    track: Track,
    sorted_clips: list[Clip],
    grid: TrackGrid | None,
    window: tuple[float, float] | None,
    origin_frame: int,
    mutes: MuteIndex,
    source_paths: dict[Any, Any],
) -> tuple[
    list[tuple[float, float, tuple[float, float] | None]],
    list[tuple[int, int, int] | None],
    list[float],
    list[float],
    list[Path | None],
]:
    """Each clip's span in the window (or whole), its grid cell, and the blends and borrows."""
    spans: list[tuple[float, float, tuple[float, float] | None]] = []
    cells: list[tuple[int, int, int] | None] = []
    clip_paths: list[Path | None] = []
    if grid is None:
        w0, w1 = window if window is not None else (0.0, 0.0)
        for clip in sorted_clips:
            timeline_start = max(w0, clip.timeline_start) if window else clip.timeline_start
            timeline_end = min(w1, clip.timeline_end) if window else clip.timeline_end
            spans.append(
                (
                    timeline_start,
                    timeline_end,
                    clip_timeline_overlap_to_source(clip, timeline_start, timeline_end)
                    if window
                    else (clip.source_start, clip.source_end),
                )
            )
            clip_paths.append(None)
    else:
        grid_rate = grid.rate
        seeks = grid.seeks
        grid_frame = grid.frame
        win_end_frame = grid_frame(window[1]) if window else 0
        for clip in sorted_clips:
            c_timing = clip.timing
            c_tl_start = clip.timeline_start
            c_tl_end = (
                c_tl_start + (clip.source_end - clip.source_start)
                if c_timing is None
                else clip.timeline_end
            )
            first, last = grid_frame(c_tl_start), grid_frame(c_tl_end)
            start, end = first, last
            if window:
                start, end = max(first, origin_frame), min(last, win_end_frame)
            if end <= start:
                spans.append((start / grid_rate, end / grid_rate, None))
                cells.append(None)
                clip_paths.append(None)
                continue
            path = _placement_source_path(project, track, clip, source_paths)
            scale = 1.0 if c_timing is None else c_timing.scale
            seek = seeks[path]
            source_origin = seek.first_sample(clip.source_start, grid_rate)
            source_origin += (
                (start - first) if scale == 1.0 else source_frames(start - first, scale)
            )
            cells.append((start, end, source_origin))
            clip_paths.append(path)
            s_frames = (end - start) if scale == 1.0 else source_frames(end - start, scale)
            bounds = (
                seek.sample_time(source_origin, grid_rate),
                seek.sample_time(source_origin + s_frames, grid_rate),
            )
            spans.append((start / grid_rate, end / grid_rate, bounds))
    blends, borrow = _crossfade_borrows(project, sorted_clips, spans, grid, mutes)
    return spans, cells, blends, borrow, clip_paths


def _crossfade_borrows(
    project: EpisodeProject,
    clips: list[Clip],
    spans: Sequence[tuple[float, float, Any]],
    grid: TrackGrid | None,
    mutes: MuteIndex,
) -> tuple[list[float], list[float]]:
    blends = [0.0] * len(clips)
    borrow = [0.0] * len(clips)
    for index in range(1, len(clips)):
        left, right = clips[index - 1], clips[index]
        if right.join_in_mode != ClipJoinMode.CROSSFADE:
            continue
        blend = crossfade_borrow_sec(project, left, right, mutes)
        blends[index] = blend
        if blend <= 0:
            continue
        left_span, right_span = spans[index - 1], spans[index]
        if (
            left_span[2] is not None
            and right_span[2] is not None
            and left_span[1] >= left.timeline_end - 1e-4
            and right_span[0] <= right.timeline_start + 1e-4
        ):
            val = min(blend, left_span[1] - left_span[0], right_span[1] - right_span[0])
            borrow[index] = grid.frame(val) / grid.rate if grid else val
    return blends, borrow


def _stem_borrows(
    project: EpisodeProject, clips: list[Clip], grid: TrackGrid | None, mutes: MuteIndex
) -> list[float]:
    """Borrow lengths on the full timeline, without seeking any clip's recording."""
    spans: list[tuple[float, float, bool | None]] = []
    for clip in clips:
        if grid is None:
            spans.append((clip.timeline_start, clip.timeline_end, True))
        else:
            start, end = grid.frame(clip.timeline_start), grid.frame(clip.timeline_end)
            spans.append((start / grid.rate, end / grid.rate, True if end > start else None))
    _, borrow = _crossfade_borrows(project, clips, spans, grid, mutes)
    return borrow


@dataclass
class _PlacementEnv:
    project: EpisodeProject
    track: Track
    sorted_clips: list[Clip]
    pieces: list[int]
    grid: TrackGrid | None
    window: tuple[float, float] | None
    clock_origin: float
    origin_frame: int
    mutes: MuteIndex
    ignored_lookup: IgnoredWordRegions
    removed_regions: dict[str, tuple[tuple[float, float], ...]] | None
    mask_clocks: (
        dict[tuple[str, int], tuple[BoundaryClock, int, int, tuple[FrameTransform, ...]]] | None
    )
    spans: list[tuple[float, float, tuple[float, float] | None]]
    cells: list[tuple[int, int, int] | None]
    borrow: list[float]
    fades: list[tuple[float, float]]
    source_paths: dict[Any, Any]
    clip_paths: list[Path | None]
    fill_paths: dict[str | None, Path]
    gate_fills: dict[tuple[str | None, Path], Path | None]
    ignored_present: dict[tuple[str, str | None], bool]
    stem_borrow: list[float] | None = None


def _stem_leaf_bounds(env: _PlacementEnv, index: int, clip: Clip, src: Path) -> tuple[float, float]:
    """The source range clip ``index`` plays in the whole stem, borrowed blends included."""
    if env.stem_borrow is None:
        env.stem_borrow = _stem_borrows(env.project, env.sorted_clips, env.grid, env.mutes)
    borrow, grid = env.stem_borrow, env.grid
    scale, borrow_in = clip.time_scale, borrow[index] / clip.time_scale
    borrow_out = (borrow[index + 1] if index + 1 < len(borrow) else 0.0) / scale
    if grid is not None:
        origin = grid.source_frame(src, clip.source_start)
        frames = grid.frame(clip.timeline_end) - grid.frame(clip.timeline_start)
        end = origin + source_frames(frames, scale) + grid.frame(borrow_out)
        return grid.source_time(src, origin - grid.frame(borrow_in)), grid.source_time(src, end)
    return clip.source_start - borrow_in, clip.source_end + borrow_out


def _stored_fades(
    env: _PlacementEnv, index: int, clip: Clip, src: Path, source_start: float
) -> StoredFades | None:
    """The clip's fades on its own clock when the window cuts it, so the window plays the stem's."""
    fade_in_sec, fade_out_sec = env.fades[index]
    if env.window is None or not (fade_in_sec or fade_out_sec):
        return None
    if clip.timeline_start >= env.window[0] and clip.timeline_end <= env.window[1]:
        return None
    stem_start, stem_end = _stem_leaf_bounds(env, index, clip, src)
    elapsed_sec = source_start - stem_start
    if env.grid is not None:
        elapsed = env.grid.source_frame(src, source_start) - env.grid.source_frame(src, stem_start)
        elapsed_sec = elapsed / env.grid.rate
    return StoredFades(
        stem_end - stem_start,
        elapsed_sec,
        fade_in_sec,
        fade_out_sec,
        clip.fade_in_curve,
        clip.fade_out_curve,
    )


def _clip_placed_bounds(
    env: _PlacementEnv,
    index: int,
    clip: Clip,
    src: Path,
    *,
    timeline_start: float,
    timeline_end: float,
    source_bounds: tuple[float, float],
    scale: float,
    lead: float,
    tail: float,
) -> tuple[float, float, float, float]:
    grid = env.grid
    if grid and (cell := env.cells[index]):
        start, end, source_origin = cell
        grid_rate = grid.rate
        if lead == 0.0 and tail == 0.0:
            source_start, source_end = source_bounds
        else:
            seek = grid.seeks[src]
            source_start = (
                source_bounds[0]
                if lead == 0.0
                else seek.sample_time(source_origin - grid.frame(lead), grid_rate)
            )
            s_frames = (end - start) if scale == 1.0 else source_frames(end - start, scale)
            source_end = (
                source_bounds[1]
                if tail == 0.0
                else seek.sample_time(source_origin + s_frames + grid.frame(tail), grid_rate)
            )
        return (
            source_start,
            source_end,
            (start - env.origin_frame) / grid_rate,
            (end - env.origin_frame) / grid_rate,
        )
    return (
        source_bounds[0] - lead,
        source_bounds[1] + tail,
        timeline_start - env.clock_origin,
        timeline_end - env.clock_origin,
    )


def _prepare_placed_clip(env: _PlacementEnv, index: int, clip: Clip) -> _PreparedClip:
    timeline_start, timeline_end, source_bounds = env.spans[index]
    if source_bounds is None:
        return _PreparedClip(clip, None, piece=env.pieces[index])
    borrow_in = env.borrow[index]
    borrow_out = env.borrow[index + 1] if index + 1 < len(env.sorted_clips) else 0.0
    src = env.clip_paths[index] or _placement_source_path(
        env.project, env.track, clip, env.source_paths
    )
    scale = 1.0 if clip.timing is None else clip.time_scale
    lead, tail = borrow_in / scale, borrow_out / scale  # the borrows in source seconds
    source_start, source_end, placed_start, placed_end = _clip_placed_bounds(
        env,
        index,
        clip,
        src,
        timeline_start=timeline_start,
        timeline_end=timeline_end,
        source_bounds=source_bounds,
        scale=scale,
        lead=lead,
        tail=tail,
    )
    fill_key = (clip.source_id, src)
    if fill_key not in env.gate_fills:
        env.gate_fills[fill_key] = _cached_gate_fill(env.project, env.track, src, env.source_paths)
    fill = env.gate_fills[fill_key]
    ignored_key = (clip.track_id, clip.source_id)
    has_ignored = env.ignored_present.get(ignored_key)
    if has_ignored is None:
        has_ignored = env.ignored_lookup.silences(clip.track_id, clip.source_id)
        env.ignored_present[ignored_key] = has_ignored
    ignored = env.ignored_lookup.for_render(clip) if has_ignored else ()
    fade_in_sec, fade_out_sec = env.fades[index]
    stored_fades = (
        None if env.window is None else _stored_fades(env, index, clip, src, source_start)
    )
    if stored_fades is not None:
        fade_in_sec = fade_out_sec = 0.0
    leaf = SourceAudio(
        path=src,
        src_start=source_start,
        src_end=source_end,
        fade_in_sec=fade_in_sec,
        fade_out_sec=fade_out_sec,
        fade_in_curve=clip.fade_in_curve if fade_in_sec > 0 else FadeCurve.LINEAR,
        fade_out_curve=clip.fade_out_curve if fade_out_sec > 0 else FadeCurve.LINEAR,
        mute_spans=(
            mute_spans_for_source_window(clip, source_start, source_end, extra=ignored)
            if clip.mute_regions or ignored
            else ()
        ),
        fill_path=fill,
        gain_db=clip.gain_db,
        clip_id=clip.id,
        piece=env.pieces[index],
        source_id=clip.source_id,
        reach_in=lead,
        reach_out=tail,
        stored_fades=stored_fades,
    )
    if (
        not clip.mute_regions
        and not (env.removed_regions and clip.id in env.removed_regions)
        and scale == 1.0
    ):
        return _PreparedClip(
            clip,
            _ClipContent(placed_start, placed_end, leaf),
            borrow_in,
            env.pieces[index],
        )
    if clip.mute_regions:
        stem_span = None
        if env.window and any(region.fill is not None for region in clip.mute_regions):
            stem_span = _stem_leaf_bounds(env, index, clip, src)
        tiles = _room_tone_under_mutes(
            env.project,
            env.track,
            clip,
            source_start,
            source_end,
            stem_span=stem_span,
            grid=env.grid,
            gain_db=clip.gain_db,
            fill_paths=env.fill_paths,
        )
    else:
        tiles = []
    body: Audio = MixAudio(At(0.0, leaf), tuple(tiles)) if tiles else leaf
    if env.removed_regions and clip.id in env.removed_regions:
        windows = tuple(
            (start, end)
            for start, end in env.removed_regions[clip.id]
            if start < source_end and end > source_start
        )
        if windows:
            clock, first_frame, source_rate, transforms = (env.mask_clocks or {})[
                clip.id, env.pieces[index]
            ]
            body = MaskAudio(
                body, source_start, windows, clock, first_frame, source_rate, transforms
            )
    played = placed_end - placed_start + borrow_in + borrow_out
    body = drift_body(body, scale, played, source_end - source_start)
    return _PreparedClip(
        clip,
        _ClipContent(placed_start, placed_end, body),
        borrow_in,
        env.pieces[index],
    )


def placed_track_audio(
    project: EpisodeProject,
    track: Track,
    sorted_clips: list[Clip],
    *,
    grid: TrackGrid | None,
    window: tuple[float, float] | None = None,
    removed_regions: dict[str, tuple[tuple[float, float], ...]] | None = None,
    mask_clocks: dict[tuple[str, int], tuple[BoundaryClock, int, int, tuple[FrameTransform, ...]]]
    | None = None,
    micro_fade_ms: int = DEFAULT_MICRO_FADE_MS,
    include_bodies: bool = True,
    ignored_lookup: IgnoredWordRegions | None = None,
) -> _PlacedTrack:
    """Build the exact source, envelope and placement graph without rendering or saving."""
    micro_fade_ms = max(0, micro_fade_ms)
    sorted_clips, holes, pieces = expand_timed_pieces(sorted_clips, micro_fade_ms=micro_fade_ms)
    clock_origin = window[0] if window else 0.0
    origin_frame = grid.frame(window[0]) if grid and window else 0
    resolved_ignored = (
        ignored_lookup if ignored_lookup is not None else ignored_word_regions(project)
    )
    if (
        not include_bodies
        and window is None
        and removed_regions is None
        and mask_clocks is None
        and grid is not None
        and not holes
        and scoped_get("cut_effects_placed_cache") is not None
    ):
        fast = plain_fast_placed_track(
            project,
            track,
            sorted_clips,
            grid,
            micro_fade_ms,
            resolved_ignored,
            hooks=PlainTrackHooks(
                fades_fn=played_fades,
                make_prepared=lambda c, cnt: _PreparedClip(c, cnt, 0.0, 0),
                make_content=lambda s, e, b: _ClipContent(s, e, b),
                make_placed=lambda a: _PlacedTrack(a, None, ()),
            ),
        )
        if fast is not None:
            return fast
    mutes = MuteIndex(project, ignored=resolved_ignored)
    source_paths: dict[Any, Any] = {}
    spans, cells, blends, borrow, clip_paths = _spans_and_borrow(
        project, track, sorted_clips, grid, window, origin_frame, mutes, source_paths
    )
    env = _PlacementEnv(
        project=project,
        track=track,
        sorted_clips=sorted_clips,
        pieces=pieces,
        grid=grid,
        window=window,
        clock_origin=clock_origin,
        origin_frame=origin_frame,
        mutes=mutes,
        ignored_lookup=resolved_ignored,
        removed_regions=removed_regions,
        mask_clocks=mask_clocks,
        spans=spans,
        cells=cells,
        borrow=borrow,
        fades=played_fades(sorted_clips, blends, micro_fade_ms),
        source_paths=source_paths,
        clip_paths=clip_paths,
        fill_paths={},
        gate_fills={},
        ignored_present={},
    )
    prepared = [_prepare_placed_clip(env, index, clip) for index, clip in enumerate(sorted_clips)]
    if holes:
        prepared = _with_hole_fills(
            project,
            track,
            prepared,
            holes,
            grid=grid,
            window=window,
            origin_frame=origin_frame,
            micro_fade_ms=micro_fade_ms,
        )
    window_length = window and (
        (grid.frame(window[1]) - origin_frame) / grid.rate if grid else window[1] - window[0]
    )
    return _place_clips(
        prepared,
        window_length=window_length,
        rate=grid.rate if grid else None,
        include_bodies=include_bodies,
    )


def _with_hole_fills(
    project: EpisodeProject,
    track: Track,
    prepared: list[_PreparedClip],
    holes: dict[int, TimingHole],
    *,
    grid: TrackGrid | None,
    window: tuple[float, float] | None,
    origin_frame: int,
    micro_fade_ms: int,
) -> list[_PreparedClip]:
    out: list[_PreparedClip] = []
    origin_sec = window[0] if window else 0.0
    for index, item in enumerate(prepared):
        out.append(item)
        hole = holes.get(index)
        if hole is None:
            continue
        if grid is not None:
            whole_first, whole_last = grid.frame(hole.start), grid.frame(hole.end)
            first, last = whole_first, whole_last
            if window:
                first, last = max(first, origin_frame), min(last, grid.frame(window[1]))
            gap_sec, skip_sec = (
                (whole_last - whole_first) / grid.rate,
                (first - whole_first) / grid.rate,
            )
            placed_start, placed_end = (
                (first - origin_frame) / grid.rate,
                (last - origin_frame) / grid.rate,
            )
        else:
            start, end = hole.start, hole.end
            if window:
                start, end = max(start, window[0]), min(end, window[1])
            gap_sec, skip_sec = hole.end - hole.start, start - hole.start
            placed_start, placed_end = start - origin_sec, end - origin_sec
        if placed_end <= placed_start:
            continue
        body = _hole_room_tone(
            project,
            track,
            hole,
            gap_sec=gap_sec,
            skip_sec=skip_sec,
            length_sec=placed_end - placed_start,
            micro_fade_ms=micro_fade_ms,
            grid=grid,
        )
        out.append(
            _PreparedClip(hole.parent, _ClipContent(placed_start, placed_end, body), piece=-1)
        )
    return out
