"""Render a timeline lane window with the context its stateful effects need."""

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from typing_extensions import TypedDict

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.audio import delay_frames
from podcast_mcp.engines.effect_filters import ADAPTIVE_EFFECTS
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.timeline_render import render_track_segment, timeline_duration_sec
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.wav import open_wav

# Seconds of lead-in a window renders (and drops) on a track with an adaptive effect; loudnorm's
# residual against the whole stem falls from about -16 dB (cold) to about -50 dB at 15 s.
PENDING_WARMUP_SEC = 15.0
# arnndn history: a window within this many seconds of the start renders from 0 and is exact.
PENDING_HISTORY_SEC = 600.0
LEAD_IN_GRID_SEC = 0.64
# Seconds rendered past the window and dropped on such a track: noise reduction flushes its last
# frame differently at the end of a render than mid-stem.
PENDING_TAIL_SEC = 0.5


class WindowRenderClock(TypedDict):
    clock: Literal["timeline"]
    unit: Literal["samples"]
    sample_rate: int
    first_sample: int
    frames: int


@dataclass(frozen=True)
class RenderedLaneWindow:
    path: Path
    clock: WindowRenderClock

    @property
    def start(self) -> float:
        return self.clock["first_sample"] / self.clock["sample_rate"]

    @property
    def end(self) -> float:
        return self.start + self.clock["frames"] / self.clock["sample_rate"]

    @classmethod
    def read(cls, path: Path, start: float, end: float) -> "RenderedLaneWindow":
        with open_wav(path) as wav:
            rate = wav.getframerate()
            frames = wav.getnframes()
        first = delay_frames(start, rate)
        expected = delay_frames(end, rate) - first
        if frames <= 0 or abs(frames - expected) > 2:
            raise CodedValueError(
                "The rendered samples do not cover the requested audition window.",
                code="audition_render_clock_unavailable",
            )
        return cls(
            path,
            {
                "clock": "timeline",
                "unit": "samples",
                "sample_rate": rate,
                "first_sample": first,
                "frames": frames,
            },
        )


def _lead_in_start(start: float, warmup_sec: float) -> float:
    """Where a window render begins: ``start`` itself, or earlier on a track with an adaptive effect.

    The lead-in begins on a multiple of ``LEAD_IN_GRID_SEC`` (30720 samples at 48 kHz, a whole number of
    the 480-sample RNNoise frames and of FFT frames up to 2048), so frame-based filters see the same frame
    grid as in the whole-episode stem, whose first frame is at 0.
    """
    return max(0.0, math.floor(max(0.0, start - warmup_sec) / LEAD_IN_GRID_SEC) * LEAD_IN_GRID_SEC)


def window_warmup_sec(project: EpisodeProject, track_id: str) -> float:
    """Lead-in a window render needs on ``track_id``: 0 unless its chain has an adaptive effect.

    Noise reduction (``arnndn``) is a recurrent network whose state never settles within a
    few seconds: the window is only the same as inside the whole-episode stem when it is
    rendered from the start, so it gets up to ``PENDING_HISTORY_SEC`` of history.
    """
    chain = next((c for c in project.processing_chains if c.track_id == track_id), None)
    if chain is None:
        return 0.0
    live = {fx.effect for fx in chain.effects if not fx.bypass}
    if "arnndn" in live:
        return PENDING_HISTORY_SEC
    return PENDING_WARMUP_SEC if live & ADAPTIVE_EFFECTS else 0.0


def render_window_segment(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    output: Path,
    defaults: EffectiveConfig,
) -> Path:
    """Render the lane with its staging gain and trim adaptive context back to the window."""
    warmup_sec = window_warmup_sec(project, track_id)
    if not warmup_sec:
        return render_track_segment(project, track_id, start, end, output, defaults)
    lead_start = _lead_in_start(start, warmup_sec)
    tail_end = min(end + PENDING_TAIL_SEC, max(end, timeline_duration_sec(project)))
    lead = output.with_suffix(".lead.wav")
    try:
        render_track_segment(project, track_id, lead_start, tail_end, lead, defaults)
        FFmpegEngine().extract_segment(lead, output, start - lead_start, end - lead_start)
    finally:
        lead.unlink(missing_ok=True)
    return output
