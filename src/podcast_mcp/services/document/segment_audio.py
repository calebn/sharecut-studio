"""The audio of a saved segment: what its clips play in the episode, at the level they play it."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from podcast_mcp.engines.audio import Audio, CrossfadeAudio, SourceAudio, edge_fades
from podcast_mcp.engines.clip_sources import gate_fill_paths, resolve_clip_audio_path
from podcast_mcp.engines.clips_ops import MuteIndex, clips_for_track, crossfade_borrow_sec
from podcast_mcp.engines.debleed_pipeline import resolve_effective_source_path
from podcast_mcp.engines.ducking import EnvPoint
from podcast_mcp.engines.envelope_owner import line_points, loosened
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.mute_regions import IgnoredWordRegions, mute_spans_for_source_window
from podcast_mcp.engines.track_placement import edges_facing_gaps
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    ClipJoinMode,
    EpisodeProject,
    FadeCurve,
    Track,
    TrackRole,
)
from podcast_mcp.models.timeline import FADER_MAX_DB, FADER_MIN_DB

_EPS = 1e-6


@dataclass(frozen=True)
class Run:
    """Clips that blend into each other, saved as one file since a blend needs both recordings."""

    track: Track
    clips: tuple[Clip, ...]
    blends: tuple[tuple[float, float], ...]
    """How each clip blends with the one before: what each side borrows, and the overlap."""

    @property
    def start(self) -> float:
        return self.clips[0].timeline_start

    @property
    def end(self) -> float:
        return self.clips[-1].timeline_end

    @property
    def duration(self) -> float:
        return self.end - self.start

    @property
    def fades(self) -> tuple[int, int]:
        """The fades of its two ends that a segment can store. One with a curve is in the audio."""
        first, last = self.clips[0], self.clips[-1]
        return (
            first.fade_in_ms if first.fade_in_curve is FadeCurve.LINEAR else 0,
            last.fade_out_ms if last.fade_out_curve is FadeCurve.LINEAR else 0,
        )


def _without_cut_fades(project: EpisodeProject) -> Callable[[Clip], Clip]:
    """Take off the fades that a clip keeps at a join set to cut, where the episode has none.

    It plays them beside a short gap, whatever the join says.
    """
    silent: dict[str, dict[str, int]] = {}
    for track in project.tracks:
        lane = clips_for_track(project, track.id)
        gap_in, gap_out = edges_facing_gaps(lane)
        for index, (left, right) in enumerate(pairwise(lane)):
            if right.join_in_mode is not ClipJoinMode.CUT:
                continue
            if not gap_out[index]:
                silent.setdefault(left.id, {})["fade_out_ms"] = 0
            if not gap_in[index + 1]:
                silent.setdefault(right.id, {})["fade_in_ms"] = 0

    def played(clip: Clip) -> Clip:
        return clip.model_copy(update=silent[clip.id]) if clip.id in silent else clip

    return played


def blended_runs(project: EpisodeProject, clips: Sequence[tuple[Track, Clip]]) -> list[Run]:
    """``clips`` in order, with those that blend into each other put together."""
    runs: list[Run] = []
    last: dict[str, int] = {}
    played, mutes = _without_cut_fades(project), MuteIndex(project)
    for track, clip in ((track, played(clip)) for track, clip in clips):
        index = last.get(track.id)
        if index is not None:
            run = runs[index]
            left = run.clips[-1]
            shared = left.timeline_end - clip.timeline_start
            touches = shared >= -_EPS
            if touches and (borrow := crossfade_borrow_sec(project, left, clip, mutes)) > 0:
                blend = (borrow, 2 * borrow + max(0.0, shared))
                runs[index] = Run(track, (*run.clips, clip), (*run.blends, blend))
                continue
        last[track.id] = len(runs)
        runs.append(Run(track, (clip,), ((0.0, 0.0),)))
    return runs


@dataclass(frozen=True)
class SegmentLevels:
    """One fader for the segment, and what each track plays above or below it."""

    fader_db: float
    offsets_db: dict[str, float]


def segment_levels(tracks: Sequence[Track]) -> SegmentLevels:
    """The level of the loudest track as the fader, so that the audio of no other is raised."""
    loudest = max(track.output_gain_db for track in tracks)
    fader = min(max(round(loudest, 2), FADER_MIN_DB), FADER_MAX_DB)
    return SegmentLevels(fader, {track.id: track.output_gain_db - fader for track in tracks})


def _volume_line(
    project: EpisodeProject, run: Run, *, with_talk: bool
) -> AutomationEnvelope | None:
    """The volume points that change what ``run`` plays, None if they leave it as it is.

    Without the talk it plays under, only the user's own points count: the dips and the fades of
    a mix are made again for the episode that the segment goes in.
    """
    envelope = project.volume_envelope_for(run.track.id)
    if envelope is None or not envelope.points:
        return None
    points = [EnvPoint(p.id, p.time, p.value) for p in envelope.points]
    if not with_talk:
        points = line_points(loosened(points))
    points.sort(key=lambda p: p.time)
    before = [p for p in points if p.time <= run.start][-1:]
    after = [p for p in points if p.time >= run.end][:1]
    inside = [p for p in points if run.start < p.time < run.end]
    if all(p.value == 1.0 for p in (*before, *inside, *after)):
        return None
    return envelope.model_copy(
        update={"points": [AutomationPoint(id=p.id, time=p.time, value=p.value) for p in points]}
    )


def _run_audio(project: EpisodeProject, run: Run, ignored: IgnoredWordRegions) -> Audio:
    audio: Audio | None = None
    last = len(run.clips) - 1
    for index, clip in enumerate(run.clips):
        lead, overlap = run.blends[index]
        start = clip.source_start - lead
        end = clip.source_end + (run.blends[index + 1][0] if index < last else 0.0)
        fade_in = clip.fade_in_ms if index == 0 else 0
        fade_out = clip.fade_out_ms if index == last else 0
        lengths = edge_fades(end - start, fade_in / 1000.0, fade_out / 1000.0)
        curved = (
            clip.fade_in_curve is not FadeCurve.LINEAR,
            clip.fade_out_curve is not FadeCurve.LINEAR,
        )
        source = resolve_effective_source_path(
            project, run.track, clip, resolve_clip_audio_path(project, run.track, clip)
        )
        node = SourceAudio(
            source,
            start,
            end,
            fade_in_sec=lengths[0] if curved[0] else 0.0,
            fade_out_sec=lengths[1] if curved[1] else 0.0,
            fade_in_curve=clip.fade_in_curve,
            fade_out_curve=clip.fade_out_curve,
            mute_spans=mute_spans_for_source_window(
                clip, start, end, extra=ignored.for_render(clip)
            ),
            fill_path=gate_fill_paths(project, run.track, [source])[0],
            gain_db=clip.gain_db,
        )
        audio = node if audio is None else CrossfadeAudio(audio, node, overlap)
    assert audio is not None
    return audio


def render_run(
    project: EpisodeProject,
    run: Run,
    output: Path,
    *,
    engine: FFmpegEngine,
    ignored: IgnoredWordRegions,
    offset_db: float,
    with_talk: bool,
    crossfade_curve: str,
) -> Path:
    """Write what ``run`` plays, with its volume points and ``offset_db`` in it."""
    line = _volume_line(project, run, with_talk=with_talk)
    filters = [engine.build_track_filter(None, line, timeline_origin_sec=run.start)]
    if abs(offset_db) > _EPS:
        filters.append(f"volume={offset_db:.6f}dB")
    return engine.render_timeline(
        output,
        _run_audio(project, run, ignored),
        ",".join(filters),
        crossfade_curve=crossfade_curve,
    )


def has_talk(tracks: Sequence[Track]) -> bool:
    return any(track.role is TrackRole.DIALOGUE for track in tracks)
