"""Batch-scoped placement graph cache for ``edits/cut_effects.py``."""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from typing import Any

from podcast_mcp.edits.cut_placement import DuplicateSourceOccurrence
from podcast_mcp.engines.audio import Audio, GainRamp, PlacedSource, SourceAudio, placed_sources
from podcast_mcp.engines.clips_ops import (
    JOIN_GAP_TOLERANCE_SEC,
    clips_for_track_readonly,
    shell_copy_clip,
)
from podcast_mcp.engines.mute_regions import IgnoredWordRegions
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.engines.track_grid import TrackGrid, track_grid
from podcast_mcp.engines.track_placement import edges_facing_gaps, shell_micro_fade_ms
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    EpisodeProject,
    ProcessingChain,
    SourceRecording,
    Track,
)
from podcast_mcp.models.words_revision import words_revision
from podcast_mcp.util.batch_scope import scoped


def ramps_match_in_source(
    leaf: PlacedSource,
    before_leaf: PlacedSource,
    *,
    is_manual_long_fade: Callable[[GainRamp, SourceAudio], bool],
    tolerance: float,
) -> bool:
    """Whether ``leaf`` and ``before_leaf`` (one source) carry the same ramps on the source clock.

    A ripple moves a downstream leaf on the timeline and leaves its ramps unchanged in the
    source, so each ramp pair agrees on manual-long-fade status, and a non-manual pair on
    ``(rising, curve)`` and its source span, clamped to the leaf, within ``tolerance``. When this
    holds, every effect envelope of ``leaf`` is already in ``before_leaf``'s; any difference,
    in count or order, returns False and the caller builds both envelope lists.
    """
    ramps, before_ramps = leaf.ramps, before_leaf.ramps
    if (
        ramps == before_ramps
        and leaf.timeline_start == before_leaf.timeline_start
        and leaf.rate == before_leaf.rate
    ):
        return True
    if len(ramps) != len(before_ramps):
        return False
    source = leaf.source
    lo, hi = source.src_start, source.src_end
    for new, old in zip(ramps, before_ramps, strict=True):
        manual = is_manual_long_fade(new, source)
        if manual != is_manual_long_fade(old, source):
            return False
        if manual:
            continue
        if (
            new.rising != old.rising
            or new.curve != old.curve
            or abs(max(lo, leaf.source_at(new.start)) - max(lo, before_leaf.source_at(old.start)))
            > tolerance
            or abs(min(hi, leaf.source_at(new.end)) - min(hi, before_leaf.source_at(old.end)))
            > tolerance
        ):
            return False
    return True


def build_by_origin(
    old: Sequence[PlacedSource], qualified: list[int]
) -> dict[str | None, int | list[int]]:
    """Index ``qualified`` indices in ``old`` by ``clip_id``, keeping singletons unboxed."""
    by_origin: dict[str | None, int | list[int]] = {}
    for index in qualified:
        old_cid = old[index].source.clip_id
        prev_entry = by_origin.get(old_cid)
        if prev_entry is None:
            by_origin[old_cid] = index
        elif isinstance(prev_entry, int):
            by_origin[old_cid] = [prev_entry, index]
        else:
            prev_entry.append(index)
    return by_origin


def check_duplicate_replays(
    new: Sequence[PlacedSource],
    bindings: Sequence[int | None],
    *,
    replays_fn: Callable[[PlacedSource, PlacedSource], bool],
) -> None:
    """Raise ``DuplicateSourceOccurrence`` when two ``new`` leaves replay one ``old`` leaf."""
    earlier_by_binding: dict[int, PlacedSource | list[PlacedSource]] = {}
    for i, binding in enumerate(bindings):
        if binding is None:
            continue
        leaf = new[i]
        prev_leaf = earlier_by_binding.get(binding)
        if prev_leaf is None:
            earlier_by_binding[binding] = leaf
        elif isinstance(prev_leaf, list):
            if any(replays_fn(leaf, other) for other in prev_leaf):
                raise DuplicateSourceOccurrence("duplicated BEFORE source occurrence")
            prev_leaf.append(leaf)
        else:
            if replays_fn(leaf, prev_leaf):
                raise DuplicateSourceOccurrence("duplicated BEFORE source occurrence")
            earlier_by_binding[binding] = [prev_leaf, leaf]


