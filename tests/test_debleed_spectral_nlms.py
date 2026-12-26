"""The taps-first NLMS tracker returns the same bytes as the bins-first one it replaced."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pytest

from podcast_mcp.engines import debleed_spectral as spectral

RIDGE = 0.012


@dataclass(frozen=True)
class _ReferenceHistory:
    """``_TapHistory`` before the rewrite, one row per bin, kept unchanged."""

    newest_first: np.ndarray
    n_frames: int
    num_taps: int

    @classmethod
    def of(cls, spec_x: np.ndarray, num_taps: int, pre_taps: int) -> _ReferenceHistory:
        n_frames, n_bins = spec_x.shape
        after = max(pre_taps, 0)
        before = max(num_taps - 1 - pre_taps, 0)
        rows = np.zeros((n_bins, after + n_frames + before), dtype=np.complex128)
        rows[:, after : after + n_frames] = spec_x[::-1].T
        return cls(rows[:, after - pre_taps :], n_frames, num_taps)

    def start(self, frame: int) -> int:
        return self.n_frames - 1 - frame

    def frames(self, mask: np.ndarray) -> np.ndarray:
        windows = np.lib.stride_tricks.sliding_window_view(self.newest_first, self.num_taps, axis=1)
        return np.ascontiguousarray(
            windows[:, self.n_frames - 1 - np.flatnonzero(mask)].transpose(1, 0, 2)
        )

    def power(self) -> np.ndarray:
        tap_power = np.abs(self.newest_first) ** 2
        total = np.zeros((tap_power.shape[0], self.n_frames), dtype=np.float64)
        for k in range(self.num_taps):
            total += tap_power[:, k : k + self.n_frames]
        return np.ascontiguousarray(total[:, ::-1].T)


def _reference(
    taps: _ReferenceHistory,
    spec_y: np.ndarray,
    h_init: np.ndarray,
    adapt_mask: np.ndarray,
    *,
    step_size: float,
    ridge_ratio: float,
) -> np.ndarray:
    """``_predict_with_nlms_tracking`` before the rewrite, kept unchanged."""
    n_taps = taps.num_taps
    h = h_init.copy()
    pred = np.empty(spec_y.shape, dtype=np.complex128)
    power = taps.power()
    denom = power + np.maximum(ridge_ratio * np.mean(power, axis=0), spectral._NUM_GUARD)
    history = taps.newest_first
    history_conj = np.conj(history)
    products = np.empty_like(h)
    adapts = adapt_mask & (step_size > 0.0)
    for t in range(taps.n_frames):
        now = slice(taps.start(t), taps.start(t) + n_taps)
        np.multiply(h, history[:, now], out=products)
        np.add.reduce(products, axis=1, out=pred[t])
        if adapts[t]:
            step = step_size * (spec_y[t] - pred[t]) / denom[t]
            np.multiply(step[:, None], history_conj[:, now], out=products)
            h += products
    return pred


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


def _run(
    kind: str, frames: int, bins: int, num_taps: int, pre_taps: int, step_size: float, dtype: type
) -> None:
    with np.errstate(all="ignore"):
        peer = _spec(kind, frames, bins, 1).astype(dtype)
        victim = _spec(kind, frames, bins, 2).astype(dtype)
        h_init = 0.2 * _spec("random", num_taps, bins, 3).T
        adapt = np.random.default_rng(4).random(frames) < 0.7
        taps = spectral._TapHistory.of(peer, num_taps, pre_taps)
        old = _ReferenceHistory.of(peer, num_taps, pre_taps)
        kwargs = {"step_size": step_size, "ridge_ratio": RIDGE}

        assert taps.power().tobytes() == old.power().tobytes()
        assert taps.frames(adapt).tobytes() == old.frames(adapt).tobytes()
        before = h_init.tobytes()
        got = spectral._predict_with_nlms_tracking(taps, victim, h_init, adapt, **kwargs)
        want = _reference(old, victim, h_init, adapt, **kwargs)

    assert h_init.tobytes() == before
    assert got.dtype == want.dtype
    assert got.shape == want.shape
    if kind in ("nan", "inf", "huge"):
        # Which NaN payload survives an add is not part of the output contract.
        np.testing.assert_array_equal(got, want)
    else:
        assert got.tobytes() == want.tobytes()


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
@pytest.mark.parametrize("dtype", [np.complex128, np.complex64])
@pytest.mark.parametrize(("frames", "bins"), [(1, 1), (2, 3), (7, 5), (63, 129), (101, 513)])
@pytest.mark.parametrize("kind", KINDS)
def test_matches_reference_bytes(kind: str, frames: int, bins: int, dtype: type) -> None:
    _run(kind, frames, bins, 7, 1, 0.08, dtype)


@pytest.mark.parametrize("step_size", [0.0, 0.08, 1.0])
@pytest.mark.parametrize("pre_taps", [0, 1, 2])
@pytest.mark.parametrize("num_taps", [1, 2, 3, 4, 5, 7, 8, 9, 12, 13, 33, 64])
def test_matches_reference_bytes_for_any_tap_count(
    num_taps: int, pre_taps: int, step_size: float
) -> None:
    for kind in ("random", "negative_zero", "real_bins"):
        _run(kind, 41, 17, num_taps, pre_taps, step_size, np.complex128)


@pytest.mark.parametrize("bins", [1, 33])
def test_matches_reference_bytes_past_numpys_buffer_size(bins: int) -> None:
    _run("random", 8193, bins, 7, 1, 0.08, np.complex128)
