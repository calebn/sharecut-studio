"""Room tone tiles under a clip's filled mutes and in a timing map's holes."""

from __future__ import annotations

from pathlib import Path

from podcast_mcp.engines import room_tone, room_tone_pick, room_tone_pool, room_tone_recorded_bed
from podcast_mcp.engines.audio import At, Audio, MixAudio, StoredFades
from podcast_mcp.engines.clip_sources import _fill_source_path
from podcast_mcp.engines.media_probe import audio_start_sec
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.engines.mute_regions import room_tone_fills_for_source_window
from podcast_mcp.engines.room_tone_tiles import Tile, tile_at, tile_span
from podcast_mcp.engines.timed_pieces import TimingHole
from podcast_mcp.engines.track_grid import TrackGrid
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.util.workspace_paths import source_audio_path as _source_audio_path


def _room_tone_under_mutes(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    src_start: float,
    src_end: float,
    *,
    stem_span: tuple[float, float] | None = None,
    grid: TrackGrid | None = None,
    gain_db: float = 0.0,
    fill_paths: dict[str | None, Path] | None = None,
) -> list[At]:
    """The room tone under ``clip``'s filled mutes in the source window ``[src_start, src_end]``.

    ``stem_span`` is the range the whole stem plays for this clip when the window cuts it: the
    tone is laid out over that range and cut to the window, so a window plays the stem's tiles
    (their count, length and order depend on the whole fill) rather than its own (#2498).
    """
    paths = {} if fill_paths is None else fill_paths
    if stem_span is not None:
        return _room_tone_cut_to_window(
            project, track, clip, src_start, src_end, stem_span, grid, gain_db, paths
        )
    seg_dur = src_end - src_start
    tiles: list[At] = []
    for env, fill in room_tone_fills_for_source_window(clip, src_start, src_end):
        path = _fill_source_path(project, track, clip, fill.source_id, paths)
        t, end = max(0.0, env.start), min(seg_dur, env.end)
        repeats = tile_span(fill.start_s, fill.end_s, end - t, seed_sec=fill.start_s)
        for index, tile in enumerate(repeats):
            last = index + 1 == len(repeats)
            tiles.append(
                tile_at(
                    path,
                    tile,
                    t - tile.reach_in,
                    clip_id=clip.id,
                    source_id=fill.source_id,
                    edge_in=env.fade_out_sec if t == env.start else 0.0,
                    edge_out=env.fade_in_sec if last and env.end <= seg_dur + 1e-6 else 0.0,
                    gain_db=gain_db,
                )
            )
            t += tile.length
    return tiles


def _room_tone_cut_to_window(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    src_start: float,
    src_end: float,
    stem_span: tuple[float, float],
    grid: TrackGrid | None,
    gain_db: float,
    paths: dict[str | None, Path],
) -> list[At]:
    stem_start, stem_end = stem_span
    stem_dur = stem_end - stem_start
    skip, length = src_start - stem_start, src_end - src_start
    tiles: list[At] = []
    for env, fill in room_tone_fills_for_source_window(clip, stem_start, stem_end):
        path = _fill_source_path(project, track, clip, fill.source_id, paths)
        t, end = max(0.0, env.start), min(stem_dur, env.end)
        repeats = tile_span(fill.start_s, fill.end_s, end - t, seed_sec=fill.start_s)
        for index, whole in enumerate(repeats):
            last = index + 1 == len(repeats)
            cut = _cut_tile(whole, t, skip, length, path, grid)
            t += whole.length
            if cut is None:
                continue
            tile, start_sec, cut_in, cut_out = cut
            edge_in = env.fade_out_sec if index == 0 and env.start >= 0 else 0.0
            edge_out = env.fade_in_sec if last and env.end <= stem_dur + 1e-6 else 0.0
            stored_fades = None
            if grid is not None and (cut_in or cut_out) and (edge_in or edge_out):
                seek = _tile_seek(path, grid)
                whole_start = whole.source_start - whole.reach_in
                whole_end = whole.source_start + whole.length + whole.reach_out
                elapsed = seek.first_sample(tile.source_start - tile.reach_in, grid.rate)
                elapsed -= seek.first_sample(whole_start, grid.rate)
                stored_fades = StoredFades(
                    whole_end - whole_start, elapsed / grid.rate, edge_in, edge_out
                )
            tiles.append(
                tile_at(
                    path,
                    tile,
                    start_sec,
                    clip_id=clip.id,
                    source_id=fill.source_id,
                    edge_in=edge_in if stored_fades is None and not cut_in else 0.0,
                    edge_out=edge_out if stored_fades is None and not cut_out else 0.0,
                    gain_db=gain_db,
                    stored_fades=stored_fades,
                )
            )
    return tiles


_CUT_EPS_SEC = 1e-9


def _tile_seek(path: Path, grid: TrackGrid) -> MediaSeek:
    return grid.seeks.get(path) or MediaSeek.at(0.0, lead_sec=audio_start_sec(path))


