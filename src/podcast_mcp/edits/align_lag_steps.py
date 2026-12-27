"""Bleed-lag steps per lane: the jitter-buffer staircase search behind ``align_tracks``.

Split out of :mod:`podcast_mcp.edits.conversation_align`. A lane is solved against the lanes
already on the reference clock, from its own media envelopes, and comes back as the steps
its clips need (or nothing, for a steady or drifting lane).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from podcast_mcp.edits import align_drift
from podcast_mcp.engines import bleed_lag_segments, bleed_latency
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.envelope_lag import (
    LEVEL_FLOOR_DB,
    level_envelope_db,
    stream_level_and_peak_db,
)
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.timeline_render import resolve_clip_audio_path
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.util.dsp import db_to_amplitude
from podcast_mcp.util.process import CalledProcessError

log = logging.getLogger(__name__)

LATENCY_RATE = 8000
SILENCE_RATE = 48000  # full band, so a sibilant counts as sound where a step may go


def lane_shift(clips: Iterable[Clip]) -> float:
    """Length-weighted mean shift of the clips' pieces (a drifting piece at its midpoint)."""
    pieces = [(*piece, clip.time_scale) for clip in clips for piece in clip.virtual_pieces()]
    return float(
        np.average(
            [tl_a - a + (b - a) * (scale - 1.0) / 2 for a, b, tl_a, scale in pieces],
            weights=[b - a for a, b, _t, _s in pieces],
        )
    )


@dataclass(frozen=True)
class _LaneMedia:
    """A lane's media envelopes in source time, and its clips' mean timeline-minus-source shift."""

    source: np.ndarray
    heard: np.ndarray
    heard_peak: np.ndarray
    shift_sec: float


def _lane_media(
    project: EpisodeProject, track: Track, sources: dict[Path, np.ndarray], reference_db: float
) -> _LaneMedia | None:
    """Envelopes of a lane whose clips all read one media file, at the lane's voice level
    (``reference_db``, as its timeline envelope is read)."""
    clips = clips_for_track(project, track.id)
    paths = {resolve_clip_audio_path(project, track, clip) for clip in clips}
    if len(paths) != 1 or (path := next(iter(paths))) not in sources:
        return None
    grid = {"frame_sec": bleed_latency.FRAME_SEC, "hop_sec": bleed_latency.HOP_SEC}
    gain = np.float32(db_to_amplitude(-reference_db))
    heard, heard_peak = stream_level_and_peak_db(
        (chunk * gain for chunk in FFmpegEngine().stream_mono_f32(path, sample_rate=SILENCE_RATE)),
        sample_rate=SILENCE_RATE,
        **grid,
    )
    return _LaneMedia(
        source=level_envelope_db(sources[path] * gain, sample_rate=LATENCY_RATE, **grid),
        heard=heard,
        heard_peak=heard_peak,
        shift_sec=lane_shift(clips),
    )


def _placed(
    media: _LaneMedia, segments: tuple[bleed_lag_segments.LagSegment, ...], size: int
) -> np.ndarray:
    """``media``'s envelope on the timeline grid with each segment at its own shift."""
    out = np.full(size, LEVEL_FLOOR_DB)
    hop = bleed_latency.HOP_SEC
    starts = [round(segment.start_sec / hop) for segment in segments] + [media.source.size]
    for segment, first, end in zip(segments, starts, starts[1:], strict=False):
        frames = np.arange(first, end)
        at = frames + round(segment.shift_sec / hop)
        inside = (at >= 0) & (at < size)
        out[at[inside]] = media.source[frames[inside]]
    return out


def _clock_links(
    track_id: str,
    solution: bleed_latency.LatencySolution,
    clock: dict[str, np.ndarray],
    settings: bleed_latency.LatencySettings,
) -> list[tuple[str, bool, float]]:
    """``(other, lane_talks, path_sec)`` for each pair between the lane and a track on the clock.

    A pair counts when it is consistent and its talker's direct track trails its copy (or
    is co-timed within the deadband): a copy that arrives later can carry a loudspeaker
    path's own jitter. ``path_sec`` is the copy's path delay seen from the lane (the pair's
    residual in the solve). Pairs with the reference come first, so they anchor the lane.
    """
    links: list[tuple[bool, str, bool, float]] = []
    for p in solution.pairs:
        if p.reason != "consistent" or (p.lag_sec or 0.0) < -settings.deadband_sec:
            continue
        if track_id not in (p.source_track_id, p.mic_track_id):
            continue
        lane_talks = p.source_track_id == track_id
        other = p.mic_track_id if lane_talks else p.source_track_id
        if other != track_id and other in clock:
            path = (p.residual_sec or 0.0) * (1 if lane_talks else -1)
            links.append((other != solution.reference_track_id, other, lane_talks, path))
    return [
        (other, talks, path) for _later, other, talks, path in sorted(links, key=lambda x: x[0])
    ]


