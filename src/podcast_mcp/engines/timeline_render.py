from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines import debleed_pipeline
from podcast_mcp.engines.audio import Audio, delay_frames, edge_fades
from podcast_mcp.engines.clip_sources import gate_fill_paths
from podcast_mcp.engines.clips_ops import MuteIndex, clips_for_track
from podcast_mcp.engines.effect_filters import graph_rate
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.mono_downmix import fill_channels, track_channels
from podcast_mcp.engines.timed_pieces import expand_timed_pieces
from podcast_mcp.engines.track_grid import TrackGrid, track_grid
from podcast_mcp.engines.track_placement import (
    _spans_and_borrow,
    placed_track_audio,
    played_fades,
    shell_micro_fade_ms,
)
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import run
from podcast_mcp.util.workspace_paths import raise_if_freed, resolve_under_workspace

if TYPE_CHECKING:
    from podcast_mcp.engines.play_audit import RenderDependencies
    from podcast_mcp.engines.timed_pieces import TimingHole


# 32: recordings with different channels on one track play at their own levels (#1449).
RENDER_SEMANTICS_REV = 32
WINDOW_RENDER_SEMANTICS_REV = 4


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


def heard_duration_sec(project: EpisodeProject) -> float:
    """How long the mix is: ``timeline_duration_sec`` without the tracks that are muted."""
    ends = [0.0]
    for track in project.tracks:
        if track.muted:
            continue
        lane = clips_for_track(project, track.id)
        if not lane and track.media:
            # An emptied lane is silence as long as the timeline, and the mix holds it.
            whole = project.timeline if track.timeline_empty else track.media
            ends.append(whole.duration_sec or 0.0)
        ends.extend(clip.timeline_end for clip in lane)
    return max(ends) or timeline_duration_sec(project)


def restore_applies(project: EpisodeProject, track: Track, *, gated: bool | None = None) -> bool:
    """Whether pre-compression de-bleed has active clip restore bypass regions."""
    del gated
    return debleed_pipeline.track_has_active_restore(project, track)


def _restore_dependencies(
    project: EpisodeProject, track: Track, *, defaults: EffectiveConfig
) -> RenderDependencies | None:
    if restore_applies(project, track):
        from podcast_mcp.engines.play_audit import RenderDependencies

        return RenderDependencies.capture(project, track.id, defaults=defaults)
    return None


def _require_segment_sources(project: EpisodeProject, track: Track, clips: list[Clip]) -> None:
    if track.media:
        return
    for clip in clips:
        source = project.source_by_id(clip.source_id) if clip.source_id else None
        if source is None and clip.segment_ref is None:
            continue
        try:
            path = resolve_under_workspace(project, source.path) if source is not None else None
            present = path is not None and path.is_file()
        except (ValueError, OSError):
            path, present = None, False
        if path is not None:
            raise_if_freed(project, path, f"track {track.id}")
        if not present:
            again = "Re-insert the segment or restore" if clip.segment_ref else "Restore"
            raise CodedValueError(
                f"segment lane {track.id!r}: the source for clip {clip.id!r} is missing. "
                f"{again} its audio file.",
                code="segment_source_missing",
            )


def render_track_from_timeline(
    project: EpisodeProject,
    track: Track,
    output_path: Path,
    defaults: EffectiveConfig,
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
        defaults=defaults,
        options=_PlacedTrackRenderOptions(
            af=af,
            crossfade_curve=crossfade_curve,
            dependencies=dependencies,
        ),
    )
    return output_path


def unfiltered_audio_decline(project: EpisodeProject, track: Track) -> str | None:
    """Return the reason the track's render adds a step after its tree, or None if it adds none."""
    if not track.media or not clips_for_track(project, track.id):
        return "empty"
    envelope = project.volume_envelope_for(track.id)
    if envelope and envelope.points:
        return "envelope"
    if restore_applies(project, track):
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
class _PlacedTrackRenderOptions:
    """Filter, join curve, window, staging gain, and restore dependencies for a placed track."""

    af: str
    crossfade_curve: str = "tri"
    window: tuple[float, float] | None = None
    staging_gain_db: float = 0.0
    dependencies: RenderDependencies | None = None


