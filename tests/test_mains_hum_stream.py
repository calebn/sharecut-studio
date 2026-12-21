"""Streamed mains-hum analysis equals the frozen in-memory algorithm it replaced (#6502)."""

from __future__ import annotations

import math
import wave
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest

from ffmpeg_spawn_spy import spawned_ffmpeg
from podcast_mcp.engines import health_diagnostics
from podcast_mcp.engines.audio_audit import detect_mains_hum
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.health_diagnostics import (
    HUM_MIN_NFFT,
    HUM_MIN_QUIET_RUN_SEC,
    HUM_MIN_QUIET_TOTAL_SEC,
    HUM_MIN_SEC,
    HUM_QUIET_EDGE_TRIM_SEC,
    HUM_UNDER_SPEECH_DB,
    _contiguous_runs,
    _evaluate_hum_candidate,
    _WelchSpectrum,
    mains_hum_samples,
    mains_hum_stream,
)
from podcast_mcp.engines.level_profile import (
    LEVEL_FRAME_SEC,
    LevelProfile,
    frame_levels_db,
    profile_from_levels,
)
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB
from podcast_mcp.util.pcm_stream import SequentialWindowReader, array_chunks

RATE = 8000


def _old_segments(
    pcm: np.ndarray, levels: np.ndarray, prof: LevelProfile, sample_rate: int
) -> list[np.ndarray]:
    frame_samples = max(1, round(sample_rate * LEVEL_FRAME_SEC))
    min_run_samples = max(1, round(sample_rate * HUM_MIN_QUIET_RUN_SEC))
    min_quiet_total = round(sample_rate * HUM_MIN_QUIET_TOTAL_SEC)
    live_mask = levels > DIGITAL_SILENCE_DB

    if prof.has_contrast:
        speech_mask = levels > prof.voice_floor_db
        quiet_mask = live_mask & ~speech_mask
        edge_frames = max(1, round(HUM_QUIET_EDGE_TRIM_SEC / LEVEL_FRAME_SEC))
        if bool(speech_mask.any()):
            kernel = np.ones(2 * edge_frames + 1, dtype=np.int8)
            near_speech = np.convolve(speech_mask.astype(np.int8), kernel, mode="same") > 0
            quiet_mask = quiet_mask & ~near_speech
        quiet_runs = _contiguous_runs(quiet_mask, pcm.size, frame_samples, min_run_samples)
        if sum(e - s for s, e in quiet_runs) >= min_quiet_total:
            return [pcm[s:e] for s, e in quiet_runs]

    live_runs = _contiguous_runs(live_mask, pcm.size, frame_samples, min_run_samples)
    if live_runs:
        return [pcm[s:e] for s, e in live_runs]
    return [pcm]


def _old_welch(segments: list[np.ndarray], sample_rate: int) -> _WelchSpectrum:
    nfft = max(HUM_MIN_NFFT, 1 << (2 * sample_rate - 1).bit_length())
    freqs = np.fft.rfftfreq(nfft, d=1.0 / sample_rate)
    df = sample_rate / nfft
    psd_acc = np.zeros(freqs.size, dtype=np.float64)
    weight_acc = 0.0
    dur_acc = 0.0
    full_window: np.ndarray | None = None
    full_norm = 0.0

    for seg in segments:
        length = seg.size
        if length < 2:
            continue
        if length >= nfft:
            if full_window is None:
                full_window = np.hanning(nfft)
                full_norm = sample_rate * float(np.sum(full_window**2))
            step = nfft // 2
            starts = list(range(0, length - nfft + 1, step))
            if starts[-1] + nfft < length and (length - (starts[-1] + nfft)) >= step // 2:
                starts.append(length - nfft)
            frame_dur = nfft / sample_rate
            for start in starts:
                frame = seg[start : start + nfft]
                centered = frame - float(np.mean(frame))
                spec = np.fft.rfft(centered * full_window, n=nfft)
                psd = (spec.real**2 + spec.imag**2) / full_norm
                psd[1:-1] *= 2.0
                psd_acc += psd * nfft
                weight_acc += nfft
                dur_acc += frame_dur * nfft
        else:
            window = np.hanning(length)
            norm = sample_rate * float(np.sum(window**2))
            if norm <= 0.0:
                continue
            centered = seg - float(np.mean(seg))
            spec = np.fft.rfft(centered * window, n=nfft)
            psd = (spec.real**2 + spec.imag**2) / norm
            psd[1:-1] *= 2.0
            frame_dur = length / sample_rate
            psd_acc += psd * length
            weight_acc += length
            dur_acc += frame_dur * length

    if weight_acc <= 0.0:
        return _WelchSpectrum(freqs=freqs, psd=psd_acc, df=df, eff_dur_s=1.0, total_power=0.0)
    psd_mean = psd_acc / weight_acc
    total_power = float(np.sum(psd_mean)) * df
    return _WelchSpectrum(
        freqs=freqs,
        psd=psd_mean,
        df=df,
        eff_dur_s=dur_acc / weight_acc,
        total_power=total_power,
    )