def stepped_lanes(
    project: EpisodeProject,
    solution: bleed_latency.LatencySolution,
    levels: dict[str, np.ndarray],
    references: dict[str, float],
    measured: dict[str, float],
    sources: dict[Path, np.ndarray],
    settings: bleed_latency.LatencySettings,
    check: Callable[[], None] = lambda: None,
) -> dict[str, bleed_lag_segments.LagSteps]:
    """Where each lane's latency steps, from every pair it shares with a track on the clock.

    Lanes join the reference clock outward from the reference: a lane is solved from its
    pairs with tracks already on the clock, then placed there itself (its pieces, or its
    one latency) for the lanes after it, so a lane reached only through another sees that
    lane's own steps removed. A last pass re-solves each lane from every pair it has with
    a placed track. Only lanes the latency solve moves or keeps on latency grounds take
    part. Each pair's steady lag is measured from the lane's media, so where its pieces
    already sit does not change the answer.
    """
    ref = solution.reference_track_id
    hop = bleed_latency.HOP_SEC
    size = levels[ref].size
    lanes: dict[str, _LaneMedia | None] = {}
    for track in project.tracks:
        found = solution.track(track.id)
        if track.id == ref or track.id not in levels or found is None:
            continue
        if found.reason not in ("latency", "aligned"):
            continue
        if align_drift.lane_drifts(clips_for_track(project, track.id), found, settings):
            # The step search reads the lane's media on its own clock, where a clean drift
            # (measured now, or one its clips already correct) reads as a staircase of steps.
            lanes[track.id] = None
            continue
        check()
        try:
            lanes[track.id] = _lane_media(project, track, sources, references[track.id])
        except (OSError, ValueError, RuntimeError, CalledProcessError) as exc:
            log.debug("align_tracks: bleed lag steps skipped for %s: %s", track.id, exc)
            lanes[track.id] = None

    def solve(track_id: str, clock: dict[str, np.ndarray]) -> bleed_lag_segments.LagSteps | None:
        media = lanes[track_id]
        found = solution.track(track_id)
        if media is None or found is None:
            return None
        pairs = []
        for other, lane_talks, path in _clock_links(track_id, solution, clock, settings):
            lag = bleed_lag_segments.steady_lag(
                media.source,
                clock[other],
                lane_talks=lane_talks,
                near_sec=(found.latency_sec or 0.0) + path - media.shift_sec,
                settings=settings,
                other_over_lane_db=references[other] - references[track_id],
            )
            if lag is not None:
                pairs.append(
                    bleed_lag_segments.BleedPair(
                        clock[other], lane_talks, lag, references[other] - references[track_id]
                    )
                )
        return bleed_lag_segments.lag_segments(
            media.source,
            pairs,
            heard=media.heard,
            heard_peak=media.heard_peak,
            deadband_sec=settings.deadband_sec,
            check=check,
        )

    def place(track_id: str, steps: bleed_lag_segments.LagSteps | None) -> np.ndarray:
        media = lanes[track_id]
        if steps and media is not None:
            return _placed(media, steps.segments, size)
        found = solution.track(track_id)
        latency = (found.latency_sec if found else None) or 0.0
        ahead = round((measured.get(track_id, 0.0) + latency) / hop)
        envelope = levels[track_id]
        if ahead >= 0:
            return envelope[ahead:]
        return np.concatenate([np.full(-ahead, LEVEL_FLOOR_DB), envelope])

    def linked(track_id: str, clock: dict[str, np.ndarray]) -> int:
        return len(_clock_links(track_id, solution, clock, settings))

    clock = {ref: levels[ref]}
    first: dict[str, bleed_lag_segments.LagSteps | None] = {}
    used: dict[str, int] = {}
    pending = set(lanes)
    while ready := sorted(t for t in pending if linked(t, clock)):
        reached = dict(clock)
        for track_id in ready:
            first[track_id] = solve(track_id, reached)
            used[track_id] = linked(track_id, reached)
            clock[track_id] = place(track_id, first[track_id])
        pending -= set(ready)
    stepped: dict[str, bleed_lag_segments.LagSteps] = {}
    for track_id, steps in first.items():
        others = {t: e for t, e in clock.items() if t != track_id}
        final = solve(track_id, others) if linked(track_id, others) > used[track_id] else steps
        if final:
            stepped[track_id] = final
    return stepped