def _ignored_regions_for(project: EpisodeProject) -> IgnoredWordRegions:
    transcript_fp = tuple(
        (t.track_id, t.source_id, id(t), id(t.words), len(t.words), len(t.archived_words))
        for t in project.transcripts
    )
    owner, regions = scoped(
        ("cut_effects_ignored", id(project), words_revision(), transcript_fp),
        lambda: (project, IgnoredWordRegions(project)),
    )
    return regions if owner is project else IgnoredWordRegions(project)


def _track_ignored_sig(
    ignored: IgnoredWordRegions, clips: Sequence[Clip]
) -> tuple[
    tuple[tuple[str, str | None], tuple[tuple[float, float, int, int, float | None], ...]], ...
]:
    keys = sorted(
        {(clip.track_id, clip.source_id) for clip in clips},
        key=lambda item: (item[0], "" if item[1] is None else item[1]),
    )
    return tuple(
        (
            key,
            tuple(
                (r.start_s, r.end_s, r.fade_out_ms, r.fade_in_ms, r.gain_db)
                for r in ignored.raw_for_source(key[0], key[1])
            ),
        )
        for key in keys
    )


_CLIP_SIG_FIELD_COUNT = 17
_USE_CLIP_TUPLE_SIG = len(Clip.model_fields) == _CLIP_SIG_FIELD_COUNT


def _clip_non_tl_sig(clip: Clip) -> tuple[Any, ...]:
    """Immutable value signature of ``clip`` excluding ``timeline_start``."""
    mutes = (
        tuple(
            (
                r.start_s,
                r.end_s,
                r.fade_out_ms,
                r.fade_in_ms,
                r.gain_db,
                None if r.fill is None else (r.fill.start_s, r.fill.end_s, r.fill.source_id),
            )
            for r in clip.mute_regions
        )
        if clip.mute_regions
        else ()
    )
    bleed = (
        None
        if clip.bleed_restore is None
        else (
            clip.bleed_restore.source_sha256,
            tuple((r.start_s, r.end_s) for r in clip.bleed_restore.regions),
        )
    )
    timing = (
        None
        if clip.timing is None
        else (
            clip.timing.kind,
            clip.timing.method,
            clip.timing.evidence,
            clip.timing.drift_ppm,
            tuple(
                (
                    s.at,
                    s.delta_sec,
                    None if s.quiet is None else (s.quiet.start_s, s.quiet.end_s),
                )
                for s in clip.timing.steps
            ),
        )
    )
    seg = (
        None
        if clip.segment_ref is None
        else (
            clip.segment_ref.segment_id,
            clip.segment_ref.version,
            clip.segment_ref.content_sha256,
        )
    )
    return (
        clip.id,
        clip.track_id,
        clip.source_id,
        clip.source_start,
        clip.source_end,
        clip.fade_in_ms,
        clip.fade_out_ms,
        clip.fade_in_curve,
        clip.fade_out_curve,
        clip.gain_db,
        clip.join_in_mode,
        clip.auto_reduction,
        mutes,
        bleed,
        timing,
        seg,
    )


def _clips_sig(clips: Sequence[Clip]) -> tuple[Any, ...]:
    """Immutable value snapshot of ``clips`` without cloning Pydantic ``Clip`` models."""
    if not _USE_CLIP_TUPLE_SIG:
        return tuple(shell_copy_clip(clip) for clip in clips)
    return tuple((c.timeline_start, _clip_non_tl_sig(c)) for c in clips)


