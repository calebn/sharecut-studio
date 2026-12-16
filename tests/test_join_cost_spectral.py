"""Unit tests for Vepa/King-style spectral join costs."""

from __future__ import annotations

import numpy as np

from podcast_mcp.edits.join_cost_spectral import (
    SpectralJoinDetector,
    _mel_filterbank,
    lpc_burg,
    lpc_to_lsf,
    measure_spectral_side,
    mfcc_vector,
    score_spectral_join,
)
from podcast_mcp.edits.join_detectors import DetectorHit, JoinDetector


def test_mel_filterbank_is_shared_and_read_only() -> None:
    first = _mel_filterbank(16000, 256)
    assert _mel_filterbank(16000, 256) is first
    assert not first.flags.writeable
    assert _mel_filterbank(16000, 512) is not first


def test_lpc_burg_stable_on_tone() -> None:
    sr = 16000
    t = np.arange(int(0.05 * sr)) / sr
    x = np.sin(2 * np.pi * 220 * t)
    a = lpc_burg(x, 16)
    assert a.shape == (16,)
    assert np.all(np.isfinite(a))


def test_lpc_to_lsf_in_unit_interval() -> None:
    sr = 16000
    t = np.arange(int(0.04 * sr)) / sr
    x = np.sin(2 * np.pi * 300 * t)
    a = lpc_burg(x, 12)
    lsf = lpc_to_lsf(a)
    assert lsf.shape == (12,)
    assert np.all(lsf > 0)
    assert np.all(lsf < np.pi)


def test_lpc_to_lsf_matches_polynomial_roots_across_full_band() -> None:
    """Phase-unrotated P/Q search recovers all true roots above 2.2 rad too (#1449)."""
    rng = np.random.default_rng(7)
    white_a = lpc_burg(rng.normal(0.0, 0.1, 400), 16)
    odd_a = lpc_burg(rng.normal(0.0, 0.1, 400), 15)
    # High-band AR filter: 8 complex-conjugate pole pairs placed above 2.2 rad.
    high_angles = np.linspace(2.25, 3.05, 8)
    poles = np.concatenate([0.85 * np.exp(1j * high_angles), 0.85 * np.exp(-1j * high_angles)])
    high_a = np.real(np.poly(poles)[1:])
    for coeffs in (white_a, odd_a, high_a, np.zeros(16, dtype=np.float64)):
        p = coeffs.size
        aa = np.concatenate([[1.0], coeffs])
        p_poly = np.zeros(p + 2, dtype=np.float64)
        q_poly = np.zeros(p + 2, dtype=np.float64)
        p_poly[: p + 1] = aa
        p_poly[1:] += aa[::-1]
        q_poly[: p + 1] = aa
        q_poly[1:] -= aa[::-1]
        exact = np.sort(
            np.concatenate([np.angle(np.roots(p_poly[::-1])), np.angle(np.roots(q_poly[::-1]))])
        )
        exact = exact[(exact > 1e-6) & (exact < np.pi - 1e-6)]
        got = lpc_to_lsf(coeffs)
        assert exact.shape == (p,)
        assert got.shape == (p,)
        assert np.all(np.diff(got) > 0.0)
        np.testing.assert_allclose(got, exact, atol=5e-4)
    # High-band filter roots above 2.2 rad (13 of 16) are recovered instead of spurious k*pi/(p+1) slots.
    high_lsf = lpc_to_lsf(high_a)
    assert np.sum(high_lsf > 2.2) == 13
    assert high_lsf[-1] > 3.0


