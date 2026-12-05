from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from podcast_mcp.config.defaults import (
    DEFAULT_MICRO_FADE_MS,
    EffectiveConfig,
    join_micro_fade_ms,
)
from podcast_mcp.engines import room_tone
from podcast_mcp.engines.audio import (
    At,
    Audio,
    BoundaryClock,
    CrossfadeAudio,
    FrameTransform,
    MaskAudio,
    MixAudio,
    OffSpeakerAudio,
    RenderClock,
    RequestedExtent,
    SequenceAudio,
    SourceAudio,
    SourceMuteEnvelope,
    StoredFillFades,
    delay_frames,
    duration,
    fade_duration,
    postorder,
    rendered_sources,
    sources,
)
from podcast_mcp.engines.bleed_restore import RestoreSupport, active_restore_regions
from podcast_mcp.engines.clips_ops import (
    JOIN_GAP_TOLERANCE_SEC,
    MuteIndex,
    clips_for_track,
    crossfade_borrow_sec,
)
from podcast_mcp.engines.effect_filters import graph_rate
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.gate_fill import current_gate_fill_path
from podcast_mcp.engines.media_probe import audio_start_sec, probe_media
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.engines.mute_regions import (
    IgnoredWordRegions,
    mute_spans_for_source_window,
    room_tone_fills_for_source_window,
)
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.engines.render_clock import read_render_clock
from podcast_mcp.engines.room_tone_tiles import Tile, tile_span
from podcast_mcp.engines.session_timeline import clip_timeline_overlap_to_source
from podcast_mcp.engines.timed_pieces import TimingHole, expand_timed_pieces
from podcast_mcp.models import Clip, ClipJoinMode, EpisodeProject, FadeCurve, Track
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.process import run
from podcast_mcp.util.workspace_paths import resolve_under_workspace

if TYPE_CHECKING:
    from podcast_mcp.engines.bleed_gate import BleedGatePlan

RENDER_SEMANTICS_REV = 28
WINDOW_RENDER_SEMANTICS_REV = 3
_MAX_GRID_RATE = 192_000


def resolve_clip_audio_path(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
) -> Path:
    """Media file for a clip: sources[source_id] when set, else track.media.

    Resolved paths must stay under the project workspace.
    """
    return _source_audio_path(project, track, clip.source_id, owner=f"clip {clip.id}")


def _placement_source_path(
    project: EpisodeProject, track: Track, clip: Clip, paths: dict[str | None, Path]
) -> Path:
    """Resolve this source once within the caller's track placement pass."""
    path = paths.get(clip.source_id)
    if path is None:
        path = resolve_clip_audio_path(project, track, clip)
        paths[clip.source_id] = path
    return path


def _source_audio_path(
    project: EpisodeProject, track: Track, source_id: str | None, *, owner: str
) -> Path:
    if source_id:
        src = project.source_by_id(source_id)
        if src is None:
            raise CodedValueError(
                f"{owner} source_id {source_id!r} is not in sources[]. Re-ingest the source or fix the clip's source_id.",
                code="clip_source_missing",
            )
        path = resolve_under_workspace(project, src.path)
        if not path.is_file():
            raise FileNotFoundError(f"{owner} source {source_id!r} is missing: {path}")
        return path
    if not track.media:
        raise CodedValueError(
            f"track {track.id} has no media. Add media to that track first.",
            code="track_has_no_media",
        )
    return resolve_under_workspace(project, track.media.path)


def _tile_at(
    path: Path,
    tile: Tile,
    start_sec: float,
    *,
    clip_id: str,
    source_id: str | None,
    edge_in: float,
    edge_out: float,
    gain_db: float = 0.0,
    stored_fades: StoredFillFades | None = None,
) -> At:
    """A room-tone tile; a tile edge that blends into its neighbour ramps over the blend, any
    other edge takes ``edge_in`` / ``edge_out``."""
    return At(
        start_sec,
        SourceAudio(
            path=path,
            src_start=tile.source_start - tile.reach_in,
            src_end=tile.source_start + tile.length + tile.reach_out,
            fade_in_sec=2 * tile.reach_in if tile.reach_in > 0 else edge_in,
            fade_out_sec=2 * tile.reach_out if tile.reach_out > 0 else edge_out,
            clip_id=clip_id,
            source_id=source_id,
            is_fill=True,
            reach_in=tile.reach_in,
            reach_out=tile.reach_out,
            gain_db=gain_db,
            stored_fill_fades=stored_fades,
        ),
    )


