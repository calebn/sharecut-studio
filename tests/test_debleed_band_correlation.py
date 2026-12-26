"""The blocked band correlation returns the same bytes as the per-window-copy expression."""

from __future__ import annotations

import numpy as np
import pytest

from podcast_mcp.engines import debleed_pair_frames as frames


def _reference(vp: np.ndarray, pp: np.ndarray, *, window_frames: int, n_total: int) -> np.ndarray:
    """The implementation before the blocked rewrite, kept unchanged."""
    w = frames._correlation_window(window_frames, n_total)
    n_frames = vp.shape[0] - 2 * (w // 2)
    v_win = np.lib.stride_tricks.sliding_window_view(vp, w, axis=0)[:n_frames]
    p_win = np.lib.stride_tricks.sliding_window_view(pp, w, axis=0)[:n_frames]
    v_c = v_win - np.mean(v_win, axis=2, keepdims=True)
    p_c = p_win - np.mean(p_win, axis=2, keepdims=True)
    num = np.sum(v_c * p_c, axis=2)
    v_var = np.sum(v_c * v_c, axis=2)
    p_var = np.sum(p_c * p_c, axis=2)
    denom = np.sqrt(np.maximum(v_var * p_var, 0.0)) + frames.NUM_GUARD
    corr_fb = np.clip(num / denom, -1.0, 1.0)
    weights = p_var
    w_sum = np.sum(weights, axis=1)
    active = w_sum > frames.NUM_GUARD
    out = np.zeros(n_frames, dtype=np.float64)
    out[active] = np.sum(corr_fb[active] * weights[active], axis=1) / w_sum[active]
    return np.clip(out, -1.0, 1.0)


def _bands(kind: str, rows: int, n_bands: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    x = rng.random((rows, n_bands))
    third = slice(rows // 3, 2 * rows // 3 + 1)
    if kind == "silent_middle":
        x[third] = 0.0
    elif kind == "constant":
        x[:] = 0.7
    elif kind == "zero":
        x[:] = 0.0
    elif kind == "negative_zero":
        x[:] = -0.0
    elif kind == "denormal":
        x *= 1e-310
    elif kind == "huge":
        x *= 1e150
    elif kind == "nan":
        x[rows // 2, 0] = np.nan
    elif kind == "inf":
        x[rows // 2, -1] = np.inf
    return x


KINDS = (
    "random",
    "silent_middle",
    "constant",
    "zero",
    "negative_zero",
    "denormal",
    "huge",
    "nan",
    "inf",
)


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
@pytest.mark.parametrize("dtype", [np.float64, np.float32])
@pytest.mark.parametrize("n_total", [1, 2, 7, 1023, 1024, 1025, 2049, 6000])
@pytest.mark.parametrize("window_frames", [5, 13, 41])
@pytest.mark.parametrize("kind", KINDS)
def test_matches_reference_bytes(
    kind: str, window_frames: int, n_total: int, dtype: type[np.floating]
) -> None:
    pad = frames._correlation_window(window_frames, n_total) // 2
    with np.errstate(over="ignore"):
        vp = _bands(kind, n_total + 2 * pad, 24, 1).astype(dtype)
        pp = _bands(kind, n_total + 2 * pad, 24, 2).astype(dtype)
    kwargs = {"window_frames": window_frames, "n_total": n_total}

    got = frames._band_correlation_rows(vp, pp, **kwargs)
    want = _reference(vp, pp, **kwargs)

    assert got.dtype == want.dtype
    assert got.shape == want.shape == (n_total,)
    assert got.tobytes() == want.tobytes()


@pytest.mark.parametrize("n_total", [8192, 8193, 20481])
def test_matches_reference_bytes_for_many_frames(n_total: int) -> None:
    """8193 and 20481 frames leave one row in the last block."""
    pad = frames._correlation_window(13, n_total) // 2
    vp = _bands("random", n_total + 2 * pad, 24, 1)
    pp = _bands("random", n_total + 2 * pad, 24, 2)
    kwargs = {"window_frames": 13, "n_total": n_total}

    got = frames._band_correlation_rows(vp, pp, **kwargs)

    assert got.tobytes() == _reference(vp, pp, **kwargs).tobytes()


@pytest.mark.parametrize("n_total", [1, 2, 7, 257, 6000])
@pytest.mark.parametrize("window_frames", [5, 13, 41])
def test_one_band_matches_reference(window_frames: int, n_total: int) -> None:
    """With one band the reference sums each window pairwise, so from 8 frames on it may differ
    in the last bits. The product always passes ``_N_SPEECH_BANDS`` bands."""
    w = frames._correlation_window(window_frames, n_total)
    vp = _bands("random", n_total + 2 * (w // 2), 1, 1)
    pp = _bands("random", n_total + 2 * (w // 2), 1, 2)
    kwargs = {"window_frames": window_frames, "n_total": n_total}

    got = frames._band_correlation_rows(vp, pp, **kwargs)
    want = _reference(vp, pp, **kwargs)

    if w < 8:
        assert got.tobytes() == want.tobytes()
    else:
        np.testing.assert_allclose(got, want, rtol=0.0, atol=1e-12)
