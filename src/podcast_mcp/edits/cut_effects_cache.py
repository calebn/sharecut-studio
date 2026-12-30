"""Batch-scoped placement graph cache for ``edits/cut_effects.py``."""

from __future__ import annotations

import copy
import threading
from collections.abc import Callable, Sequence
from typing import Any

from podcast_mcp.edits.cut_placement import DuplicateSourceOccurrence
from podcast_mcp.engines.audio import Audio, PlacedSource, placed_sources
from podcast_mcp.engines.clips_ops import clips_for_track_readonly, shell_copy_clip
from podcast_mcp.engines.mute_regions import IgnoredWordRegions
from podcast_mcp.engines.track_grid import track_grid
from podcast_mcp.engines.track_placement import shell_micro_fade_ms
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.models.words_revision import words_revision
from podcast_mcp.util.batch_scope import scoped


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


def _clips_equal(a: Sequence[Clip], b: list[Clip]) -> bool:
    if a is b:
        return True
    if isinstance(a, list):
        return a == b
    return len(a) == len(b) and all(x == y for x, y in zip(a, b, strict=True))


_PlacedCacheEntry = tuple[
    Track,
    list[Track],
    list[Clip],
    list[Any],
    str,
    tuple[
        tuple[tuple[str, str | None], tuple[tuple[float, float, int, int, float | None], ...]], ...
    ],
    Audio,
    list[PlacedSource],
]
_PlacedCache = dict[tuple[str, str, int], list[_PlacedCacheEntry]]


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
        ignored = _ignored_regions_for(project)
        ignored_sig = _track_ignored_sig(ignored, clips)
        hit: tuple[Audio, list[PlacedSource]] | None = None
        with lock:
            for entry in cache.get(cache_key, ()):
                c_track, c_tracks, c_clips, c_sources, c_ws, c_ignored, c_tree, c_placed = entry
                if (
                    c_ws == ws_dir
                    and c_ignored == ignored_sig
                    and c_track == track
                    and c_tracks == tracks
                    and c_sources == sources
                    and _clips_equal(clips, c_clips)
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
                grid=track_grid(project, track, clip_list),
                micro_fade_ms=micro_fade,
                include_bodies=False,
                ignored_lookup=ignored,
            ).audio
            placed = placed_sources(tree, crossfade_curve=curve)
            snap_track = copy.deepcopy(track)
            snap_tracks = copy.deepcopy(tracks)
            snap_clips = [shell_copy_clip(clip) for clip in clips]
            snap_sources = [src.model_copy(deep=True) for src in sources]
            with lock:
                bucket = cache.setdefault(cache_key, [])
                bucket.insert(
                    0,
                    (
                        snap_track,
                        snap_tracks,
                        snap_clips,
                        snap_sources,
                        ws_dir,
                        ignored_sig,
                        tree,
                        placed,
                    ),
                )
                del bucket[2:]
        if project is before and can_reuse_before:
            before_plain = (tree, curve)
        graphs.append(placed)
    return graphs[0], graphs[1], before_plain