def _render_placed_track(
    project: EpisodeProject,
    track: Track,
    sorted_clips: list[Clip],
    output_path: Path,
    *,
    eng: FFmpegEngine,
    defaults: EffectiveConfig,
    options: _PlacedTrackRenderOptions,
) -> TrackGrid | None:
    grid = track_grid(
        project,
        track,
        sorted_clips,
        eng,
        window=options.window,
        forced_rate=graph_rate(options.af),
    )
    placed = placed_track_audio(
        project,
        track,
        sorted_clips,
        grid=grid,
        window=options.window,
        micro_fade_ms=shell_micro_fade_ms(sorted_clips, defaults),
    )

    def render(audio: Audio, target: Path) -> None:
        temporary = target.with_suffix(".render_tmp.wav") if options.staging_gain_db else target
        try:
            eng.render_timeline(
                temporary,
                audio,
                options.af,
                crossfade_curve=options.crossfade_curve,
                requested_extent=placed.extent,
            )
            if options.staging_gain_db:
                eng.apply_gain(temporary, target, options.staging_gain_db)
        finally:
            if temporary != target:
                temporary.unlink(missing_ok=True)

    if options.dependencies is None:
        render(placed.audio, output_path)
    else:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".bleed-restore-", dir=output_path.parent) as directory:
            baseline = Path(directory) / "baseline.wav"
            options.dependencies.validate(project, track.id, defaults=defaults)
            render(placed.audio, baseline)
            from podcast_mcp.util.atomic_file import publish_completed_file

            options.dependencies.validate(project, track.id, defaults=defaults)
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
    """Render FX on the full pre-compression source (de-bled if active, no timeline edits).

    Used for guest proxy media. Excludes envelope and gain - the client applies
    both (``gui/web/src/audio/gainCurve.ts``).
    """
    _ = defaults
    if selected_source_path is not None:
        src = resolve_under_workspace(project, str(selected_source_path))
    elif track.media is not None:
        raw_src = resolve_under_workspace(project, track.media.path)
        src = debleed_pipeline.resolve_effective_source_path(project, track, None, raw_src)
    else:
        raise CodedValueError(
            f"track {track.id} has no media. Add media to that track first.",
            code="track_has_no_media",
        )

    eng = engine or FFmpegEngine()
    if not src.is_file():
        raise_if_freed(project, src, f"track {track.id}")
        raise FileNotFoundError(f"source media missing for track {track.id}: {src}")

    chain = next((c for c in project.processing_chains if c.track_id == track.id), None)
    af = eng.build_track_filter(chain, None) if processing is None else processing.recipe
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fill = gate_fill_paths(project, track, [src])[0] if processing is None else processing.fill
    _, shape = track_channels(src)
    if fill is None:
        filters = ",".join(filter(None, (shape, af))) or "anull"
        inputs = ["-i", str(src), "-map", "0:a:0", "-af", filters]
    else:
        labels, shaped = ("[0:a]", "[1:a]"), ""
        if under := fill_channels(fill, src, shape):
            labels, shaped = (
                ("[src]", "[fill]"),
                f"[0:a]{shape or 'anull'}[src];[1:a]{under}[fill];",
            )
        graph = f"{shaped}{source_fill_mix_filter(eng, src, *labels)},{af or 'anull'}"
        inputs = ["-i", str(src), "-i", str(fill), "-filter_complex", graph]
    cmd = [eng.ffmpeg, "-y", *inputs, "-acodec", "pcm_s16le", str(output_path)]
    run(cmd, check=True, capture_output=True)
    return output_path


_BLEND_WINDOW_MARGIN_SEC = 0.05


def _hole_ramp_supports(
    holes: dict[int, TimingHole],
    pieces: list[Clip],
    fades: list[tuple[float, float]],
    margin: float,
) -> list[tuple[float, float, float, float]]:
    # A hole's source ramps belong to its actual adjacent shells, even when
    # other clips sort between those shells. Retain enough source for the cap in
    # ``edge_fades`` without rendering the whole shell.
    if not holes:
        return []
    indices = {id(piece): index for index, piece in enumerate(pieces)}
    hole_ramps: list[tuple[float, float, float, float]] = []
    for hole in holes.values():
        left, right = hole.left, hole.right
        _, fade_out = edge_fades(left.timeline_end - left.timeline_start, *fades[indices[id(left)]])
        fade_in, _ = edge_fades(
            right.timeline_end - right.timeline_start, *fades[indices[id(right)]]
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
    return hole_ramps


def _widen_window_for_ramps(
    window: tuple[float, float],
    hole_ramps: list[tuple[float, float, float, float]],
    zones: list[tuple[float, float]],
    pieces: list[Clip],
    fades: list[tuple[float, float]],
    margin: float,
) -> tuple[float, float]:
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
            fade_in, fade_out = fades[index]
            # A clip the window cuts plays no fade at the cut, and a fade at its kept edge is
            # capped by what it keeps (``edge_fades``), so a moved edge that cuts into a fade, or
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
    micro_fade_ms = shell_micro_fade_ms(clips, defaults)
    pieces, holes, _ordinals = expand_timed_pieces(
        sorted(clips, key=lambda clip: clip.timeline_start),
        micro_fade_ms=micro_fade_ms,
    )
    _spans, _cells, blends, borrow, _clip_paths = _spans_and_borrow(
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
    fades = played_fades(pieces, blends, micro_fade_ms)
    hole_ramps = _hole_ramp_supports(holes, pieces, fades, margin)
    return _widen_window_for_ramps(window, hole_ramps, zones, pieces, fades, margin)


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
    defaults: EffectiveConfig,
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
            defaults=defaults,
            options=_PlacedTrackRenderOptions(
                af=af,
                crossfade_curve=crossfade_curve,
                window=window,
                staging_gain_db=track.gain_db,
                dependencies=dependencies,
            ),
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
            defaults=defaults,
            options=_PlacedTrackRenderOptions(
                af=eng.build_track_filter(chain, env, timeline_origin_sec=wide[0]),
                crossfade_curve=crossfade_curve,
                window=wide,
                staging_gain_db=track.gain_db,
                dependencies=dependencies,
            ),
        )
        _keep_window_samples(eng, wide_path, wide[0], window, output_path, grid)
    return output_path
