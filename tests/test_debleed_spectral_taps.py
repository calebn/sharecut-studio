"""The multi-tap canceller reads its regressors from one history per pair (#4461)."""

from __future__ import annotations

import numpy as np
import pytest

from podcast_mcp.engines import debleed_spectral as spectral

BINS = 33
RIDGE = 0.012


def _specs(frames: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    rng = np.random.default_rng(4)
    noise = rng.standard_normal((3, frames, BINS)) + 1j * rng.standard_normal((3, frames, BINS))
    peer = noise[0] * rng.random((frames, 1))
    victim = 0.2 * peer + 0.1 * np.roll(peer, 1, axis=0) + 0.02 * noise[1]
    adapt = rng.random(frames) < 0.5
    adapt[: min(frames, 10)] = True
    return peer, victim, adapt


def _tap_tensor(spec: np.ndarray, num_taps: int, pre_taps: int) -> np.ndarray:
    """``x[t, f, k] = spec[t - (k - pre_taps), f]``, zero outside the recording."""
    frames, bins = spec.shape
    taps = np.zeros((frames, bins, num_taps), dtype=np.complex128)
    for t in range(frames):
        for k in range(num_taps):
            source = t - (k - pre_taps)
            if 0 <= source < frames:
                taps[t, :, k] = spec[source]
    return taps


@pytest.mark.parametrize(("num_taps", "pre_taps"), [(7, 1), (7, 0), (5, 2), (3, 2), (1, 0)])
@pytest.mark.parametrize("frames", [4, 60])
def test_history_holds_the_taps_of_every_frame(frames: int, num_taps: int, pre_taps: int) -> None:
    peer, _, adapt = _specs(frames)
    expected = _tap_tensor(peer, num_taps, pre_taps)
    taps = spectral._TapHistory.of(peer, num_taps, pre_taps)
    np.testing.assert_array_equal(taps.frames(adapt), expected[adapt])
    np.testing.assert_allclose(taps.power(), np.sum(np.abs(expected) ** 2, axis=2), rtol=1e-12)


@pytest.mark.parametrize("step_size", [0.0, 0.08])
def test_prediction_follows_the_nlms_recursion(step_size: float) -> None:
    peer, victim, adapt = _specs(60)
    x = _tap_tensor(peer, 7, 1)
    taps = spectral._TapHistory.of(peer, 7, 1)
    h = spectral._solve_multitap_wiener(taps, victim, adapt, ridge_ratio=RIDGE)
    pred = spectral._predict_with_nlms_tracking(
        taps, victim, h, adapt, step_size=step_size, ridge_ratio=RIDGE
    )
    power = np.sum(np.abs(x) ** 2, axis=2)
    for t in range(60):
        expected = np.sum(h * x[t], axis=1)
        np.testing.assert_allclose(pred[t], expected, rtol=1e-9, atol=1e-12)
        if adapt[t]:
            error = victim[t] - expected
            normal = power[t] + RIDGE * power.mean(axis=0)
            h = h + (step_size * error / normal)[:, None] * np.conj(x[t])


def test_the_filter_removes_a_multi_tap_copy_of_the_peer() -> None:
    peer, victim, adapt = _specs(400)
    taps = spectral._TapHistory.of(peer, 7, 1)
    h = spectral._solve_multitap_wiener(taps, victim, adapt, ridge_ratio=1e-6)
    pred = spectral._predict_with_nlms_tracking(
        taps, victim, h, adapt, step_size=0.0, ridge_ratio=1e-6
    )
    left = np.mean(np.abs(victim[8:] - pred[8:]) ** 2) / np.mean(np.abs(victim[8:]) ** 2)
    assert left < 0.05


@pytest.mark.parametrize("freq_smooth", [True, False])
def test_postfilter_gain_follows_the_decision_directed_recursion(freq_smooth: bool) -> None:
    peer, victim, _ = _specs(40)
    residual, bleed = victim - 0.2 * peer, 0.2 * peer
    cfg = spectral.SpectralDebleedConfig(
        postfilter_freq_smooth=freq_smooth, preserve_room_floor=False
    )
    gate = np.linspace(0.0, 1.0, 40)
    gain = spectral._smoothed_postfilter_gain(victim, residual, bleed, gate, gate, cfg)

    alpha, floor = cfg.postfilter_dd_alpha, 10 ** (-cfg.postfilter_max_attenuation_db / 20)
    clean = np.abs(residual[0]) ** 2
    for t in range(40):
        power = np.abs(residual[t]) ** 2
        noise = np.maximum(cfg.postfilter_beta * np.abs(bleed[t]) ** 2, 1e-12)
        snr = alpha * clean / noise + (1 - alpha) * power / noise
        expected = np.clip(snr / (1 + snr), floor, 1.0)
        if freq_smooth:
            edged = np.concatenate([expected[:1], expected, expected[-1:]])
            expected = np.convolve(edged, [0.2, 0.6, 0.2], mode="valid")
        clean = expected**2 * power
        np.testing.assert_allclose(gain[t], 1 - gate[t] * (1 - expected), rtol=1e-9)
