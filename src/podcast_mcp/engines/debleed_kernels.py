"""Choose between a numpy kernel and its compiled twin, by comparing their output bytes.

``_debleed_ckernels`` exists only in a build made with ``PODCAST_BUILD_KERNELS=1``
(docs/setup.md § Compiled de-bleed kernel). numpy's float64 bytes depend on the numpy build
and the CPU, so the compiled kernel is used only if it matches numpy on this machine.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Callable, Iterator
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
# Past 8192 frames einsum works through a buffer, so one case is that long.
_PROBE_SPECTRA = ((64, 33, 7), (8200, 2, 2))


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
    compiled = _compiled_sums(reference, extension)

    def probe() -> bool:
        return all(_same_bytes(compiled(x, y), reference(x, y)) for x, y in _probe_spectra())

    def expected() -> bool:
        return only_numpy_rounds_differently(reference, extension)

    return compiled if _matches("Wiener sums", probe, expected) else reference


def only_numpy_rounds_differently(reference: NormalEquations, extension: ModuleType) -> bool:
    """Whether the Wiener probe fails because of numpy's rounding and not the compiled sums.

    True when the compiled sums return the bytes of a plain in-order sum, rounding every
    product, and ``reference`` does not. numpy on Apple Silicon fuses multiply-add there.
    A compiled kernel that is wrong itself differs from the plain sum, so this is False.
    """
    compiled = _compiled_sums(reference, extension)
    try:
        with np.errstate(all="ignore"):
            numpy_differs = False
            for x, y in _probe_spectra():
                plain = _plain_sums(x, y)
                if not _same_bytes(compiled(x, y), plain):
                    return False
                numpy_differs = numpy_differs or not _same_bytes(reference(x, y), plain)
            return numpy_differs
    except Exception:
        log.debug("compiled de-bleed Wiener sums could not be compared", exc_info=True)
        return False


def _compiled_sums(reference: NormalEquations, extension: ModuleType) -> NormalEquations:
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

    return compiled


def _probe_spectra() -> Iterator[tuple[np.ndarray, np.ndarray]]:
    for shape in _PROBE_SPECTRA:
        yield _probe_spectrum(shape, 1), _probe_spectrum(shape[:2], 2)


def _plain_sums(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The Wiener sums in frame order from +0.0. Separate real ufuncs keep every product unfused."""

    def total(a: np.ndarray, b: np.ndarray) -> np.ndarray:
        real = a.real * b.real - a.imag * b.imag
        imag = a.real * b.imag + a.imag * b.real
        out = np.empty(real.shape[1:], dtype=np.complex128)
        out.real = 0.0 + np.add.accumulate(real)[-1]
        out.imag = 0.0 + np.add.accumulate(imag)[-1]
        return out

    conj = np.conj(x)
    return total(conj[..., :, None], x[..., None, :]), total(conj, y[..., None])


def _same_bytes(got: tuple[np.ndarray, ...], want: tuple[np.ndarray, ...]) -> bool:
    return all(a.tobytes() == b.tobytes() for a, b in zip(got, want, strict=True))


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


def _matches(
    kernel: str, probe: Callable[[], bool], expected: Callable[[], bool] | None = None
) -> bool:
    try:
        # The probes overflow and underflow on purpose, whatever np.seterr the host set.
        with np.errstate(all="ignore"):
            matches = probe()
    except Exception:
        log.warning("compiled de-bleed %s failed its probe; using numpy", kernel, exc_info=True)
        return False
    if not matches:
        if expected is not None and expected():
            log.info("numpy rounds the de-bleed %s differently here; using numpy", kernel)
        else:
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