def track_clips_only_shifted(
    before: EpisodeProject,
    candidate: EpisodeProject,
    before_track: Track | None,
    track: Track,
    old_clips: list[Clip],
    new_clips: list[Clip],
) -> bool:
    """Whether ``new_clips`` differs from ``old_clips`` only by a clean uniform suffix shift.

    When true, every leaf keeps its source span and source-clock ramps, no replay binding
    or gap/crossfade topology changes, and ``completed_audio_effects`` emits no effects.
    """
    if (
        before_track is None
        or track != before_track
        or not old_clips
        or len(old_clips) != len(new_clips)
        or before.meta.workspace_dir != candidate.meta.workspace_dir
        or before.tracks != candidate.tracks
        or before.sources != candidate.sources
        or before.processing_chains != candidate.processing_chains
        or before.editorial.speaker_splits != candidate.editorial.speaker_splits
    ):
        return False
    old_sorted = sorted(old_clips, key=lambda c: (c.timeline_start, c.source_start))
    new_sorted = sorted(new_clips, key=lambda c: (c.timeline_start, c.source_start))
    seen_ids: set[str] = set()
    for o in old_sorted:
        if o.timing is not None or o.id in seen_ids:
            return False
        seen_ids.add(o.id)
    for n in new_sorted:
        if n.timing is not None:
            return False
    k = 0
    n_clips = len(old_sorted)
    while k < n_clips and old_sorted[k] == new_sorted[k]:
        k += 1
    if k == n_clips:
        return True
    delta = new_sorted[k].timeline_start - old_sorted[k].timeline_start
    for i in range(k, n_clips):
        o, n = old_sorted[i], new_sorted[i]
        if (
            o.id != n.id
            or o.timeline_start < 0.0
            or n.timeline_start < 0.0
            or _clip_non_tl_sig(o) != _clip_non_tl_sig(n)
            or abs((n.timeline_start - o.timeline_start) - delta) > 1e-12
        ):
            return False
    if k > 0:
        prev_end = max(c.timeline_end for c in old_sorted[:k])
        if (
            old_sorted[k].join_in_mode == ClipJoinMode.CROSSFADE
            or new_sorted[k].join_in_mode == ClipJoinMode.CROSSFADE
            or old_sorted[k].timeline_start - prev_end <= JOIN_GAP_TOLERANCE_SEC + SPAN_EPS_S
            or new_sorted[k].timeline_start - prev_end <= JOIN_GAP_TOLERANCE_SEC + SPAN_EPS_S
        ):
            return False
    if edges_facing_gaps(old_sorted) != edges_facing_gaps(new_sorted):
        return False
    if _track_ignored_sig(_ignored_regions_for(before), old_sorted) != _track_ignored_sig(
        _ignored_regions_for(candidate), new_sorted
    ):
        return False
    grid = track_grid(before, track, old_sorted)
    if grid is not None:
        shift_frames = grid.frame(new_sorted[k].timeline_start) - grid.frame(
            old_sorted[k].timeline_start
        )
        for i in range(k, n_clips):
            o, n = old_sorted[i], new_sorted[i]
            if (
                grid.frame(n.timeline_start) - grid.frame(o.timeline_start) != shift_frames
                or grid.frame(n.timeline_end) - grid.frame(o.timeline_end) != shift_frames
            ):
                return False
    return True


_PlacedCacheEntry = tuple[
    Track,
    list[Track],
    tuple[Any, ...],
    list[SourceRecording],
    list[ProcessingChain],
    str,
    tuple[
        tuple[tuple[str, str | None], tuple[tuple[float, float, int, int, float | None], ...]], ...
    ],
    Audio,
    list[PlacedSource],
]
_PlacedCache = dict[tuple[str, str, int], list[_PlacedCacheEntry]]


def _track_grid_sig(
    project: EpisodeProject, track: Track, clips: Sequence[Clip]
) -> tuple[Any, ...]:
    # Non-default clips record c.source_id in `custom`; keep default-source presence separate (#7669).
    source_ids = tuple(
        sorted(
            {
                c.source_id
                for c in clips
                if c.auto_reduction and not (c.bleed_restore and c.bleed_restore.regions)
            },
            key=lambda s: (s is not None, s or ""),
        )
    )
    custom = tuple(
        (
            c.source_id,
            c.auto_reduction,
            (c.timing is not None, any(step.delta_sec > 0 for step in c.timing.steps))
            if c.timing is not None
            else (False, False),
            tuple(r.fill.source_id for r in c.mute_regions if r.fill is not None),
            (
                c.bleed_restore.source_sha256,
                tuple((r.start_s, r.end_s) for r in c.bleed_restore.regions),
            )
            if c.bleed_restore is not None and c.bleed_restore.regions
            else None,
        )
        for c in clips
        if c.timing is not None
        or not c.auto_reduction
        or any(r.fill is not None for r in c.mute_regions)
        or (c.bleed_restore and c.bleed_restore.regions)
    )
    return (
        project.meta.workspace_dir,
        track,
        project.tracks,
        project.processing_chains,
        project.sources,
        source_ids,
        custom,
    )


def _track_grid_snap_sig(
    sig: tuple[Any, ...],
    track: Track,
    tracks: Sequence[Track],
    chains: Sequence[ProcessingChain],
    sources: Sequence[SourceRecording],
) -> tuple[Any, ...]:
    return (
        sig[0],
        track.model_copy(deep=True),
        [t.model_copy(deep=True) for t in tracks],
        [c.model_copy(deep=True) for c in chains],
        [s.model_copy(deep=True) for s in sources],
        sig[5],
        sig[6],
    )