def _fill_source_path(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    source_id: str | None,
    paths: dict[str | None, Path],
) -> Path:
    path = paths.get(source_id)
    if path is None:
        path = _source_audio_path(project, track, source_id, owner=f"clip {clip.id} fill")
        paths[source_id] = path
    return path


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
                _tile_at(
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
                stored_fades = StoredFillFades(whole_end - whole_start, elapsed, edge_in, edge_out)
            tiles.append(
                _tile_at(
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


def _hole_fill_paths(project: EpisodeProject, track: Track) -> dict[Path, None]:
    paths = {_source_audio_path(project, track, None, owner=f"track {track.id}"): None}
    bed = project.source_by_id(room_tone.room_tone_source_id(track.id)) if track.room_tone else None
    if bed is not None:
        paths[resolve_under_workspace(project, bed.path)] = None
    return paths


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
    if track.room_tone is None and not room_tone.read_room_tone_pool(project, track.id):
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
    if isinstance(pick, room_tone.RecordedBedSample):
        path, source_id, lo, hi = pick.path, pick.source_id, pick.start, pick.end
    elif isinstance(pick, room_tone.OwnQuietSample):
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
            stored_fades = StoredFillFades(
                whole_end - whole_start,
                elapsed,
                2 * whole.reach_in if whole.reach_in else fade,
                2 * whole.reach_out if whole.reach_out else fade,
            )
        ats.append(
            _tile_at(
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


def gate_fill_paths(project: EpisodeProject, track: Track, paths: list[Path]) -> list[Path | None]:
    """The track's gate fill for each clip path over its own media, else None (#1111)."""
    fill = current_gate_fill_path(project, track)
    if fill is None or track.media is None:
        return [None] * len(paths)
    primary = resolve_under_workspace(project, track.media.path).resolve()
    return [fill if same_recording(path, primary) else None for path in paths]


def timeline_duration_sec(project: EpisodeProject) -> float:
    end = project.timeline.duration_sec or 0.0
    for clip in project.clips:
        end = max(end, clip.timeline_end)
    if end > 0:
        return end
    for track in project.tracks:
        if track.media and track.media.duration_sec:
            end = max(end, track.media.duration_sec)
    return end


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


def restore_applies(project: EpisodeProject, track: Track, *, gated: bool | None = None) -> bool:
    """Whether the render adds a bleed-restore step after the track's tree.

    ``gated`` overrides the track's transcript gate. Pass False to leave the gate off.
    """
    gated = track.transcript_gate if gated is None else gated
    return any(
        clip.track_id == track.id
        and (gated or clip.off_speaker_mute_regions)
        and clip.bleed_restore
        and clip.bleed_restore.regions
        for clip in project.clips
    )


def _restore_dependencies(project: EpisodeProject, track: Track, *, defaults: EffectiveConfig):
    if restore_applies(project, track):
        from podcast_mcp.engines.play_audit import RenderDependencies

        return RenderDependencies.capture(project, track.id, defaults=defaults)
    return None


def _require_segment_sources(project: EpisodeProject, track: Track, clips: list[Clip]) -> None:
    if track.media:
        return
    for clip in clips:
        if clip.segment_ref is None:
            continue
        source = project.source_by_id(clip.source_id) if clip.source_id else None
        try:
            present = source is not None and resolve_under_workspace(project, source.path).is_file()
        except (ValueError, OSError):
            present = False
        if not present:
            raise CodedValueError(
                f"segment lane {track.id!r}: the source for clip {clip.id!r} is missing. "
                "Re-insert the segment or restore its audio file.",
                code="segment_source_missing",
            )


def render_track_from_timeline(
    project: EpisodeProject,
    track: Track,
    output_path: Path,
    defaults: dict,
    *,
    engine: FFmpegEngine | None = None,
) -> Path:
    dependencies = _restore_dependencies(project, track, defaults=defaults)
    eng = engine or FFmpegEngine()

    track_clips = clips_for_track(project, track.id)
    _require_segment_sources(project, track, track_clips)
    if not track_clips and track.timeline_empty:
        return eng.silence(
            output_path, max(0.05, project.timeline.duration_sec or timeline_duration_sec(project))
        )
    if not track_clips:
        if not track.media:
            raise CodedValueError(
                f"track {track.id} has no media. Add media to that track first.",
                code="track_has_no_media",
            )
        probe = eng.probe(resolve_under_workspace(project, track.media.path))
        track_clips = [
            Clip(
                id=f"clip_{track.id}_full",
                track_id=track.id,
                source_start=0.0,
                source_end=probe.require_duration_sec(),
                timeline_start=0.0,
            )
        ]

    crossfade_curve = str(defaults.get("render", {}).get("crossfade_curve", "tri"))
    chain = next((c for c in project.processing_chains if c.track_id == track.id), None)
    env = project.volume_envelope_for(track.id)
    af = eng.build_track_filter(chain, env)

    _render_placed_track(
        project,
        track,
        track_clips,
        output_path,
        eng=eng,
        af=af,
        crossfade_curve=crossfade_curve,
        dependencies=dependencies,
        defaults=defaults,
    )
    return output_path


def unfiltered_audio_decline(project: EpisodeProject, track: Track) -> str | None:
    """Return the reason the track's render adds a step after its tree, or None if it adds none."""
    if not track.media or not clips_for_track(project, track.id):
        return "empty"
    envelope = project.volume_envelope_for(track.id)
    if envelope and envelope.points:
        return "envelope"
    if restore_applies(project, track, gated=False):
        return "bleed_restore"
    return None


def unfiltered_track_audio(
    project: EpisodeProject, track: Track, defaults: EffectiveConfig
) -> tuple[Audio, str] | None:
    """Return the tree that ``render_track_from_timeline`` renders, with its crossfade curve.

    Return None if that render, with the gate off and the chain left out, adds a filter or
    restore step after the tree.
    """
    if unfiltered_audio_decline(project, track) is not None:
        return None
    curve = str(defaults.get("render", {}).get("crossfade_curve", "tri"))
    clips = clips_for_track(project, track.id)
    # No engine: this runs on track_evidence cache hits, which must not resolve FFmpeg.
    grid = track_grid(project, track, clips)
    return (
        placed_track_audio(
            project, track, clips, grid=grid, micro_fade_ms=shell_micro_fade_ms(clips, defaults)
        ).audio,
        curve,
    )


@dataclass(frozen=True)
class TrackGrid:
    """One integer sample grid for every clip of a track, so a window and the stem agree (#2456).

    ``atrim`` rounds a piece's start and end separately, so pieces cut from float seconds
    drift from ``timeline_start * rate`` and drift differently in a window. Placing every
    clip on whole samples, with source times from ``MediaSeek.sample_time``, makes a joined
    run's pieces sum to the clip edges exactly, whichever clip the render starts at.
    """

    rate: int
    seeks: Mapping[Path, MediaSeek]

    def frame(self, seconds: float) -> int:
        return delay_frames(seconds, self.rate)

    def source_frame(self, path: Path, seconds: float) -> int:
        return self.seeks[path].first_sample(seconds, self.rate)

    def source_time(self, path: Path, frame: int) -> float:
        return self.seeks[path].sample_time(frame, self.rate)


def track_grid(
    project: EpisodeProject,
    track: Track,
    clips: list[Clip],
    eng: FFmpegEngine | None = None,
    *,
    window: tuple[float, float] | None = None,
    forced_rate: int | None = None,
) -> TrackGrid | None:
    """Choose the sample grid for a track's stem and its windows.

    If ``graph_rate`` supplies ``forced_rate``, FFmpeg resamples every recording
    before ``atrim``. The grid uses that rate even for mixed-rate recordings.

    Otherwise, the grid uses a rate shared by the recordings and fills.
    Return None when rates differ, a required rate is unavailable, or the
    rate exceeds the grid limit. The render then uses float placement with
    sample-rounded delays. Errors from ``audio_start_sec`` propagate.

    A ``window`` limits the seek table. Without a forced rate, the rate check
    also considers clips outside the window so the window and stem use the
    same placement rule. Without ``eng``, use the shared ``audio_start_sec``
    probe for the container lead.
    """
    lead_of = eng.audio_start_sec if eng is not None else audio_start_sec
    # The grid-or-float choice reads every clip of the track, so a window takes the same
    # placement rule as the stem; only the seek table is limited to the window's clips. A
    # clip outside the window that the window never reads (missing or unprobeable file) is
    # skipped: the stem reports it, and the window renders without it.
    recordings: dict[Path, None] = {}
    others: dict[Path, None] = {}
    optional: dict[Path, None] = {}
    source_paths: dict[str | None, Path] = {}
    for clip in clips:
        inside = window is None or (
            clip.timeline_end > window[0] and clip.timeline_start < window[1]
        )
        found: dict[Path, None] = {}
        try:
            path = _placement_source_path(project, track, clip, source_paths)
            found[path] = None
            if (fill := gate_fill_paths(project, track, [path])[0]) is not None:
                found[fill] = None
            if clip.timing is not None and any(step.delta_sec > 0 for step in clip.timing.steps):
                found.update(_hole_fill_paths(project, track))
            for region in clip.mute_regions:
                if region.fill is not None:
                    owner = f"clip {clip.id} fill"
                    found[
                        _source_audio_path(project, track, region.fill.source_id, owner=owner)
                    ] = None
        except (FileNotFoundError, CodedValueError):
            if inside:
                raise
            continue
        if inside:
            recordings[path] = None
            others.update({fill_path: None for fill_path in found if fill_path != path})
        else:
            optional.update(found)

    def seeks() -> dict[Path, MediaSeek]:
        return {path: MediaSeek.at(0.0, lead_sec=lead_of(path)) for path in recordings}

    if forced_rate is not None:
        return TrackGrid(forced_rate, seeks())
    rates = set()
    for path in (*recordings, *others, *optional):
        probe = probe_media(path)
        if probe is None:
            if path in optional and path not in recordings and path not in others:
                continue
            return None
        rates.add(probe.sample_rate)
    if len(rates) != 1:
        return None
    rate = rates.pop()
    if rate > _MAX_GRID_RATE:
        return None
    return TrackGrid(rate, seeks())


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
        body_duration = to_units(duration(body))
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
    return _PlacedTrack(
        MixAudio(ats[0], tuple(ats[1:])),
        extent,
        tuple(
            ((item.clip.id, item.piece), item.content.body)
            for item in prepared
            if item.content is not None and item.content.body is not None and item.piece >= 0
        ),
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
    source_paths: dict[str | None, Path],
) -> tuple[
    list[tuple[float, float, tuple[float, float] | None]],
    list[tuple[int, int, int] | None],
    list[float],
    list[float],
]:
    """Each clip's span in the window (or whole), its grid cell, and the blends and borrows."""
    spans: list[tuple[float, float, tuple[float, float] | None]] = []
    cells: list[tuple[int, int, int] | None] = []
    for clip in sorted_clips:
        if grid is None:
            timeline_start = max(window[0], clip.timeline_start) if window else clip.timeline_start
            timeline_end = min(window[1], clip.timeline_end) if window else clip.timeline_end
            spans.append(
                (
                    timeline_start,
                    timeline_end,
                    clip_timeline_overlap_to_source(clip, timeline_start, timeline_end)
                    if window
                    else (clip.source_start, clip.source_end),
                )
            )
            continue
        first, last = grid.frame(clip.timeline_start), grid.frame(clip.timeline_end)
        start, end = first, last
        if window:
            start, end = max(first, origin_frame), min(last, grid.frame(window[1]))
        if end <= start:
            spans.append((start / grid.rate, end / grid.rate, None))
            cells.append(None)
            continue
        path = _placement_source_path(project, track, clip, source_paths)
        source_origin = grid.source_frame(path, clip.source_start) + start - first
        cells.append((start, end, source_origin))
        spans.append(
            (
                start / grid.rate,
                end / grid.rate,
                (
                    grid.source_time(path, source_origin),
                    grid.source_time(path, source_origin + end - start),
                ),
            )
        )
    timeline_spans = [(start, end) if source is not None else None for start, end, source in spans]
    blends, borrow = _crossfade_borrows(project, sorted_clips, timeline_spans, grid, mutes)
    return spans, cells, blends, borrow


def _crossfade_borrows(
    project: EpisodeProject,
    clips: list[Clip],
    spans: list[tuple[float, float] | None],
    grid: TrackGrid | None,
    mutes: MuteIndex,
) -> tuple[list[float], list[float]]:
    blends = [0.0] * len(clips)
    borrow = [0.0] * len(clips)
    for index in range(1, len(clips)):
        left, right = clips[index - 1], clips[index]
        blends[index] = crossfade_borrow_sec(project, left, right, mutes)
        left_span, right_span = spans[index - 1], spans[index]
        if (
            blends[index] > 0
            and left_span is not None
            and right_span is not None
            and left_span[1] >= left.timeline_end - 1e-4
            and right_span[0] <= right.timeline_start + 1e-4
        ):
            borrow[index] = min(
                blends[index], left_span[1] - left_span[0], right_span[1] - right_span[0]
            )
            if grid:
                borrow[index] = grid.frame(borrow[index]) / grid.rate
    return blends, borrow


def _stem_borrows(
    project: EpisodeProject, clips: list[Clip], grid: TrackGrid | None, mutes: MuteIndex
) -> list[float]:
    """Borrow lengths on the full timeline, without seeking any clip's recording."""
    spans: list[tuple[float, float] | None] = []
    for clip in clips:
        if grid is None:
            spans.append((clip.timeline_start, clip.timeline_end))
        else:
            start, end = grid.frame(clip.timeline_start), grid.frame(clip.timeline_end)
            spans.append((start / grid.rate, end / grid.rate) if end > start else None)
    _, borrow = _crossfade_borrows(project, clips, spans, grid, mutes)
    return borrow


def _stem_leaf_bounds(
    clip: Clip,
    borrow: list[float],
    index: int,
    grid: TrackGrid | None,
    src: Path,
) -> tuple[float, float]:
    """The source range clip ``index`` plays in the whole stem, borrowed blends included."""
    borrow_in = borrow[index]
    borrow_out = borrow[index + 1] if index + 1 < len(borrow) else 0.0
    if grid is not None:
        source_origin = grid.source_frame(src, clip.source_start)
        length = grid.frame(clip.timeline_end) - grid.frame(clip.timeline_start)
        return (
            grid.source_time(src, source_origin - grid.frame(borrow_in)),
            grid.source_time(src, source_origin + length + grid.frame(borrow_out)),
        )
    return clip.source_start - borrow_in, clip.source_end + borrow_out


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
    bypass_regions: dict[str, tuple[tuple[float, float], ...]] | None = None,
    micro_fade_ms: int = DEFAULT_MICRO_FADE_MS,
) -> _PlacedTrack:
    """Build the exact source, envelope and placement graph without rendering or saving."""
    micro_fade_ms = max(0, micro_fade_ms)
    sorted_clips, holes, pieces = expand_timed_pieces(sorted_clips, micro_fade_ms=micro_fade_ms)
    prepared: list[_PreparedClip] = []
    ignored_lookup = IgnoredWordRegions(project)
    clock_origin = window[0] if window else 0.0
    origin_frame = grid.frame(window[0]) if grid and window else 0
    mutes = MuteIndex(project)
    source_paths: dict[str | None, Path] = {}
    fill_paths: dict[str | None, Path] = {}
    spans, cells, blends, borrow = _spans_and_borrow(
        project, track, sorted_clips, grid, window, origin_frame, mutes, source_paths
    )
    stem_borrow: list[float] | None = None
    gap_in, gap_out = edges_facing_gaps(sorted_clips)
    for index, clip in enumerate(sorted_clips):
        timeline_start, timeline_end, source_bounds = spans[index]
        if source_bounds is None:
            prepared.append(_PreparedClip(clip, None, piece=pieces[index]))
            continue
        borrow_in = borrow[index]
        borrow_out = borrow[index + 1] if index + 1 < len(sorted_clips) else 0.0
        src = _placement_source_path(project, track, clip, source_paths)
        if grid and (cell := cells[index]):
            start, end, source_origin = cell
            source_start = grid.source_time(src, source_origin - grid.frame(borrow_in))
            source_end = grid.source_time(src, source_origin + end - start + grid.frame(borrow_out))
            placed_start = (start - origin_frame) / grid.rate
            placed_end = (end - origin_frame) / grid.rate
        else:
            source_start, source_end = source_bounds
            source_start -= borrow_in
            source_end += borrow_out
            placed_start, placed_end = timeline_start - clock_origin, timeline_end - clock_origin
        fill = gate_fill_paths(project, track, [src])[0]
        ignored = ignored_lookup.for_clip(clip)
        prev = sorted_clips[index - 1] if index else None
        nxt = sorted_clips[index + 1] if index + 1 < len(sorted_clips) else None
        if timeline_start > clip.timeline_start + 1e-4:
            fade_in_sec = 0.0
        elif gap_in[index]:
            fade_in_sec = _gap_edge_fade(clip.fade_in_ms, clip, micro_fade_ms)
        else:
            fade_in_sec = _segment_fade_in(prev, clip, first=True, blended=blends[index] > 0)
        if timeline_end < clip.timeline_end - 1e-4:
            fade_out_sec = 0.0
        elif gap_out[index]:
            fade_out_sec = _gap_edge_fade(clip.fade_out_ms, clip, micro_fade_ms)
        else:
            fade_out_sec = _segment_fade_out(
                clip, nxt, last=True, blended=index + 1 < len(blends) and blends[index + 1] > 0
            )
        leaf = SourceAudio(
            path=src,
            src_start=source_start,
            src_end=source_end,
            fade_in_sec=fade_in_sec,
            fade_out_sec=fade_out_sec,
            fade_in_curve=clip.fade_in_curve if fade_in_sec > 0 else FadeCurve.LINEAR,
            fade_out_curve=clip.fade_out_curve if fade_out_sec > 0 else FadeCurve.LINEAR,
            mute_spans=mute_spans_for_source_window(clip, source_start, source_end, extra=ignored),
            fill_path=fill,
            gain_db=clip.gain_db,
            clip_id=clip.id,
            piece=pieces[index],
            source_id=clip.source_id,
            reach_in=borrow_in,
            reach_out=borrow_out,
        )
        stem_span = None
        if window and any(region.fill is not None for region in clip.mute_regions):
            if stem_borrow is None:
                stem_borrow = _stem_borrows(project, sorted_clips, grid, mutes)
            stem_span = _stem_leaf_bounds(clip, stem_borrow, index, grid, src)
        tiles = _room_tone_under_mutes(
            project,
            track,
            clip,
            source_start,
            source_end,
            stem_span=stem_span,
            grid=grid,
            gain_db=clip.gain_db,
            fill_paths=fill_paths,
        )
        body: Audio = MixAudio(At(0.0, leaf), tuple(tiles)) if tiles else leaf
        if clip.off_speaker_mute_regions:
            body = OffSpeakerAudio(
                body,
                leaf,
                tuple(
                    SourceMuteEnvelope(
                        r.start_s, r.end_s, r.fade_out_ms / 1000, r.fade_in_ms / 1000
                    )
                    for r in clip.off_speaker_mute_regions
                ),
                (bypass_regions or {}).get(clip.id, ()),
            )
        if removed_regions and clip.id in removed_regions:
            windows = tuple(
                (start, end)
                for start, end in removed_regions[clip.id]
                if start < source_end and end > source_start
            )
            if windows:
                clock, first_frame, source_rate, transforms = (mask_clocks or {})[
                    clip.id, pieces[index]
                ]
                body = MaskAudio(
                    body, source_start, windows, clock, first_frame, source_rate, transforms
                )
        prepared.append(
            _PreparedClip(
                clip,
                _ClipContent(placed_start, placed_end, body),
                borrow_in,
                pieces[index],
            )
        )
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
    window_length = None
    if window:
        window_length = (
            (grid.frame(window[1]) - origin_frame) / grid.rate if grid else window[1] - window[0]
        )
    return _place_clips(prepared, window_length=window_length, rate=grid.rate if grid else None)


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


def _render_placed_track(
    project: EpisodeProject,
    track: Track,
    sorted_clips: list[Clip],
    output_path: Path,
    *,
    eng: FFmpegEngine,
    af: str,
    crossfade_curve: str = "tri",
    window: tuple[float, float] | None = None,
    staging_gain_db: float = 0.0,
    dependencies=None,
    defaults: EffectiveConfig,
) -> TrackGrid | None:
    grid = track_grid(project, track, sorted_clips, eng, window=window, forced_rate=graph_rate(af))
    placed = placed_track_audio(
        project,
        track,
        sorted_clips,
        grid=grid,
        window=window,
        micro_fade_ms=shell_micro_fade_ms(sorted_clips, defaults),
    )
    start, end = window or (0.0, timeline_duration_sec(project))
    removed: dict[str, tuple[tuple[float, float], ...]] = {}
    clips = {clip.id: clip for clip in sorted_clips}
    if dependencies is not None:
        with batch_scope():
            for source in sources(placed.audio):
                if source.is_fill or source.clip_id is None:
                    continue
                regions = active_restore_regions(clips[source.clip_id], source.path)
                if any(lo < source.src_end and hi > source.src_start for lo, hi in regions):
                    removed[source.clip_id] = regions
        dependencies.validate(project, track.id, defaults=defaults)

    from podcast_mcp.engines.transcript_gated_play import (
        apply_bleed_gate_plan,
        apply_restored_bleed_gate_plan,
        apply_track_transcript_gate,
        build_bleed_gate_plan,
    )

    automatic = bool(removed) and any(
        clips[clip_id].off_speaker_mute_regions for clip_id in removed
    )
    if removed and track.transcript_gate:
        plan = build_bleed_gate_plan(project, track.id, defaults=defaults)
    elif automatic:
        from podcast_mcp.engines.bleed_gate import BleedGatePlan

        plan = BleedGatePlan()
    else:
        plan = None

    def render(audio: Audio, target: Path, clock_path: Path | None = None) -> None:
        temporary = target.with_suffix(".render_tmp.wav") if staging_gain_db else target
        try:
            options = {"clock_path": clock_path} if clock_path is not None else {}
            eng.render_timeline(
                temporary,
                audio,
                af,
                crossfade_curve=crossfade_curve,
                requested_extent=placed.extent,
                **options,
            )
            if staging_gain_db:
                eng.apply_gain(temporary, target, staging_gain_db)
        finally:
            if temporary != target:
                temporary.unlink(missing_ok=True)

    if plan is not None and (plan.attenuation_spans or automatic):
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".bleed-restore-", dir=output_path.parent) as directory:
            authored = Path(directory) / "authored.wav"
            whole = Path(directory) / "whole.wav"
            without = Path(directory) / "without.wav"
            whole_clock_path = Path(directory) / "whole-clock.json"
            without_clock_path = Path(directory) / "without-clock.json"
            dependencies.validate(project, track.id, defaults=defaults)
            render(placed.audio, authored if automatic else whole, whole_clock_path)
            if automatic:
                dependencies.validate(project, track.id, defaults=defaults)
                bypassed = placed_track_audio(
                    project,
                    track,
                    sorted_clips,
                    grid=grid,
                    window=window,
                    bypass_regions=removed,
                    micro_fade_ms=shell_micro_fade_ms(sorted_clips, defaults),
                )
                bypass_clock_path = Path(directory) / "bypass-clock.json"
                render(bypassed.audio, whole, bypass_clock_path)
                if read_render_clock(bypass_clock_path) != read_render_clock(whole_clock_path):
                    raise CodedValueError(
                        "Bleed Restore automatic clocks differ", code="bleed_restore_clock_invalid"
                    )
            dependencies.validate(project, track.id, defaults=defaults)
            clock = read_render_clock(whole_clock_path)
            rendered = rendered_sources(placed.audio, clock)
            supports: list[RestoreSupport] = []
            primary = {}
            for rendered_source in rendered:
                if rendered_source.source.is_fill or rendered_source.source.clip_id not in removed:
                    continue
                primary[rendered_source.source.clip_id, rendered_source.source.piece] = (
                    rendered_source
                )
                rate = rendered_source.source_sample_rate
                for lo, hi in removed[rendered_source.source.clip_id]:
                    if (
                        lo >= rendered_source.source.src_end
                        or hi <= rendered_source.source.src_start
                    ):
                        continue
                    supports.append(
                        RestoreSupport(
                            saved_first_frame=math.ceil(lo * rate),
                            saved_last_frame=math.ceil(hi * rate),
                            active_first_frame=max(
                                math.ceil(lo * rate), rendered_source.source_first_frame
                            ),
                            active_last_frame=min(
                                math.ceil(hi * rate), rendered_source.source_last_frame
                            ),
                            source_first_frame=rendered_source.source_first_frame,
                            source_rate=rate,
                            placement_frame=rendered_source.frame(
                                rendered_source.source_first_frame
                            ),
                            placement_rate=clock.nodes[-1].consumer.sample_rate,
                            timeline_origin_sec=start,
                            transforms=rendered_source.transforms,
                        )
                    )
            output_rate = clock.output.sample_rate
            late_affected = any(
                max(
                    s.output_frame(s.active_first_frame, output_rate),
                    math.ceil(lo * output_rate),
                    round(start * output_rate),
                )
                < min(
                    s.output_frame(s.active_last_frame, output_rate),
                    math.ceil(hi * output_rate),
                    round(end * output_rate),
                )
                for s in supports
                for lo, hi in plan.attenuation_spans
            )
            if late_affected:
                node_indices = {id(node): i for i, node in enumerate(postorder(placed.audio))}
                mask_clocks = {}
                for key, body in placed.bodies:
                    if key not in primary:
                        continue
                    body_index = node_indices[id(body)]
                    body_nodes = [
                        node for node in postorder(body) if not isinstance(node, MaskAudio)
                    ]
                    first_node = body_index + 1 - len(body_nodes)
                    first_leaf = sum(
                        isinstance(node, SourceAudio)
                        for node in list(postorder(placed.audio))[:first_node]
                    )
                    count = len(sources(body))
                    local_clock = RenderClock(
                        clock.trims[first_leaf : first_leaf + count],
                        clock.nodes[first_node : body_index + 1],
                        clock.seek_us[first_leaf : first_leaf + count],
                        clock.nodes[body_index].producer,
                        tuple(
                            (i - first_node, child, boundary)
                            for i, child, boundary in clock.delays
                            if first_node <= i <= body_index
                        ),
                    )
                    local_primary = next(
                        source
                        for source in rendered_sources(body, local_clock)
                        if not source.source.is_fill
                    )
                    mask_clocks[key] = (
                        clock.nodes[body_index],
                        primary[key].source_first_frame,
                        primary[key].source_sample_rate,
                        local_primary.transforms[:-1] if automatic else (),
                    )
                counterfactual = placed_track_audio(
                    project,
                    track,
                    sorted_clips,
                    grid=grid,
                    window=window,
                    removed_regions=removed,
                    mask_clocks=mask_clocks,
                    bypass_regions=removed if automatic else None,
                    micro_fade_ms=shell_micro_fade_ms(sorted_clips, defaults),
                )
                render(counterfactual.audio, without, without_clock_path)
                dependencies.validate(project, track.id, defaults=defaults)
                if read_render_clock(without_clock_path) != clock:
                    raise CodedValueError(
                        "Bleed Restore render clocks differ", code="bleed_restore_clock_invalid"
                    )
            if late_affected or automatic:
                apply_restored_bleed_gate_plan(
                    whole,
                    without if late_affected else None,
                    plan,
                    tuple(supports),
                    timeline_start=start,
                    timeline_end=end,
                    authored_path=authored if automatic else None,
                )
            else:
                apply_bleed_gate_plan(whole, plan, timeline_start=start, timeline_end=end)
            from podcast_mcp.util.atomic_file import publish_completed_file

            dependencies.validate(project, track.id, defaults=defaults)
            publish_completed_file(whole, output_path)
    else:
        if dependencies is None:
            render(placed.audio, output_path)
            if track.transcript_gate:
                apply_track_transcript_gate(
                    project,
                    track.id,
                    output_path,
                    timeline_start=start,
                    timeline_end=end,
                    defaults=defaults,
                )
        else:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(prefix=".bleed-restore-", dir=output_path.parent) as directory:
                baseline = Path(directory) / "baseline.wav"
                dependencies.validate(project, track.id, defaults=defaults)
                render(placed.audio, baseline)
                if track.transcript_gate:
                    apply_track_transcript_gate(
                        project,
                        track.id,
                        baseline,
                        timeline_start=start,
                        timeline_end=end,
                        defaults=defaults,
                    )
                from podcast_mcp.util.atomic_file import publish_completed_file

                dependencies.validate(project, track.id, defaults=defaults)
                publish_completed_file(baseline, output_path)
    return grid


def source_fill_mix_filter(
    engine: FFmpegEngine, source: Path, primary_label: str, fill_label: str
) -> str:
    fmt = engine.probe(source).sample_fmt
    restore = f",aformat=sample_fmts={fmt}" if fmt else ""
    return f"{primary_label}{fill_label}amix=inputs=2:normalize=0:duration=first{restore}"


@dataclass(frozen=True)
class SourceChainProcessing:
    recipe: str
    fill: Path | None
    gate: BleedGatePlan


def render_source_with_chain(
    project: EpisodeProject,
    track: Track,
    output_path: Path,
    *,
    engine: FFmpegEngine | None = None,
    selected_source_path: Path | None = None,
    processing: SourceChainProcessing | None = None,
    defaults: EffectiveConfig,
) -> Path:
    """Render FX + optional transcript gate on the full raw source (no timeline edits).

    Used for guest proxy media. Excludes envelope and gain - the client applies
    both (``gui/web/src/audio/gainCurve.ts``).
    A selected recording retains the track's FX, source gate, and fill eligibility.
    """
    if selected_source_path is not None:
        stored_path = str(selected_source_path)
    elif track.media is not None:
        stored_path = track.media.path
    else:
        raise CodedValueError(
            f"track {track.id} has no media. Add media to that track first.",
            code="track_has_no_media",
        )

    eng = engine or FFmpegEngine()
    src = resolve_under_workspace(project, stored_path)
    if not src.is_file():
        raise FileNotFoundError(f"source media missing for track {track.id}: {src}")

    chain = next((c for c in project.processing_chains if c.track_id == track.id), None)
    af = eng.build_track_filter(chain, None) if processing is None else processing.recipe
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fill = gate_fill_paths(project, track, [src])[0] if processing is None else processing.fill
    if fill is None:
        inputs = ["-i", str(src), "-map", "0:a:0", "-af", af if af else "anull"]
    else:
        graph = f"{source_fill_mix_filter(eng, src, '[0:a]', '[1:a]')},{af or 'anull'}"
        inputs = ["-i", str(src), "-i", str(fill), "-filter_complex", graph]
    cmd = [eng.ffmpeg, "-y", *inputs, "-acodec", "pcm_s16le", str(output_path)]
    run(cmd, check=True, capture_output=True)

    probe = eng.probe(output_path)
    if track.transcript_gate or processing is not None:
        from podcast_mcp.engines.transcript_gated_play import (
            apply_bleed_gate_plan,
            build_bleed_gate_plan,
        )

        plan = (
            build_bleed_gate_plan(project, track.id, source_clock=True, defaults=defaults)
            if processing is None
            else processing.gate
        )
        apply_bleed_gate_plan(
            output_path,
            plan,
            timeline_start=0.0,
            timeline_end=probe.duration_sec,
        )
    return output_path


_BLEND_WINDOW_MARGIN_SEC = 0.05


def _window_clear_of_blends(
    project: EpisodeProject,
    track: Track,
    clips: list[Clip],
    window: tuple[float, float],
    defaults: EffectiveConfig,
) -> tuple[float, float]:
    """``window`` widened so the render keeps crossing blends and timing-hole ramps (#4900).

    The stem plays a blend as one crossfade of the left clip's borrowed tail and the right
    clip's borrowed head. A window that cuts that crossfade cannot rebuild it from the part
    it keeps, so it renders from a little before the blend (or to a little after it) and
    keeps only its own samples. The margin keeps a rounded grid frame from shortening the
    borrow, and a widened edge that lands in another blend widens again. A widened edge
    that cuts into a clip's fade, or keeps too little of the clip for its other fade, moves
    to that clip's edge; an edge the caller chose keeps the window's local fades. Every
    move is outward, so the loop ends.
    """
    pieces, holes, _ordinals = expand_timed_pieces(
        sorted(clips, key=lambda clip: clip.timeline_start),
        micro_fade_ms=shell_micro_fade_ms(clips, defaults),
    )
    _spans, _cells, blends, borrow = _spans_and_borrow(
        project, track, pieces, None, None, 0, MuteIndex(project), {}
    )
    zones = [
        (
            pieces[index].timeline_start - borrow[index],
            pieces[index - 1].timeline_end + borrow[index],
        )
        for index in range(1, len(pieces))
        if borrow[index] > 0
    ]
    margin = _BLEND_WINDOW_MARGIN_SEC
    micro_fade_ms = shell_micro_fade_ms(clips, defaults)
    gap_in, gap_out = edges_facing_gaps(pieces)

    def fades(index: int) -> tuple[float, float]:
        # Each edge's fade as the whole-track placement gives it: none at a blended seam or
        # a cut join, the declick at least where the edge faces a short gap, else the
        # stored fade.
        piece = pieces[index]
        prev = pieces[index - 1] if index else None
        nxt = pieces[index + 1] if index + 1 < len(pieces) else None
        blended_out = index + 1 < len(blends) and blends[index + 1] > 0
        fade_in = (
            _gap_edge_fade(piece.fade_in_ms, piece, micro_fade_ms)
            if gap_in[index]
            else _segment_fade_in(prev, piece, first=True, blended=blends[index] > 0)
        )
        fade_out = (
            _gap_edge_fade(piece.fade_out_ms, piece, micro_fade_ms)
            if gap_out[index]
            else _segment_fade_out(piece, nxt, last=True, blended=blended_out)
        )
        return fade_in, fade_out

    # A hole's source ramps belong to its actual adjacent shells, even when
    # other clips sort between those shells. Retain enough source for FFmpeg's
    # half-segment fade cap without rendering the whole shell.
    hole_ramps = []
    if holes:
        indices = {id(piece): index for index, piece in enumerate(pieces)}
        for hole in holes.values():
            left, right = hole.left, hole.right
            fade_out = fade_duration(
                left.timeline_end - left.timeline_start, fades(indices[id(left)])[1]
            )
            fade_in = fade_duration(
                right.timeline_end - right.timeline_start, fades(indices[id(right)])[0]
            )
            if fade_out > 0:
                anchor = left.timeline_end
                hole_ramps.append(
                    (
                        anchor - fade_out,
                        anchor,
                        max(left.timeline_start, anchor - 2 * fade_out - margin),
                        anchor,
                    )
                )
            if fade_in > 0:
                anchor = right.timeline_start
                hole_ramps.append(
                    (
                        anchor,
                        anchor + fade_in,
                        anchor,
                        min(right.timeline_end, anchor + 2 * fade_in + margin),
                    )
                )

    start, end = window
    # Only an edge the blend rule has moved follows the fades: an edge the caller chose
    # keeps a window's own local fades, as every window render does (Rev 14).
    start_moved = end_moved = False
    moved = True
    while moved:
        moved = False
        for low, high, support_lo, support_hi in hole_ramps:
            if start >= high or end <= low:
                continue
            kept = min(end, support_hi) - max(start, support_lo)
            needed = min(support_hi - support_lo, 2 * (high - low))
            if start > low or end < high or kept < needed:
                if support_lo < start:
                    start, moved, start_moved = support_lo, True, True
                if support_hi > end:
                    end, moved, end_moved = support_hi, True, True
        for low, high in zones:
            # Within a margin either side: an edge half a frame from the blend rounds onto
            # a grid frame inside it and changes the borrow by one.
            if low - margin < start < high + margin and (wider := max(0.0, low - margin)) < start:
                start, moved, start_moved = wider, True, True
            if low - margin < end < high + margin and (wider := high + margin) > end:
                end, moved, end_moved = wider, True, True
        for index, piece in enumerate(pieces):
            fade_in, fade_out = fades(index)
            # A clip the window cuts plays no fade at the cut, and a fade at its kept edge is
            # capped at half of what it keeps, so a moved edge that cuts into a fade, or
            # keeps less than twice the other edge's fade, takes the whole clip. An edge with
            # no fade needs neither move.
            if (
                start_moved
                and piece.timeline_start < start < piece.timeline_end
                and (
                    (fade_in > 0 and start < piece.timeline_start + fade_in + margin)
                    or (fade_out > 0 and piece.timeline_end - start < 2 * fade_out + margin)
                )
            ):
                start, moved = piece.timeline_start, True
            if (
                end_moved
                and piece.timeline_start < end < piece.timeline_end
                and (
                    (fade_out > 0 and end > piece.timeline_end - fade_out - margin)
                    or (fade_in > 0 and end - piece.timeline_start < 2 * fade_in + margin)
                )
            ):
                end, moved = piece.timeline_end, True
    return start, end


def _keep_window_samples(
    eng: FFmpegEngine,
    wide_path: Path,
    wide_start: float,
    window: tuple[float, float],
    output_path: Path,
    grid: TrackGrid | None,
) -> None:
    """Crop the widened render with the same duration rule as direct placement."""
    rate = eng.probe(wide_path).sample_rate
    first = delay_frames(window[0], rate) - delay_frames(wide_start, rate)
    if grid is None:
        seconds = window[1] - window[0]
        filters = (
            f"atrim=start_sample={first},asetpts=PTS-STARTPTS,"
            f"apad=whole_dur={seconds},atrim=duration={seconds}"
        )
    else:
        count = delay_frames(window[1], rate) - delay_frames(window[0], rate)
        filters = (
            f"atrim=start_sample={first}:end_sample={first + count},asetpts=PTS-STARTPTS,"
            f"apad=whole_len={count}"
        )
    eng.filter_audio(wide_path, output_path, filters)


def render_track_segment(
    project: EpisodeProject,
    track_id: str,
    timeline_start: float,
    timeline_end: float,
    output_path: Path,
    defaults: dict,
    *,
    engine: FFmpegEngine | None = None,
) -> Path:
    """Render [timeline_start, timeline_end] with edits, chains, gaps, and gain.

    Timeline holes (``insert_gap`` / filler replace pads) must appear as silence
    in the output - same placement rules as full-stem ``render_track_from_timeline``.
    """
    if timeline_end <= timeline_start:
        raise CodedValueError(
            "timeline_end must be after timeline_start. Pick a timeline_end later than timeline_start.",
            code="range_end_before_start",
        )

    track = project.track_by_id(track_id)
    if not track:
        raise CodedValueError(
            f"track {track_id!r} not found or has no media", code="track_not_found"
        )
    dependencies = _restore_dependencies(project, track, defaults=defaults)
    track_clips = clips_for_track(project, track.id)
    _require_segment_sources(project, track, track_clips)
    if not track_clips and track.timeline_empty:
        return (engine or FFmpegEngine()).silence(output_path, timeline_end - timeline_start)
    if not track_clips:
        if not track.media:
            raise CodedValueError(
                f"track {track_id!r} not found or has no media", code="track_has_no_media"
            )
        primary = resolve_under_workspace(project, track.media.path)
        eng = engine or FFmpegEngine()
        probe = eng.probe(primary)
        track_clips = [
            Clip(
                id=f"clip_{track.id}_full",
                track_id=track.id,
                source_start=0.0,
                source_end=probe.require_duration_sec(),
                timeline_start=0.0,
            )
        ]
    else:
        eng = engine or FFmpegEngine()

    crossfade_curve = str(defaults.get("render", {}).get("crossfade_curve", "tri"))
    chain = next((c for c in project.processing_chains if c.track_id == track.id), None)
    env = project.volume_envelope_for(track.id)
    af = eng.build_track_filter(chain, env, timeline_origin_sec=timeline_start)

    if not any(
        clip.timeline_end > timeline_start and clip.timeline_start < timeline_end
        for clip in track_clips
    ):
        return eng.silence(output_path, timeline_end - timeline_start)

    window = (timeline_start, timeline_end)
    wide = _window_clear_of_blends(project, track, track_clips, window, defaults)
    if wide == window:
        _render_placed_track(
            project,
            track,
            track_clips,
            output_path,
            eng=eng,
            af=af,
            crossfade_curve=crossfade_curve,
            window=window,
            staging_gain_db=track.gain_db,
            dependencies=dependencies,
            defaults=defaults,
        )
        return output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".blend-window-", dir=output_path.parent) as directory:
        wide_path = Path(directory) / "wide.wav"
        grid = _render_placed_track(
            project,
            track,
            track_clips,
            wide_path,
            eng=eng,
            af=eng.build_track_filter(chain, env, timeline_origin_sec=wide[0]),
            crossfade_curve=crossfade_curve,
            window=wide,
            staging_gain_db=track.gain_db,
            dependencies=dependencies,
            defaults=defaults,
        )
        _keep_window_samples(eng, wide_path, wide[0], window, output_path, grid)
    return output_path
