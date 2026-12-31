"""Parity tests for the #7557 sound_window, dsp and boundary_snap speedups."""

from __future__ import annotations

import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.edits import boundary_snap
from podcast_mcp.edits.inaudible_cuts import InaudibleCutConfig
from podcast_mcp.edits.sound_window import (
    LEVEL_UNITS_PER_DB,
    DenseLevels,
    _dense_levels,
    _window_power,
)
from podcast_mcp.util import dsp
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.dsp import (
    DIGITAL_SILENCE_DB,
    DIGITAL_SILENCE_RMS,
    LOW_BAND,
    SPEECH_BAND,
    BandShape,
    band_filter,
    band_filters,
    frame_rms_db,
    sliding_rms_db,
)

RATE = 16000
FRAME = 160
BANDS = (SPEECH_BAND, LOW_BAND)


def _speech_like(seconds: float, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = round(seconds * RATE)
    t = np.arange(n) / RATE
    envelope = 0.5 * (1.0 + np.sin(2 * np.pi * 1.5 * t))
    out = 0.2 * envelope * np.sin(2 * np.pi * 220 * t) + 0.01 * rng.standard_normal(n)
    out[n // 3 : n // 3 + 4000] = 0.0
    return out.astype(np.float32)


def _reference_levels(
    samples: np.ndarray, picks: np.ndarray, frame: int = FRAME
) -> tuple[np.ndarray, ...]:
    """The levels ``_dense_levels`` read before the uniform-step path: one running sum."""
    exact = samples.astype(np.float64)
    buf = np.empty(exact.size + 1)
    buf[0] = 0.0
    full = _window_power(exact, frame, picks, buf)
    out = []
    for heard in band_filters(exact, RATE, BANDS):
        rms = np.sqrt(np.minimum(full, _window_power(heard, frame, picks, buf)) / frame)
        level = np.full(rms.shape, DIGITAL_SILENCE_DB)
        loud = rms >= DIGITAL_SILENCE_RMS
        level[loud] = 20.0 * np.log10(rms[loud])
        out.append(level)
    return tuple(out)


def _units(levels: np.ndarray) -> np.ndarray:
    return np.round(levels * LEVEL_UNITS_PER_DB).astype(np.int16)


class TestDenseLevelsUniformStep:
    def test_block_sizes_raised(self) -> None:
        assert DenseLevels._BLOCK_SEC == 8.0
        assert DenseLevels._LINE_BLOCK_CACHE_LIMIT == 2048

    @pytest.mark.parametrize("step", [1, 16, 32])
    def test_uniform_picks_match_running_sum(self, step: int) -> None:
        samples = _speech_like(1.5)
        picks = np.arange(4800, samples.size - FRAME - 4800, step)
        fast = _dense_levels(samples, RATE, FRAME, BANDS, picks)
        slow = _reference_levels(samples, picks)
        for got, want in zip(fast, slow, strict=True):
            assert np.array_equal(_units(got), _units(want))

    def test_non_uniform_picks_fall_back(self) -> None:
        samples = _speech_like(1.0)
        picks = np.array([4800, 4816, 4850, 5000, 5001, 6400])
        fast = _dense_levels(samples, RATE, FRAME, BANDS, picks)
        slow = _reference_levels(samples, picks)
        for got, want in zip(fast, slow, strict=True):
            assert np.array_equal(got, want)

    @pytest.mark.parametrize(
        "picks", [np.array([4800]), np.arange(4800, 4800 + 7 * 12, 7)], ids=["single", "step-7"]
    )
    def test_single_and_non_dividing_step_fall_back(self, picks: np.ndarray) -> None:
        samples = _speech_like(1.0)
        fast = _dense_levels(samples, RATE, FRAME, BANDS, picks)
        slow = _reference_levels(samples, picks)
        for got, want in zip(fast, slow, strict=True):
            assert np.array_equal(got, want)

    def test_short_span_is_empty(self) -> None:
        out = _dense_levels(np.zeros(10), RATE, FRAME, BANDS, np.array([0, 16]))
        assert [each.size for each in out] == [0, 0]


def _where_band_filters(samples: np.ndarray, bands: tuple[BandShape, ...]) -> list[np.ndarray]:
    """``band_filters`` as it gated zeros before: a masked copy per band."""
    size = dsp.next_fast_len(samples.size)
    spectrum = np.fft.rfft(samples, n=size)
    live = samples != 0.0
    return [
        np.where(
            live,
            np.fft.irfft(spectrum * dsp._band_gain_curve(size, RATE, band), n=size)[: samples.size],
            0.0,
        ).astype(samples.dtype, copy=False)
        for band in bands
    ]


class TestBandFiltersZeroGate:
    @pytest.mark.parametrize("dtype", [np.float32, np.float64])
    def test_zero_runs_match_masked_copy(self, dtype: type) -> None:
        samples = _speech_like(0.5).astype(dtype)
        samples[:100] = 0.0
        samples[-50:] = 0.0
        samples[2000:2600] = 0.0
        samples.setflags(write=False)
        got = band_filters(samples, RATE, BANDS)
        for each, want in zip(got, _where_band_filters(samples, BANDS), strict=True):
            assert each.dtype == samples.dtype
            assert np.array_equal(each, want)
            assert not np.any(each[samples == 0.0])
            assert each.flags.writeable

    def test_zero_runs_match_band_filter(self) -> None:
        samples = _speech_like(0.5).astype(np.float64)
        samples[2000:2600] = 0.0
        for band, each in zip(BANDS, band_filters(samples, RATE, BANDS), strict=True):
            assert np.array_equal(each, band_filter(samples, RATE, band))

    def test_all_live_and_short_inputs_unchanged(self) -> None:
        live = _speech_like(0.2).astype(np.float64) + 1.0
        for band, each in zip(BANDS, band_filters(live, RATE, BANDS), strict=True):
            assert np.array_equal(each, band_filter(live, RATE, band))
        short = np.zeros(10)
        assert all(each is short for each in band_filters(short, RATE, BANDS))


def _naive_frame_db(
    samples: np.ndarray, frame: int, hop: int, max_frames: int | None = None
) -> np.ndarray:
    squares = np.square(samples, dtype=np.float64)
    windows = np.lib.stride_tricks.sliding_window_view(squares, frame)[::hop]
    if max_frames is not None:
        windows = windows[:max_frames]
    rms = np.sqrt(np.mean(windows, axis=1))
    out = np.full(rms.shape, DIGITAL_SILENCE_DB)
    loud = rms >= DIGITAL_SILENCE_RMS
    out[loud] = 20.0 * np.log10(rms[loud])
    return out


def _atol(hop: int) -> float:
    # A running sum read every sample keeps ~1e-16 of the whole chunk's energy, which a
    # near-silent frame shows at 1e-10 dB; coarser hops are exact to 1e-11.
    return 1e-9 if hop == 1 else 1e-11


class TestStepBlockRms:
    @pytest.mark.parametrize("dtype", [np.float32, np.float64])
    @pytest.mark.parametrize(("frame", "hop"), [(160, 80), (160, 16), (160, 1), (480, 160)])
    @pytest.mark.parametrize("max_frames", [None, 0, 7, 10**6])
    def test_frame_rms_db_matches_windows(
        self, dtype: type, frame: int, hop: int, max_frames: int | None
    ) -> None:
        samples = _speech_like(0.6).astype(dtype)
        got = frame_rms_db(samples, frame, hop, max_frames=max_frames)
        want = _naive_frame_db(samples, frame, hop, max_frames)
        assert got.shape == want.shape
        np.testing.assert_allclose(got, want, atol=_atol(hop), rtol=0)

    @pytest.mark.parametrize(("frame", "hop"), [(160, 80), (160, 16), (160, 160), (160, 1)])
    def test_sliding_rms_db_matches_windows(self, frame: int, hop: int) -> None:
        samples = _speech_like(0.6)
        got = sliding_rms_db(samples, frame, hop)
        want = _naive_frame_db(samples, frame, hop)
        np.testing.assert_allclose(got, want, atol=_atol(hop), rtol=0)

    def test_silence_stays_digital_silence(self) -> None:
        samples = np.zeros(2000, dtype=np.float32)
        samples[1000:1100] = 0.3
        for got in (frame_rms_db(samples, 160, 80), sliding_rms_db(samples, 160, 16)):
            assert got[0] == DIGITAL_SILENCE_DB
            assert got.max() > -20.0

    def test_integer_samples_and_chunks(self) -> None:
        samples = (_speech_like(0.3) * 20000).astype(np.int16)
        with patch.object(dsp, "_RMS_CHUNK_FRAMES", 7):
            got = sliding_rms_db(samples, 160, 32)
            ring = frame_rms_db(samples, 160, 80)
        np.testing.assert_allclose(got, _naive_frame_db(samples, 160, 32), atol=1e-11, rtol=0)
        np.testing.assert_allclose(ring, _naive_frame_db(samples, 160, 80), atol=1e-11, rtol=0)

    def test_hop_equal_frame_unchanged(self) -> None:
        samples = _speech_like(0.3)
        got = frame_rms_db(samples, 160, 160)
        count = samples.size // 160
        windows = samples[: count * 160].reshape(count, 160)
        rms = np.sqrt(np.square(windows, dtype=np.float64).sum(axis=1) / 160)
        want = 20.0 * np.log10(np.maximum(rms, DIGITAL_SILENCE_RMS))
        np.testing.assert_allclose(got[rms > DIGITAL_SILENCE_RMS], want[rms > DIGITAL_SILENCE_RMS])


def _write_wav(path: Path, rate: int, seconds: float) -> None:
    n = round(rate * seconds)
    t = np.arange(n) / rate
    pcm = (0.3 * np.sin(2 * np.pi * 200 * t) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(pcm.tobytes())


def _refine(path: Path, coarse_rate: int = 16000) -> float:
    return boundary_snap.refine_zero_crossing_hires(
        path,
        0.5,
        config=InaudibleCutConfig(),
        coarse_rate=coarse_rate,
        min_time=0.0,
        max_time=1.0,
    )


class TestHiresRateProbe:
    def test_low_rate_file_is_opened_once_per_batch(self, tmp_path: Path) -> None:
        wav = tmp_path / "a.wav"
        _write_wav(wav, 16000, 1.0)
        real = boundary_snap.open_wav
        with (
            patch.object(boundary_snap, "open_wav", side_effect=real) as opened,
            batch_scope(),
        ):
            assert [_refine(wav) for _ in range(20)] == [0.5] * 20
        assert opened.call_count <= 1

    def test_rewritten_file_misses_the_batch_cache(self, tmp_path: Path) -> None:
        wav = tmp_path / "a.wav"
        _write_wav(wav, 16000, 1.0)
        with batch_scope():
            assert _refine(wav) == 0.5
            _write_wav(wav, 48000, 1.0)
            with patch.object(boundary_snap, "open_wav", wraps=boundary_snap.open_wav) as opened:
                _refine(wav)
            # One open to learn the new rate, one to read the hires window.
            assert opened.call_count == 2

    def test_outside_a_batch_every_call_opens(self, tmp_path: Path) -> None:
        wav = tmp_path / "a.wav"
        _write_wav(wav, 16000, 1.0)
        with patch.object(boundary_snap, "open_wav", wraps=boundary_snap.open_wav) as opened:
            for _ in range(3):
                assert _refine(wav) == 0.5
        assert opened.call_count == 3

    def test_unreadable_files_keep_the_center(self, tmp_path: Path) -> None:
        junk = tmp_path / "junk.wav"
        junk.write_bytes(b"not a wav")
        with batch_scope():
            assert _refine(junk) == 0.5
        assert _refine(tmp_path / "missing.wav") == 0.5

    def test_native_rate_above_coarse_still_refines(self, tmp_path: Path) -> None:
        wav = tmp_path / "hi.wav"
        _write_wav(wav, 44100, 1.0)
        with batch_scope():
            assert abs(_refine(wav) - 0.5) <= boundary_snap.HIRES_REFINE_RADIUS_SEC
