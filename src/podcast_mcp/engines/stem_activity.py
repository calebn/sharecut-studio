"""Measure mono levels and speech-detector decisions on a rendered timeline stem."""

import logging
import wave
from math import ceil, floor
from pathlib import Path
from typing import Literal

import numpy as np
from typing_extensions import TypedDict

from podcast_mcp.engines.align import read_open_wav_mono_window
from podcast_mcp.engines.vad_silero import SPEECH_THRESHOLD, SileroVAD, get_shared_vad
from podcast_mcp.util.dsp import bool_runs, frame_rms_db
from podcast_mcp.util.wav import open_wav

log = logging.getLogger(__name__)


class MeasuredSpeechActivity(TypedDict):
    status: Literal["measured"]
    clock: Literal["timeline"]
    unit: Literal["sec"]
    start_sec: float
    end_sec: float
    frame_sec: float
    rms_dbfs: list[float]
    voiced: list[bool] | None


class UnavailableSpeechActivity(TypedDict):
    status: Literal["unavailable"]
    reason: Literal[
        "missing_stem",
        "stale_stem",
        "unreadable_stem",
        "no_complete_frame",
        "window_too_long",
        "render_unavailable",
    ]


SpeechActivity = MeasuredSpeechActivity | UnavailableSpeechActivity


class SpeechIsland(TypedDict):
    start: float
    end: float


def detected_speech_islands(activity: SpeechActivity) -> list[SpeechIsland] | None:
    """Contiguous detector-positive spans on the activity frame clock."""
    if activity["status"] != "measured" or activity["voiced"] is None:
        return None
    start, frame = activity["start_sec"], activity["frame_sec"]
    return [
        {"start": start + lo * frame, "end": start + hi * frame}
        for lo, hi in bool_runs(np.asarray(activity["voiced"], dtype=bool))
    ]


def _voiced_frames(samples: np.ndarray, frame_count: int) -> list[bool] | None:
    vad = get_shared_vad()
    if vad is None:
        return None
    try:
        probs = vad.speech_probs(samples)
    except Exception:
        # The bundled detector must not turn a numeric level report into a tool failure.
        log.debug("Silero VAD speech_probs failed", exc_info=True)
        return None
    if probs.size != frame_count or not np.isfinite(probs).all():
        return None
    return (probs >= SPEECH_THRESHOLD).tolist()


def measure_stem_activity(
    stem: Path, start_sec: float, end_sec: float, *, timeline_origin: float = 0.0
) -> SpeechActivity:
    """Measure complete native detector frames within a bounded stem window.

    The caller establishes stem freshness and bounds the requested window. No
    partial frame at the request edge or EOF is padded or labelled quiet.
    """
    rate = SileroVAD.SAMPLE_RATE
    frame = SileroVAD.WINDOW_SAMPLES
    try:
        with open_wav(stem) as wav:
            stem_rate = wav.getframerate()
            # Anchor on the first native sample inside the request. Cap the frame
            # count at both the request end and EOF on that same sample grid.
            first_sample = max(0, ceil(start_sec * stem_rate - 1e-9))
            end_sample = min(wav.getnframes(), floor(end_sec * stem_rate + 1e-9))
            wanted_frames = (end_sample - first_sample) * rate // (frame * stem_rate)
            if wanted_frames <= 0:
                return {"status": "unavailable", "reason": "no_complete_frame"}
            measured_start = first_sample / stem_rate
            samples, _ = read_open_wav_mono_window(
                wav,
                start_sec=measured_start,
                duration_sec=wanted_frames * frame / rate,
                out_rate=rate,
                antialias=True,
            )
    except (EOFError, OSError, ValueError, wave.Error):
        return {"status": "unavailable", "reason": "unreadable_stem"}
    if not samples.size:
        return {"status": "unavailable", "reason": "unreadable_stem"}
    frame_count = min(samples.size // frame, wanted_frames)
    if not frame_count:
        return {"status": "unavailable", "reason": "no_complete_frame"}
    measured = samples[: frame_count * frame]
    return {
        "status": "measured",
        "clock": "timeline",
        "unit": "sec",
        "start_sec": timeline_origin + measured_start,
        "end_sec": timeline_origin + measured_start + measured.size / rate,
        "frame_sec": frame / rate,
        "rms_dbfs": frame_rms_db(measured, frame, frame).round(2).tolist(),
        "voiced": _voiced_frames(measured, frame_count),
    }
