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

_BANDS = 24
_PROBE_WINDOWS = (5, 13, 41)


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
    bands) go to
    ``reference``.
    """
    if extension is None:
        return reference

    def compiled(vp: np.ndarray, pp: np.ndarray, window: int) -> np.ndarray:
        if not all(
            x.dtype == np.float64
            and x.shape[1] == _BANDS
            and x.flags.c_contiguous
            and x.flags.aligned
            for x in (vp, pp)
        ):
            return reference(vp, pp, window)
        out = np.empty(vp.shape[0] - window + 1)
        extension.band_corr(vp, pp, window, out)
        return out

    try:
        vp, pp = _probe_rows(1), _probe_rows(2)
        with np.errstate(over="ignore"):  # the huge opposed rows overflow on purpose
            matches = all(
                compiled(vp, pp, w).tobytes() == reference(vp, pp, w).tobytes()
                for w in _PROBE_WINDOWS
            )
    except Exception:
        log.warning("compiled de-bleed kernel failed its probe; using numpy", exc_info=True)
        return reference
    if not matches:
        log.warning("compiled de-bleed kernel does not match numpy here; using numpy")
        return reference
    return compiled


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