def _old_mains_hum(
    samples: np.ndarray,
    *,
    sample_rate: int,
    hum_freqs: tuple[float, ...] = (50.0, 60.0),
    harmonics: int = 4,
    bandwidth_hz: float = 2.0,
    threshold_ratio: float = 0.05,
) -> dict[str, Any]:
    if samples.size < sample_rate * HUM_MIN_SEC:
        return {"hum_detected": False, "reason": "clip too short to analyze"}

    pcm = np.ascontiguousarray(samples, dtype=np.float64)
    levels = frame_levels_db(pcm, sample_rate)
    prof = profile_from_levels(levels, whole_track=True)
    if prof is None:
        ratios = {f"{int(base)}hz_ratio": 0.0 for base in hum_freqs}
        return {
            "hum_detected": False,
            "dominant_frequency": f"{int(hum_freqs[0])}hz_ratio",
            "energy_ratios": ratios,
            "threshold_ratio": threshold_ratio,
            "hum_db": None,
            "prominence_db": 0.0,
            "harmonics_detected": 0,
            "recommendation": None,
        }

    segments = _old_segments(pcm, levels, prof, sample_rate)
    spectrum = _old_welch(segments, sample_rate)
    min_audible_db = prof.voice_db - HUM_UNDER_SPEECH_DB
    candidates = [
        _evaluate_hum_candidate(spectrum, base, harmonics, bandwidth_hz, min_audible_db)
        for base in hum_freqs
    ]
    ratios = {c.key: c.energy_ratio for c in candidates}
    detected_candidates = [c for c in candidates if c.detected]
    if detected_candidates:
        dominant = max(
            detected_candidates,
            key=lambda c: (c.hum_power, c.harmonics_detected, c.fundamental_prominence_db),
        )
        hum_detected = True
        hum_db: float | None = round(10.0 * math.log10(dominant.hum_power), 1)
    else:
        dominant = max(
            candidates,
            key=lambda c: (c.energy_ratio, c.harmonics_detected, c.max_prominence_db),
        )
        hum_detected = False
        hum_db = None

    return {
        "hum_detected": hum_detected,
        "dominant_frequency": dominant.key,
        "energy_ratios": ratios,
        "threshold_ratio": threshold_ratio,
        "hum_db": hum_db,
        "prominence_db": round(dominant.max_prominence_db, 2),
        "harmonics_detected": dominant.harmonics_detected,
        "recommendation": (
            f"Mains hum detected around {dominant.key}; add a notch filter or raise the "
            "highpass cutoff."
            if hum_detected
            else None
        ),
    }


def _noise(seconds: float, level: float, seed: int, hum: float = 0.0) -> np.ndarray:
    n = round(seconds * RATE)
    t = np.arange(n) / RATE
    rng = np.random.default_rng(seed)
    out = rng.standard_normal(n) * level
    for k in (1, 2, 3):
        out += hum / k * np.sin(2 * np.pi * 50.0 * k * t)
    return out


def _speech(seconds: float, seed: int) -> np.ndarray:
    n = round(seconds * RATE)
    t = np.arange(n) / RATE
    rng = np.random.default_rng(seed)
    return 0.3 * np.sin(2 * np.pi * 190.0 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 3.0 * t)) + (
        rng.standard_normal(n) * 0.01
    )


def _quiet_runs() -> np.ndarray:
    parts = []
    for i in range(6):
        parts += [_speech(1.3, i), _noise(3.1, 0.002, 10 + i, hum=0.004)]
    return np.concatenate(parts)


def _no_contrast() -> np.ndarray:
    return _noise(30.0, 0.02, 21, hum=0.01)


def _gated() -> np.ndarray:
    parts = []
    for i in range(5):
        parts += [_speech(2.2, 30 + i), np.zeros(round(2.9 * RATE))]
    return np.concatenate(parts)


CASES = {
    "quiet_runs": _quiet_runs,
    "no_contrast": _no_contrast,
    "gated": _gated,
    "digital_silence": lambda: np.zeros(10 * RATE),
    "under_two_seconds": lambda: _noise(1.5, 0.01, 40, hum=0.01),
    "hum_only": lambda: _noise(12.0, 0.0005, 41, hum=0.02),
}


@pytest.mark.parametrize("chunk", [1000, 1_048_576])
@pytest.mark.parametrize("name", sorted(CASES))
def test_the_streamed_result_equals_the_frozen_in_memory_result(name: str, chunk: int) -> None:
    samples = CASES[name]().astype(np.float32)

    streamed = mains_hum_stream(lambda: array_chunks(samples, chunk), sample_rate=RATE)

    assert streamed == _old_mains_hum(samples, sample_rate=RATE)
    assert mains_hum_samples(samples, sample_rate=RATE) == streamed


