from __future__ import annotations

import shutil
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines import cleanup_detection as detection
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.process import run
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.project_state import render_cancel_scope

FIXTURE = Path(__file__).parent / "fixtures" / "word_boundary"
CLEAN = FIXTURE / "6241-61943-0003.wav"
RATE = 16000


def _samples() -> np.ndarray:
    with wave.open(str(CLEAN), "rb") as wav:
        return np.frombuffer(wav.readframes(wav.getnframes()), "<i2")


def _write(path: Path, samples: np.ndarray, channels: int = 1) -> Path:
    with wave.open(str(path), "wb") as wav:
        wav.setparams((channels, 2, RATE, 0, "NONE", "not compressed"))
        wav.writeframes(samples.astype("<i2").tobytes())
    return path


def test_real_source_and_exact_gain_only_float_conversion(tmp_path):
    baseline = detection.cleanup_evidence(CLEAN)
    assert baseline.clean and baseline.windows == 3
    assert baseline.min_local_gap_db > 35
    assert baseline.source_gap_db > 35
    path = tmp_path / "gain-only.wav"
    run(
        [
            resolve_ffmpeg(),
            "-y",
            "-i",
            str(CLEAN),
            "-af",
            "volume=-24dB",
            "-c:a",
            "pcm_f32le",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    scaled = detection.cleanup_evidence(path)
    assert scaled.clean
    assert scaled.min_local_gap_db == pytest.approx(baseline.min_local_gap_db, abs=0.01)
    assert scaled.source_gap_db == pytest.approx(baseline.source_gap_db, abs=0.01)


def test_previous_nominal_clean_fixture_does_not_prove_clean():
    assert not detection.cleanup_evidence(FIXTURE / "1988-147956-0023.wav").clean


@pytest.mark.parametrize("shape", ["short", "silence", "gated", "stereo", "mixed"])
def test_uncertain_or_locally_dirty_sources_keep_cleanup(tmp_path, shape):
    samples = _samples().copy()
    channels = 1
    if shape == "short":
        samples = samples[:RATE]
    elif shape == "silence":
        samples[:] = 0
    elif shape == "gated":
        samples[::] = 0
        samples[: RATE // 2] = _samples()[: RATE // 2]
    elif shape == "stereo":
        samples = np.repeat(samples, 2)
        channels = 2
    else:
        # Add a sustained noisy passage, not just a quieter/louder copy of the source.
        rng = np.random.default_rng(4456)
        noise = rng.integers(-2500, 2500, 2 * RATE, dtype=np.int16)
        samples = np.concatenate([samples[: 4 * RATE], noise, samples[4 * RATE :]])
    assert not detection.cleanup_evidence(_write(tmp_path / "control.wav", samples, channels)).clean


@pytest.mark.parametrize("seconds", [2, 4])
def test_exact_window_multiple_flushes_without_empty_tail(tmp_path, seconds):
    source = _write(tmp_path / "exact.wav", _samples()[: seconds * RATE])
    evidence = detection.cleanup_evidence(source)
    assert evidence.windows == seconds // 2
    assert evidence.reason != "insufficient source length"


@pytest.mark.parametrize("seconds", [0.25, 0.5, 1.0])
def test_short_noisy_tail_cannot_hide_in_previous_clean_window(tmp_path, seconds):
    rng = np.random.default_rng(44)
    samples = np.concatenate(
        [
            _samples()[: 6 * RATE],
            rng.integers(-2500, 2500, int(seconds * RATE), dtype=np.int16),
        ]
    )
    evidence = detection.cleanup_evidence(_write(tmp_path / "noisy-tail.wav", samples))
    assert not evidence.clean


def test_full_scale_crest_does_not_qualify(tmp_path):
    samples = _samples().copy()
    samples[12000] = 32767
    evidence = detection.cleanup_evidence(_write(tmp_path / "clipped.wav", samples))
    assert evidence.reason == "clipping"


def test_missing_astats_floor_remains_uncertain(monkeypatch):
    monkeypatch.setattr(detection.FFmpegEngine, "astats", lambda path: {})
    assert detection.cleanup_evidence(CLEAN).reason == "incomplete source health evidence"


def test_clean_decision_reused_only_for_unchanged_revision(tmp_path, monkeypatch):
    path = tmp_path / "source.wav"
    shutil.copyfile(CLEAN, path)
    original = detection._measure
    calls = []

    def measured(p):
        calls.append(p)
        return original(p)

    monkeypatch.setattr(detection, "_measure", measured)
    assert detection.cleanup_evidence(path).clean
    assert detection.cleanup_evidence(path).clean
    assert len(calls) == 1
    _write(path, np.zeros(RATE * 2, dtype=np.int16))
    assert not detection.cleanup_evidence(path).clean
    assert len(calls) == 2


def test_missing_source_keeps_cleanup_and_is_retried(tmp_path):
    path = tmp_path / "source.wav"
    assert not detection.cleanup_evidence(path).clean
    shutil.copyfile(CLEAN, path)
    assert detection.cleanup_evidence(path).clean


def test_cancel_during_scan_is_not_a_cleanup_decision(monkeypatch):
    original = detection.mains_hum_samples
    cancelled = False

    def finish_window(*args, **kwargs):
        nonlocal cancelled
        cancelled = True
        return original(*args, **kwargs)

    monkeypatch.setattr(detection, "mains_hum_samples", finish_window)
    with render_cancel_scope(lambda: cancelled), pytest.raises(CancelledProgress):
        detection.cleanup_evidence(CLEAN)
    monkeypatch.setattr(detection, "mains_hum_samples", original)
    assert detection.cleanup_evidence(CLEAN).clean