def _cut_tile(
    tile: Tile,
    offset: float,
    skip_sec: float,
    length_sec: float,
    path: Path,
    grid: TrackGrid | None,
    *,
    preserve_borrowed: bool = False,
) -> tuple[Tile, float, bool, bool] | None:
    """``tile`` (nominally at ``offset`` in the hole) cut to the hole's ``[skip, skip + length]``.

    Returns the tile as it plays inside the window, its start in the window, and whether its
    start and end were cut; None when the window misses it. A cut edge gives up the blend
    borrowed there, as a clip cut by a window does. On a grid the cut is made in whole frames
    from the frames the stem plays, so the window plays the stem's samples.
    """
    src_lo, src_hi = tile.source_start - tile.reach_in, tile.source_start + tile.length
    src_hi += tile.reach_out
    lo = offset - tile.reach_in
    if grid is None:
        hi = lo + (src_hi - src_lo)
        window_lo, window_hi = skip_sec, skip_sec + length_sec
        cut_in, cut_out = window_lo - lo > _CUT_EPS_SEC, hi - window_hi > _CUT_EPS_SEC
        seen_lo, seen_hi = (window_lo if cut_in else lo), (window_hi if cut_out else hi)
        new_lo = src_lo + (seen_lo - lo) if cut_in else src_lo
        new_hi = src_hi - (hi - seen_hi) if cut_out else src_hi
        start_sec = seen_lo - skip_sec
        if seen_hi - seen_lo <= _CUT_EPS_SEC:
            return None
    else:
        seek = _tile_seek(path, grid)
        first = grid.frame(lo)
        src = seek.first_sample(src_lo, grid.rate)
        size = seek.first_sample(src_hi, grid.rate) - src
        window_lo, window_hi = grid.frame(skip_sec), grid.frame(skip_sec) + grid.frame(length_sec)
        cut_in, cut_out = first < window_lo, first + size > window_hi
        seen_lo, seen_hi = max(first, window_lo), min(first + size, window_hi)
        if seen_hi <= seen_lo:
            return None
        new_lo = seek.sample_time(src + seen_lo - first, grid.rate) if cut_in else src_lo
        new_hi = seek.sample_time(src + seen_hi - first, grid.rate) if cut_out else src_hi
        start_sec = (seen_lo - window_lo) / grid.rate
        if preserve_borrowed and (cut_in or cut_out):
            # A clipped grid tile can contain only borrowed samples.
            return Tile(new_lo, new_hi - new_lo), start_sec, cut_in, cut_out
    if not (cut_in or cut_out):
        return tile, start_sec, False, False
    reach_in = 0.0 if cut_in else tile.reach_in
    reach_out = 0.0 if cut_out else tile.reach_out
    start, end = new_lo + reach_in, new_hi - reach_out
    if end - start <= _CUT_EPS_SEC:
        return None
    return Tile(start, end - start, reach_in, reach_out), start_sec, cut_in, cut_out


def _skipped_source_spans(
    project: EpisodeProject, track: Track, parent: Clip
) -> list[tuple[float, float]]:
    """Source the parent's negative steps skip; a hole's tone must not replay it."""
    if parent.timing is None or None not in project.equivalent_source_ids(
        track.id, parent.source_id
    ):
        return []
    return [(s.at, s.at - s.delta_sec) for s in parent.timing.steps if s.delta_sec < 0]


def _hole_room_tone(
    project: EpisodeProject,
    track: Track,
    hole: TimingHole,
    *,
    gap_sec: float,
    skip_sec: float,
    length_sec: float,
    micro_fade_ms: int,
    grid: TrackGrid | None,
) -> Audio | None:
    """The track's room tone for ``[skip, skip + length]`` of a ``gap_sec`` hole; the tone is
    laid out for the whole hole so a window plays the same samples as the stem.

    None is digital silence: a track with neither a recorded bed nor a pool is not measured at
    render time.
    """
    if track.room_tone is None and not room_tone_pool.read_room_tone_pool(project, track.id):
        return None
    at = hole.right.source_start
    pick = room_tone.room_tone_span(
        project,
        track.id,
        near_sec=at,
        near_source_id=hole.parent.source_id,
        duration_sec=gap_sec,
        avoid=_skipped_source_spans(project, track, hole.parent),
    )
    if isinstance(pick, room_tone_recorded_bed.RecordedBedSample):
        path, source_id, lo, hi = pick.path, pick.source_id, pick.start, pick.end
    elif isinstance(pick, room_tone_pick.OwnQuietSample):
        owner = f"clip {hole.parent.id} timing hole"
        path = _source_audio_path(project, track, None, owner=owner)
        source_id, lo, hi = None, pick.sample.start, pick.sample.end
    else:
        return None
    fade = micro_fade_ms / 1000.0
    ats: list[At] = []
    offset = 0.0
    for whole in tile_span(lo, hi, gap_sec, seed_sec=at):
        cut = _cut_tile(whole, offset, skip_sec, length_sec, path, grid, preserve_borrowed=True)
        offset += whole.length
        if cut is None:
            continue
        tile, start_sec, cut_in, cut_out = cut
        stored_fades = None
        if grid is not None and (cut_in or cut_out):
            seek = _tile_seek(path, grid)
            whole_start = whole.source_start - whole.reach_in
            whole_end = whole.source_start + whole.length + whole.reach_out
            elapsed = seek.first_sample(tile.source_start, grid.rate)
            elapsed -= seek.first_sample(whole_start, grid.rate)
            stored_fades = StoredFades(
                whole_end - whole_start,
                elapsed / grid.rate,
                2 * whole.reach_in if whole.reach_in else fade,
                2 * whole.reach_out if whole.reach_out else fade,
            )
        ats.append(
            tile_at(
                path,
                tile,
                start_sec,
                clip_id=hole.parent.id,
                source_id=source_id,
                edge_in=0.0 if cut_in or stored_fades is not None else fade,
                edge_out=0.0 if cut_out or stored_fades is not None else fade,
                gain_db=hole.parent.gain_db,
                stored_fades=stored_fades,
            )
        )
    return MixAudio(ats[0], tuple(ats[1:])) if ats else None