def test_the_cases_cover_both_run_selections_and_both_outcomes() -> None:
    seen = set()
    for name in ("quiet_runs", "no_contrast", "gated", "hum_only"):
        samples = CASES[name]().astype(np.float32)
        levels = frame_levels_db(samples, RATE)
        prof = profile_from_levels(levels, whole_track=True)
        assert prof is not None
        runs = health_diagnostics._analysis_runs(samples.size, levels, prof, RATE)
        seen.add((prof.has_contrast, runs == [(0, samples.size)]))
    assert (True, False) in seen
    assert (False, True) in seen
    assert any(
        mains_hum_samples(CASES[n]().astype(np.float32), sample_rate=RATE)["hum_detected"]
        for n in CASES
    )


def _chunked(samples: np.ndarray, size: int) -> Callable[[], Iterator[np.ndarray]]:
    return lambda: array_chunks(samples, size)


def test_a_run_that_crosses_a_chunk_edge_reads_the_same_samples() -> None:
    samples = _quiet_runs().astype(np.float32)
    expected = _old_mains_hum(samples, sample_rate=RATE)

    for chunk in (999, 8191, 16384, 16385):
        assert mains_hum_stream(_chunked(samples, chunk), sample_rate=RATE) == expected


def test_the_reader_holds_at_most_a_chunk_and_a_window(monkeypatch: pytest.MonkeyPatch) -> None:
    samples = _no_contrast().astype(np.float32)
    chunk = 4000
    peak: list[int] = []

    class Tracking(SequentialWindowReader):
        def window_samples(self, start: int, end: int):  # type: ignore[no-untyped-def]
            out = super().window_samples(start, end)
            peak.append(self.buffered_samples)
            return out

    monkeypatch.setattr(health_diagnostics, "SequentialWindowReader", Tracking)

    mains_hum_stream(lambda: array_chunks(samples, chunk), sample_rate=RATE)

    assert peak
    assert max(peak) <= chunk + HUM_MIN_NFFT


def test_a_short_second_pass_raises_instead_of_analysing_less() -> None:
    samples = _no_contrast().astype(np.float32)
    calls = []

    def open_pcm():  # type: ignore[no-untyped-def]
        calls.append(1)
        return array_chunks(samples if len(calls) == 1 else samples[: samples.size // 2], 5000)

    with pytest.raises(ValueError, match="audio changed"):
        mains_hum_stream(open_pcm, sample_rate=RATE)


@pytest.mark.parametrize("name", ["under_two_seconds", "digital_silence"])
def test_the_too_short_and_silent_results_never_open_a_second_pass(name: str) -> None:
    data = CASES[name]().astype(np.float32)
    opened: list[int] = []

    def open_pcm() -> Iterator[np.ndarray]:
        opened.append(1)
        return array_chunks(data, 3000)

    mains_hum_stream(open_pcm, sample_rate=RATE)

    assert opened == [1]


def test_detect_mains_hum_on_a_file_equals_the_frozen_result_without_a_whole_decode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    samples = _quiet_runs()
    path = tmp_path / "hum.wav"
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(RATE)
        wf.writeframes(np.round(samples * 32767).astype("<i2").tobytes())
    expected = _old_mains_hum(load_mono_full(path, sample_rate=RATE), sample_rate=RATE)

    def refuse(*_a: Any, **_k: Any) -> None:
        raise AssertionError("decoded the whole file")

    monkeypatch.setattr(FFmpegEngine, "decode_full_f32", refuse)

    assert detect_mains_hum(path) == expected


def test_an_exception_mid_pass_leaves_no_live_ffmpeg(tmp_path: Path) -> None:
    path = tmp_path / "long.wav"
    pcm = (_noise(60.0, 0.05, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(44100)
        wf.writeframes(np.repeat(pcm, 6)[: 44100 * 60].tobytes())
    real = FFmpegEngine.stream_mono_f32

    def small(self, p, *, sample_rate):  # type: ignore[no-untyped-def]
        return real(self, p, sample_rate=sample_rate, chunk_frames=1000)

    def boom(chunks: Any, *args: Any, **kwargs: Any) -> np.ndarray:
        next(chunks)
        raise RuntimeError("boom")

    with (
        spawned_ffmpeg() as procs,
        patch.object(FFmpegEngine, "stream_mono_f32", small),
        patch.object(health_diagnostics, "frame_rms_db_stream", boom),
        pytest.raises(RuntimeError, match="boom") as held,
    ):
        detect_mains_hum(path, sample_rate=RATE)
    assert held.value is not None
    assert procs
    assert all(proc.poll() is not None for proc in procs)