_GridCache = dict[str, tuple[tuple[Any, ...], TrackGrid | None]]


def _new_grid_cache() -> tuple[threading.Lock, _GridCache]:
    return threading.Lock(), {}


def _cached_track_grid(
    project: EpisodeProject, track: Track, clip_list: list[Clip]
) -> TrackGrid | None:
    lock, cache = scoped("cut_effects_grid_cache", _new_grid_cache)
    sig = _track_grid_sig(project, track, clip_list)
    with lock:
        if track.id in cache and cache[track.id][0] == sig:
            return cache[track.id][1]
    grid = track_grid(project, track, clip_list)
    snap_sig = _track_grid_snap_sig(
        sig, track, project.tracks, project.processing_chains, project.sources
    )
    with lock:
        cache[track.id] = (snap_sig, grid)
    return grid


def _new_placed_cache() -> tuple[threading.Lock, _PlacedCache]:
    return threading.Lock(), {}


def placed_before_and_after(
    before: EpisodeProject,
    candidate: EpisodeProject,
    track: Track,
    old_clips: Sequence[Clip],
    new_clips: Sequence[Clip],
    curve: str,
    defaults: dict[str, Any],
    *,
    place_fn: Callable[..., Any],
    has_raw_old: bool | None = None,
) -> tuple[list[PlacedSource], list[PlacedSource], tuple[Audio, str] | None]:
    """Return ``(old_placed, new_placed, before_plain)`` using a batch-scoped cache when active."""
    raw_old_present = (
        has_raw_old if has_raw_old is not None else bool(clips_for_track_readonly(before, track.id))
    )
    can_reuse_before = raw_old_present and before.track_by_id(track.id) == track
    before_plain: tuple[Audio, str] | None = None
    graphs: list[list[PlacedSource]] = []
    lock, cache = scoped("cut_effects_placed_cache", _new_placed_cache)
    for project, clips in ((before, old_clips), (candidate, new_clips)):
        if not clips:
            graphs.append([])
            continue
        clip_list = clips if isinstance(clips, list) else list(clips)
        micro_fade = shell_micro_fade_ms(clip_list, defaults)
        cache_key = (track.id, curve, micro_fade)
        ws_dir = project.meta.workspace_dir
        sources = project.sources
        tracks = project.tracks
        chains = project.processing_chains
        ignored = _ignored_regions_for(project)
        ignored_sig = _track_ignored_sig(ignored, clips)
        clips_sig = _clips_sig(clip_list)
        hit: tuple[Audio, list[PlacedSource]] | None = None
        with lock:
            for entry in cache.get(cache_key, ()):
                (
                    c_track,
                    c_tracks,
                    c_clips_sig,
                    c_sources,
                    c_chains,
                    c_ws,
                    c_ignored,
                    c_tree,
                    c_placed,
                ) = entry
                if (
                    c_ws == ws_dir
                    and c_ignored == ignored_sig
                    and c_clips_sig == clips_sig
                    and c_track == track
                    and c_tracks == tracks
                    and c_sources == sources
                    and c_chains == chains
                ):
                    hit = (c_tree, c_placed)
                    break
        if hit is not None:
            tree, placed = hit
        else:
            tree = place_fn(
                project,
                track,
                clip_list,
                # Both placement graphs use the same grid rule without a track effect chain.
                grid=_cached_track_grid(project, track, clip_list),
                micro_fade_ms=micro_fade,
                include_bodies=False,
                ignored_lookup=ignored,
            ).audio
            placed = placed_sources(tree, crossfade_curve=curve)
            snap_track = track.model_copy(deep=True)
            snap_tracks = [t.model_copy(deep=True) for t in tracks]
            snap_sources = [src.model_copy(deep=True) for src in sources]
            snap_chains = [ch.model_copy(deep=True) for ch in chains]
            with lock:
                bucket = cache.setdefault(cache_key, [])
                bucket.insert(
                    0,
                    (
                        snap_track,
                        snap_tracks,
                        clips_sig,
                        snap_sources,
                        snap_chains,
                        ws_dir,
                        ignored_sig,
                        tree,
                        placed,
                    ),
                )
                del bucket[2:]
        if project is before and can_reuse_before:
            before_plain = (tree, curve)
        graphs.append(list(placed))
    return graphs[0], graphs[1], before_plain
