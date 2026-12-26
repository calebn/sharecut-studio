"""Choose between a numpy kernel and its compiled twin, by comparing their output bytes.

``_debleed_ckernels`` exists only in a build made with ``PODCAST_BUILD_KERNELS=1``
(docs/setup.md § Compiled de-bleed kernel). numpy's float64 bytes depend on the numpy build
and the CPU, so the compiled kernel is used only if it matches numpy on this machine.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable
from types import ModuleType

import numpy as np

log = logging.getLogger(__name__)

# (victim rows, peer rows, odd window) -> one value per frame, ``len(rows) - window + 1``.
BandCorrelation = Callable[[np.ndarray, np.ndarray, int], np.ndarray]
# (x (t,f,k), y (t,f)) -> per-bin tap covariance (f,k,k) and cross-correlation (f,k).
NormalEquations = Callable[[np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray]]
# (noise_pow, inst_term, res_pow (t,f), alpha, min_gain, smooth, 3 weights) -> gain (t,f).
GainRecursion = Callable[
    [np.ndarray, np.ndarray, np.ndarray, float, float, bool, np.ndarray], np.ndarray
]

_BANDS = 24
_PROBE_WINDOWS = (5, 13, 41)
# Every remainder mod 4: a vectorized loop's tail differs with it.
_PROBE_BINS = (32, 33, 34, 35)


def load_extension() -> ModuleType | None:
    """The compiled module, or ``None``. A binary that is there but cannot load is logged."""
    try:
        return importlib.import_module("podcast_mcp.engines._debleed_ckernels")
    except ModuleNotFoundError:
        return None
    except ImportError:
        log.warning("compiled de-bleed kernel failed to load; using numpy", exc_info=True)
        return None


def select_band_correlation(
    reference: BandCorrelation, extension: ModuleType | None
) -> BandCorrelation:
    """The compiled kernel if it returns ``reference``'s bytes on the probe, else ``reference``.

    Arrays the extension does not take (not float64, not C-contiguous, not aligned, not 24
    bands) go to ``reference``.
    """
    if extension is None:
        return reference

    def compiled(vp: np.ndarray, pp: np.ndarray, window: int) -> np.ndarray:
        if not all(_takes(x, np.float64, 2) and x.shape[1] == _BANDS for x in (vp, pp)):
            return reference(vp, pp, window)
        out = np.empty(vp.shape[0] - window + 1)
        extension.band_corr(vp, pp, window, out)
        return out

    def probe() -> bool:
        vp, pp = _probe_rows(1), _probe_rows(2)
        # A build that assumes finite math handles a NaN otherwise. Its sign bit is not compared.
        holed = vp.copy()
        holed[120, ::5] = np.nan
        return all(
            compiled(vp, pp, w).tobytes() == reference(vp, pp, w).tobytes()
            and np.array_equal(compiled(holed, pp, w), reference(holed, pp, w), equal_nan=True)
            for w in _PROBE_WINDOWS
        )

    return compiled if _matches("band correlation", probe) else reference


def select_normal_equations(
    reference: NormalEquations, extension: ModuleType | None
) -> NormalEquations:
    """As :func:`select_band_correlation`, for the Wiener filter's sums.

    The compiled kernel takes complex128 ``(t, f, k)`` and ``(t, f)`` of two bins or more: numpy
    sums a lone bin in another order.
    """
    if extension is None:
        return reference

    def compiled(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        if not (
            _takes(x, np.complex128, 3)
            and _takes(y, np.complex128, 2)
            and y.shape == x.shape[:2]
            and x.shape[1] >= 2
        ):
            return reference(x, y)
        bins, taps = x.shape[1:]
        cov = np.empty((bins, taps, taps), dtype=np.complex128)
        rhs = np.empty((bins, taps), dtype=np.complex128)
        extension.normal_equations(x, y, cov, rhs)
        return cov, rhs

    def probe() -> bool:
        # Past 8192 frames einsum works through a buffer, so one case is that long.
        for shape in ((64, 33, 7), (8200, 2, 2)):
            x, y = _probe_spectrum(shape, 1), _probe_spectrum(shape[:2], 2)
            got, want = compiled(x, y), reference(x, y)
            if any(a.tobytes() != b.tobytes() for a, b in zip(got, want, strict=True)):
                return False
        return True

    return compiled if _matches("Wiener sums", probe) else reference


def select_gain_recursion(reference: GainRecursion, extension: ModuleType | None) -> GainRecursion:
    """As :func:`select_band_correlation`, for the postfilter's frame-by-frame gain."""
    if extension is None:
        return reference

    def compiled(
        noise_pow: np.ndarray,
        inst_term: np.ndarray,
        res_pow: np.ndarray,
        alpha: float,
        min_gain: float,
        smooth: bool,
        weights: np.ndarray,
    ) -> np.ndarray:
        planes = (noise_pow, inst_term, res_pow)
        if not (
            all(_takes(a, np.float64, 2) and a.shape == res_pow.shape for a in planes)
            and res_pow.shape[0] >= 1
            and res_pow.shape[1] >= (3 if smooth else 1)
            and _takes(weights, np.float64, 1)
            and weights.shape == (3,)
        ):
            return reference(noise_pow, inst_term, res_pow, alpha, min_gain, smooth, weights)
        out = np.empty_like(res_pow)
        extension.gain_recursion(*planes, alpha, min_gain, smooth, weights, out)
        return out

    def probe() -> bool:
        weights = np.array([0.2, 0.6, 0.2])
        for bins in _PROBE_BINS:
            noise, inst, res = (_probe_powers(seed, bins) for seed in (1, 2, 3))
            # A build that assumes finite math drops the NaN. Its sign bit is not compared.
            holed = res.copy()
            holed[24, ::5] = np.nan
            for smooth in (True, False):
                args = (noise, inst, res, 0.86, 0.2, smooth, weights)
                if compiled(*args).tobytes() != reference(*args).tobytes():
                    return False
                args = (noise, inst, holed, 0.86, 0.2, smooth, weights)
                if not np.array_equal(compiled(*args), reference(*args), equal_nan=True):
                    return False
        return True

    return compiled if _matches("postfilter gain", probe) else reference


