"""Voiced speech runs in one track's decoded source audio.

Tighten proposals need one measurement in two places (#815, #818): does a cut edge
sit inside the voice of a word that stays, and does a pause span hold speech the
transcript missed. Both read the same runs: 20 ms level frames every millisecond at or
above a floor, bridged across dips shorter than a stop closure, kept
only when enough frames carry a clear speech-pitch autocorrelation peak (so breaths,
clicks and room tone never form a run). The frames start on the query's own anchor,
not on file time 0, so a run's bounds do not move when the file starts later (#1449).

``edits.join_speech`` measures the same phenomenon at existing clip splices with a
floor relative to the window's loud frames. Proposal spans can be many seconds of
dead air with no loud frame to anchor to, so the caller passes the track's own
voice floor (``LevelProfile.voice_floor_db``).
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.util.dsp import bool_runs, bridge_short_dips, valley_basins
from podcast_mcp.util.voicing import (
    DEFAULT_PROBE_SEC,
    F0_MAX_HZ,
    F0_MIN_HZ,
    yin_pitch_probes,
    yin_voiced_enough,
)

VoicedRun = tuple[float, float]
"""Half-open ``(start, end)`` in source seconds, quantized to the level hop (:data:`LEVEL_HOP_SEC`)."""

FRAME_SEC = 0.02
HOP_SEC = 0.01
LEVEL_HOP_SEC = 0.001
PROBE_SEC = DEFAULT_PROBE_SEC
_BRIDGE_SEC = 0.03
_F0_MIN_HZ = F0_MIN_HZ
_F0_MAX_HZ = F0_MAX_HZ
# YIN voicing confidence (``1 - cmndf_min``); voiced frames exceed ``1 - 0.20 = 0.80``.
VOICED_PEAK = 0.55
_QUIET_VOICED_PEAK = 0.20
_QUIET_YIN_THRESHOLD = 0.80
_QUIET_F0_IQR_REL = 0.1
_QUIET_F0_IQR_MIN_HZ = 20.0
_MIN_VOICED_FRAMES = 3
# Any dip this deep on both sides, at any level, is a break a listener hears: between two
# words ("did" and the repeated "that." at lab 1020.30 are 14 dB apart), or between two
# syllables of one word. It does not say which, so a caller that needs the difference
# adds a test of its own (the span before the dip is one hum, ``is_one_hum``). With
# Whisper times the repeat at 752.72-752.90 never dips more than 6 dB inside the voice
# of "well,". A level ripples a few dB inside one sound. The depth is a dB difference,
# so it reads the same at every recording level.
HEARD_APART_DEPTH_DB = 10.0


def audible_runs(
    audio: TrackRmsCache,
    start: float,
    end: float,
    *,
    floor_db: float,
    split_at_valleys: bool = False,
) -> list[VoicedRun]:
    """Runs of frames at or above ``floor_db`` inside ``[start, end)``, voiced or not.

    ``split_at_valleys`` ends a run in a valley :data:`HEARD_APART_DEPTH_DB` deep on both
    sides, even over the floor (the valley's basin is in neither run, see
    :func:`~podcast_mcp.util.dsp.valley_basins`): the sound before it and the sound
    after it are two runs (#1358).

    Frames start every :data:`LEVEL_HOP_SEC` from ``start``, so a run's bounds are the
    same sound's wherever the file starts. A run edge is exact to one hop of the frame
    start: the level surely holds over ``(run.start + FRAME_SEC, run.end - FRAME_SEC)``
    and surely drops outside ``[run.start, run.end]``. Dips shorter than a stop closure
    do not end a run.
    """
    frames = audio.frame_levels(start, start, end, frame_sec=FRAME_SEC, hop_sec=LEVEL_HOP_SEC)
    if frames.levels.size == 0:
        return []
    active = bridge_short_dips(
        frames.levels >= floor_db, max(1, round(_BRIDGE_SEC / frames.hop_sec))
    )
    if split_at_valleys:
        active &= ~valley_basins(frames.levels, HEARD_APART_DEPTH_DB)
    return [(frames.time(i), frames.time(j - 1) + FRAME_SEC) for i, j in bool_runs(active)]


def carries_quiet_speech_pitch(
    samples: np.ndarray, sample_rate: int, *, interior: bool = True
) -> bool | None:
    """Whether ``samples`` carry speech pitch too quiet for :func:`carries_speech_pitch`.

    Room hum can flicker weak periodicity with scattered f0; voiced remarks keep a
    tight f0 band. ``None`` when the span is too short to score three probes.
    """
    pairs = yin_pitch_probes(
        samples,
        sample_rate,
        probe_sec=PROBE_SEC,
        hop_sec=HOP_SEC,
        fmin=_F0_MIN_HZ,
        fmax=_F0_MAX_HZ,
        threshold=_QUIET_YIN_THRESHOLD,
        interior=interior,
    )
    f0_hz = [f0 for conf, f0 in pairs if conf >= _QUIET_VOICED_PEAK and f0 > 0.0]
    if len(f0_hz) < _MIN_VOICED_FRAMES:
        return False if len(pairs) >= _MIN_VOICED_FRAMES else None
    median = float(np.median(f0_hz))
    folded = [
        f0 * 2.0 if f0 * 2.0 <= _F0_MAX_HZ and abs(f0 * 2.0 - median) < abs(f0 - median) else f0
        for f0 in f0_hz
    ]
    median = float(np.median(folded))
    iqr = float(np.percentile(folded, 75) - np.percentile(folded, 25))
    cap = max(_QUIET_F0_IQR_MIN_HZ, median * _QUIET_F0_IQR_REL)
    return iqr <= cap


def carries_speech_pitch(
    samples: np.ndarray, sample_rate: int, *, interior: bool = False
) -> bool | None:
    """Whether ``samples`` carry speech pitch: clear YIN voicing in at least three probes.

    ``None`` when they are too short for three probes, so nothing can be said either way.
    Level-free, so it reads the same at any recording gain. ``interior`` requires a strict
    interior CMNDF minimum (see :func:`~podcast_mcp.util.voicing.yin_frame`), so low-frequency
    room noise is not taken for a voice.
    """
    return yin_voiced_enough(
        samples,
        sample_rate,
        need=_MIN_VOICED_FRAMES,
        peak=VOICED_PEAK,
        probe_sec=PROBE_SEC,
        hop_sec=HOP_SEC,
        fmin=_F0_MIN_HZ,
        fmax=_F0_MAX_HZ,
        interior=interior,
    )


def voiced_runs(
    audio: TrackRmsCache,
    start: float,
    end: float,
    *,
    floor_db: float,
    split_at_valleys: bool = False,
) -> list[VoicedRun]:
    """The :func:`audible_runs` that carry a clear speech-pitch peak in three probes."""
    sr = int(audio.sample_rate)
    return [
        run
        for run in audible_runs(
            audio, start, end, floor_db=floor_db, split_at_valleys=split_at_valleys
        )
        if carries_speech_pitch(audio.window(*run), sr)
    ]


def run_straddling(runs: Sequence[VoicedRun], t: float) -> VoicedRun | None:
    """The run that holds voice on both sides of ``t``, if any.

    A run runs from the start of its first audible frame to the end of its last. The voice
    that made the first frame audible entered it in its last hop, so it starts about a frame
    after the run does; the voice that made the last frame audible is in its first hop, so
    it ends about a frame before the run does. The margins are not the same on both sides:
    ``t`` must lie a frame after the run's start, which leaves about 1 ms of voice before
    it, and a frame and a half before the run's end, which leaves about 11 ms of voice
    after it.
    """
    return next((r for r in runs if r[0] + FRAME_SEC < t < r[1] - 1.5 * FRAME_SEC), None)


def voiced_sec_inside(runs: Sequence[VoicedRun], start: float, end: float) -> float:
    """Longest stretch of one voiced run that lies inside ``[start, end]``."""
    return max((max(0.0, min(r[1], end) - max(r[0], start)) for r in runs), default=0.0)