def test_lpc_to_lsf_ignores_the_trivial_root_whatever_its_rounding() -> None:
    """Q(z)'s root at w = 0 is rounding noise; its sign must not add a near-zero LSF.

    A last-bit change in the LPC math (another BLAS kernel) once flipped that sign, which
    shifted every LSF by one slot and moved a join's risk by 0.02 between CI runners.
    """
    sr = 16000
    t = np.arange(sr // 10) / sr
    voice = sum(np.sin(2 * np.pi * 120 * k * t) / k for k in range(1, 12))
    hiss = 0.003 * np.random.default_rng(1).standard_normal(t.size)
    pcm = np.round((0.1 * voice * (0.5 + 0.5 * np.sin(2 * np.pi * 3.1 * t)) + hiss) * 32767)
    audio = pcm / 32768.0
    rng = np.random.default_rng(0)
    for start in range(0, audio.size - 400, 200):
        frame = audio[start : start + 400]
        base = measure_spectral_side(frame, sample_rate=sr, from_end=False).lsf
        assert base is not None
        assert base[0] > 1e-3
        for _ in range(4):
            nudged = frame * (1.0 + 1e-13 * rng.standard_normal(frame.size))
            lsf = measure_spectral_side(nudged, sample_rate=sr, from_end=False).lsf
            assert lsf is not None
            np.testing.assert_allclose(lsf, base, atol=1e-6)


def test_mfcc_vector_shape() -> None:
    sr = 16000
    x = np.random.default_rng(0).normal(0, 0.1, sr // 40)
    v = mfcc_vector(x, sr)
    assert v.shape == (13,)


def test_smooth_join_lower_than_spectral_mismatch() -> None:
    sr = 16000
    n = int(0.08 * sr)
    t = np.arange(n) / sr
    left = 0.3 * np.sin(2 * np.pi * 200 * t)
    right_same = 0.3 * np.sin(2 * np.pi * 200 * t)
    right_noise = np.random.default_rng(1).normal(0, 0.3, n)
    good = score_spectral_join(left, right_same, sample_rate=sr)
    bad = score_spectral_join(left, right_noise, sample_rate=sr)
    assert bad.weighted > good.weighted
    assert bad.mfcc >= good.mfcc * 0.9


def test_weighted_fusion_uses_paper_weights() -> None:
    sr = 16000
    n = int(0.06 * sr)
    left = np.sin(2 * np.pi * 180 * np.arange(n) / sr)
    right = np.random.default_rng(2).normal(0, 0.4, n)
    s = score_spectral_join(left, right, sample_rate=sr)
    expected = 0.15 * s.mfcc + 0.35 * s.lsf + 0.5 * s.mca
    assert abs(s.weighted - min(1.0, expected)) < 1e-6


def test_lsf_fires_on_formant_ish_mismatch() -> None:
    sr = 16000
    n = int(0.05 * sr)
    t = np.arange(n) / sr
    # Two-tone “formant” vs broadband noise
    left = 0.4 * np.sin(2 * np.pi * 400 * t) + 0.2 * np.sin(2 * np.pi * 1200 * t)
    right = np.random.default_rng(3).normal(0, 0.35, n)
    s = score_spectral_join(left, right, sample_rate=sr)
    assert s.lsf > 0.15


def test_spectral_adapter_preserves_scores_and_weights() -> None:
    samples = np.random.default_rng(4).normal(0, 0.1, 800)
    scores = score_spectral_join(samples, samples, sample_rate=16000)
    weights = {
        "mfcc_join_cost": 0.6,
        "lsf_mahalanobis": 0.7,
        "mca_join_cost": 0.8,
        "weighted_spectral_join": 0.9,
    }
    detector: JoinDetector = SpectralJoinDetector(samples, samples, 16000, weights)
    hits = detector.detect()
    assert all(isinstance(hit, DetectorHit) for hit in hits)
    assert [(hit.name, hit.score, hit.weight) for hit in hits] == [
        ("mfcc_join_cost", scores.mfcc, 0.6),
        ("lsf_mahalanobis", scores.lsf, 0.7),
        ("mca_join_cost", scores.mca, 0.8),
        ("weighted_spectral_join", scores.weighted, 0.9),
    ]


def test_cached_spectral_side_retains_the_lsf_failure_score(monkeypatch) -> None:
    from podcast_mcp.edits import join_cost_spectral as spectral

    rng = np.random.default_rng(5)
    left = rng.normal(0, 0.1, 800)
    right = rng.normal(0, 0.2, 800)
    weights = {
        "mfcc_join_cost": 0.6,
        "lsf_mahalanobis": 0.7,
        "mca_join_cost": 0.8,
        "weighted_spectral_join": 0.9,
    }
    detector = SpectralJoinDetector(left, right, 16_000, weights)
    successful = detector.detect()

    def fail_lpc(*args, **kwargs):
        raise RuntimeError("LPC evidence unavailable")

    monkeypatch.setattr(spectral, "lpc_burg", fail_lpc)
    left_side = measure_spectral_side(left, sample_rate=16_000, from_end=True)
    right_side = measure_spectral_side(right, sample_rate=16_000, from_end=False)
    reused = detector.detect(sides=(left_side, right_side))
    assert reused == detector.detect()
    assert reused[0] == successful[0]
    assert reused[1] == DetectorHit("lsf_mahalanobis", 0.5, 0.7, {"score": 0.5})
    assert reused[2] == successful[2]
