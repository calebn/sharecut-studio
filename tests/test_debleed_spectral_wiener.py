"""The tap-pair covariance gives the same Wiener filter bytes as the full einsum."""

from __future__ import annotations

import numpy as np
import pytest

from podcast_mcp.engines import debleed_spectral as spectral

RIDGE = 0.012


def _reference(
    taps: spectral._TapHistory,
    spec_y: np.ndarray,
    adapt_mask: np.ndarray,
    *,
    ridge_ratio: float,
) -> np.ndarray:
    """``_solve_multitap_wiener`` before the rewrite, kept unchanged."""
    x_p = taps.frames(adapt_mask)
    y_p = spec_y[adapt_mask]
    n_taps = taps.num_taps
    x_conj = np.conj(x_p)
    cov = np.einsum("tfi,tfj->fij", x_conj, x_p)
    rhs = np.einsum("tfi,tf->fi", x_conj, y_p)
    mean_diag = np.real(np.trace(cov, axis1=1, axis2=2)) / max(n_taps, 1)
    floor_guard = spectral._STFT_FLOOR_RATIO * max(float(np.max(mean_diag)), spectral._NUM_GUARD)
    reg = np.maximum(ridge_ratio * mean_diag, floor_guard)
    eye = np.eye(n_taps, dtype=np.complex128)[None, :, :]
    cov_reg = cov + reg[:, None, None] * eye
    return np.linalg.solve(cov_reg, rhs[:, :, None])[:, :, 0]


def _spec(kind: str, frames: int, bins: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    x = rng.standard_normal((frames, bins)) + 1j * rng.standard_normal((frames, bins))
    third = slice(frames // 3, 2 * frames // 3 + 1)
    if kind == "silent_middle":
        x[third] = 0.0
    elif kind == "zero":
        x[:] = 0.0
    elif kind == "negative_zero":
        x[:] = complex(-0.0, -0.0)
    elif kind == "real_bins":
        x.imag[:, 0] = -0.0
        x.imag[:, -1] = 0.0
    elif kind == "denormal":
        x *= 1e-310
    elif kind == "huge":
        x *= 1e150
    elif kind == "nan":
        x[frames // 2, 0] = np.nan
    elif kind == "inf":
        x[frames // 2, -1] = np.inf
    return x


KINDS = (
    "random",
    "silent_middle",
    "zero",
    "negative_zero",
    "real_bins",
    "denormal",
    "huge",
    "nan",
    "inf",
)


def _outcome(solve, *args) -> np.ndarray | str:
    try:
        return solve(*args, ridge_ratio=RIDGE)
    except np.linalg.LinAlgError as exc:
        return str(exc)


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
@pytest.mark.parametrize("dtype", [np.complex128, np.complex64])
@pytest.mark.parametrize(("frames", "bins"), [(1, 1), (2, 31), (7, 32), (63, 33), (101, 513)])
@pytest.mark.parametrize("num_taps", [1, 2, 7, 8])
@pytest.mark.parametrize("kind", KINDS)
def test_matches_reference_bytes(
    kind: str, num_taps: int, frames: int, bins: int, dtype: type
) -> None:
    with np.errstate(all="ignore"):
        peer = _spec(kind, frames, bins, 1).astype(dtype)
        victim = _spec(kind, frames, bins, 2).astype(dtype)
        adapt = np.random.default_rng(4).random(frames) < 0.7
        taps = spectral._TapHistory.of(peer, num_taps, 1)
        x_p = taps.frames(adapt)
        cov = spectral._covariance_by_tap_pair(x_p)
        full = np.einsum("tfi,tfj->fij", np.conj(x_p), x_p)
        got = _outcome(spectral._solve_multitap_wiener, taps, victim, adapt)
        want = _outcome(_reference, taps, victim, adapt)

    exact = kind not in ("nan", "inf", "huge")  # a NaN's sign and payload are not output
    if exact and spectral._tap_pairs_match_einsum():
        assert cov.tobytes() == full.tobytes()
    elif not exact:
        np.testing.assert_array_equal(got, want)
    if isinstance(want, str):
        assert got == want
    elif exact:
        assert got.dtype == want.dtype
        assert got.shape == want.shape
        assert got.tobytes() == want.tobytes()


@pytest.mark.parametrize("bins", [33, 34, 65, 257, 513])
@pytest.mark.parametrize("frames", [8192, 9000, 20000])
def test_matches_reference_bytes_past_numpys_buffer_size(frames: int, bins: int) -> None:
    """Past 8192 frames einsum sums a lone bin in another order than a bin among others."""
    peer, victim = _spec("random", frames, bins, 1), _spec("random", frames, bins, 2)
    adapt = np.ones(frames, dtype=bool)
    taps = spectral._TapHistory.of(peer, 7, 1)
    x_p = taps.frames(adapt)

    if spectral._tap_pairs_match_einsum():
        full = np.einsum("tfi,tfj->fij", np.conj(x_p), x_p)
        assert spectral._covariance_by_tap_pair(x_p).tobytes() == full.tobytes()
    got = spectral._solve_multitap_wiener(taps, victim, adapt, ridge_ratio=RIDGE)

    assert got.tobytes() == _reference(taps, victim, adapt, ridge_ratio=RIDGE).tobytes()


def test_uses_the_full_einsum_where_the_halves_are_not_mirrors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unused(_x_p: np.ndarray) -> np.ndarray:
        raise AssertionError("tap pairs used")

    monkeypatch.setattr(spectral, "_normal_equations", spectral._normal_equations_numpy)
    monkeypatch.setattr(spectral, "_tap_pairs_match_einsum", lambda: False)
    monkeypatch.setattr(spectral, "_covariance_by_tap_pair", unused)
    peer, victim = _spec("random", 50, 33, 1), _spec("random", 50, 33, 2)
    adapt = np.ones(50, dtype=bool)
    taps = spectral._TapHistory.of(peer, 7, 1)

    got = spectral._solve_multitap_wiener(taps, victim, adapt, ridge_ratio=RIDGE)

    assert got.tobytes() == _reference(taps, victim, adapt, ridge_ratio=RIDGE).tobytes()
