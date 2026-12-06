"""Conservative evidence for leaving a fresh dialogue source unprocessed."""

from __future__ import annotations

import logging
import math
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from podcast_mcp.engines.asr_silence import digital_silence_peak, silent_fraction
from podcast_mcp.engines.audio_audit import clipping_indicated
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.health_diagnostics import (
    DIGITAL_SILENCE_VAD_RATIO,
    HUM_MIN_SEC,
    NOISE_FLOOR_UNDER_VOICE_DB,
    mains_hum_samples,
)
from podcast_mcp.engines.level_profile import (
    LEVEL_FRAME_SEC,
    frame_levels_db,
    profile_from_levels,
)
from podcast_mcp.engines.media_probe import probe_media
from podcast_mcp.engines.waveform_pyramid import decode_media
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.dsp import frame_peak_db
from podcast_mcp.util.pcm_stream import SequentialWindowReader
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.progress import raise_if_cancel_requested
from podcast_mcp.util.project_state import FileRevision, current_cancel_check, file_revision

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class CleanupEvidence:
    """Positive evidence is required; every other reason keeps automatic cleanup."""

    reason: str
    windows: int = 0
    min_local_gap_db: float | None = None
    source_gap_db: float | None = None

    @property
    def clean(self) -> bool:
        return self.reason == "clean"


_EVIDENCE: BoundedCache[tuple[Path, FileRevision], CleanupEvidence] = BoundedCache(64)


def _local_levels(
    samples: np.ndarray, rate: int, silence: float
) -> tuple[np.ndarray, float | None, str | None]:
    """Positive room and voice evidence, including on a final short tail."""
    silence_db = 20 * math.log10(silence)
    frame = max(1, round(rate * LEVEL_FRAME_SEC))
    levels = frame_levels_db(samples, rate)
    peaks = frame_peak_db(samples, frame, frame)
    prof = profile_from_levels(levels)
    if (
        prof is None
        or not prof.has_contrast
        or prof.room_db <= silence_db
        or silent_fraction(10 ** (peaks / 20), max_peak=silence) >= DIGITAL_SILENCE_VAD_RATIO
    ):
        return levels, None, "insufficient ungated room and voice evidence"
    gap = prof.voice_db - prof.room_db
    if gap < NOISE_FLOOR_UNDER_VOICE_DB:
        return levels, gap, "local noise floor"
    return levels, gap, None


def _measure(path: Path) -> CleanupEvidence:
    probe = probe_media(path)
    if probe is None or probe.audio_stream_count != 1 or probe.duration_estimated:
        return CleanupEvidence("unavailable or ambiguous source")
    rate, channels, chunks = decode_media(path)
    with closing(chunks):
        if channels != 1 or rate < 1:
            return CleanupEvidence("unsupported source channels")
        size = rate * HUM_MIN_SEC
        silence = digital_silence_peak(path)
        # Store narrow frame statistics, not the source PCM. Include the short tail in
        # its preceding window, so no region is skipped and hum has enough samples.
        levels_all = []
        min_gap = math.inf
        windows = 0
        start = 0
        with closing(SequentialWindowReader(chunks, rate)) as reader:
            while True:
                raise_if_cancel_requested(current_cancel_check())
                samples, _ = reader.window_samples(start, start + 2 * size)
                if samples.size < size:
                    return CleanupEvidence("insufficient source length", windows)
                last = samples.size < 2 * size
                if not last:
                    samples = samples[:size]
                if not np.isfinite(samples).all():
                    return CleanupEvidence("nonfinite samples", windows)
                # The tail cannot hide short sustained noise among a preceding
                # clean recording: test room/voice separately, even though hum
                # needs the longer joined window. Insufficient tail evidence
                # (the existing live-profile minimum) retains default cleanup.
                sections = [samples[:size]]
                if samples.size > size:
                    sections.append(samples[size:])
                windows += 1
                for section in sections:
                    levels, gap, reason = _local_levels(section, rate, silence)
                    if gap is not None:
                        min_gap = min(min_gap, gap)
                    if reason is not None:
                        return CleanupEvidence(
                            reason, windows, min_gap if math.isfinite(min_gap) else None
                        )
                    levels_all.append(levels)
                if mains_hum_samples(samples, sample_rate=rate)["hum_detected"]:
                    return CleanupEvidence("mains hum", windows, min_gap)
                if last:
                    break
                start += size
                # An exact multiple ends on a full diagnostic window, not an empty tail.
                if reader.end_sec is not None and start >= round(reader.end_sec * rate):
                    break
    raise_if_cancel_requested(current_cancel_check())
    prof = profile_from_levels(np.concatenate(levels_all), whole_track=True)
    stats = FFmpegEngine.astats(path)
    raise_if_cancel_requested(current_cancel_check())
    floor = stats.get("noise_floor_db")
    peak = stats.get("peak_level_db")
    flat = stats.get("flat_factor")
    if prof is None or any(v is None or not math.isfinite(v) for v in (floor, peak, flat)):
        return CleanupEvidence("incomplete source health evidence", windows, min_gap)
    if clipping_indicated(stats):
        return CleanupEvidence("clipping", windows, min_gap)
    assert floor is not None
    gap = prof.voice_db - floor
    if gap < NOISE_FLOOR_UNDER_VOICE_DB:
        return CleanupEvidence("source noise floor", windows, min_gap, gap)
    return CleanupEvidence("clean", windows, min_gap, gap)


def cleanup_evidence(path: Path) -> CleanupEvidence:
    """Measure once per unchanged source revision; uncertainty keeps default cleanup."""
    raise_if_cancel_requested(current_cancel_check())
    try:
        path = path.resolve()
        revision = file_revision(path)
        key = (path, revision)
        found = _EVIDENCE.get(key)
        if found is not None:
            return found
        evidence = _measure(path)
        if file_revision(path) != revision:
            return CleanupEvidence("source changed during measurement")
        if evidence.clean:
            _EVIDENCE.put(key, evidence)
        return evidence
    except (OSError, ValueError, RuntimeError, CalledProcessError) as exc:
        log.debug("cleanup evidence unavailable for %s: %s", path, exc)
        return CleanupEvidence("source unavailable")