def _takes(a: np.ndarray, dtype: type, ndim: int) -> bool:
    return a.dtype == dtype and a.ndim == ndim and a.flags.c_contiguous and a.flags.aligned


def _matches(kernel: str, probe: Callable[[], bool]) -> bool:
    try:
        # The probes overflow and underflow on purpose, whatever np.seterr the host set.
        with np.errstate(all="ignore"):
            matches = probe()
    except Exception:
        log.warning("compiled de-bleed %s failed its probe; using numpy", kernel, exc_info=True)
        return False
    if not matches:
        log.warning("compiled de-bleed %s does not match numpy here; using numpy", kernel)
    return matches


def _probe_rows(seed: int) -> np.ndarray:
    """Band rows on which a reordered or fused sum, or a lost zero sign, shows in the bytes."""
    rng = np.random.default_rng(seed)
    rows = rng.random((208, _BANDS)) * 10.0 ** rng.integers(-3, 4, (208, _BANDS))
    rows[48:96] = 0.0
    rows[96:104] = -0.0
    rows[104:112] *= 1e-310
    # Seeds 1 and 2 oppose each other here and overflow, so every band correlates as -0.0.
    rows[160:] = (1e80 if seed == 1 else -1e80) * np.arange(1.0, 49.0)[:, None]
    return rows


def _probe_spectrum(shape: tuple[int, ...], seed: int) -> np.ndarray:
    """Complex values on which a fused product or another summing order shows in the bytes."""
    rng = np.random.default_rng(seed)
    parts = rng.standard_normal((2, *shape)) * 10.0 ** rng.integers(-3, 4, (2, *shape))
    spec = parts[0] + 1j * parts[1]
    spec[:8] = 0.0
    spec[8:12] = complex(-0.0, -0.0)
    spec[12:16] *= 1e-310
    spec[:, -1] = spec[:, -1].real
    return spec


def _probe_powers(seed: int, bins: int) -> np.ndarray:
    """Powers over many magnitudes, with silent and denormal frames."""
    rng = np.random.default_rng(seed)
    powers = rng.random((48, bins)) * 10.0 ** rng.integers(-6, 7, (48, bins))
    powers[8:12] = 1e-12
    powers[12:16] *= 1e-310
    return powers
