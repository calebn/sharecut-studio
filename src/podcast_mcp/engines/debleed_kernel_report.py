"""Which de-bleed kernels this process runs, for ``podcast doctor`` and the desktop freeze."""

from __future__ import annotations

import importlib.util
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from podcast_mcp.engines import debleed_kernels, debleed_pair_frames, debleed_spectral
from podcast_mcp.util import host_platform

KernelState = Literal["compiled", "not built", "does not load", "numpy differs", "rejected"]
WIENER_SUMS = "Wiener sums"
_PREFIX = "de-bleed kernels: "


@dataclass(frozen=True)
class KernelReport:
    states: Mapping[str, KernelState]
    apple_silicon: bool

    @property
    def complete(self) -> bool:
        """Every kernel a desktop build must run compiled does.

        On Apple Silicon numpy fuses the Wiener sums, so numpy runs those; nothing else
        is excused.
        """
        missing = {name: state for name, state in self.states.items() if state != "compiled"}
        return not missing or (self.apple_silicon and missing == {WIENER_SUMS: "numpy differs"})

    @property
    def built(self) -> bool:
        return any(state != "not built" for state in self.states.values())

    @property
    def line(self) -> str:
        if not self.built:
            return _PREFIX + "numpy (not built)"
        if all(state == "compiled" for state in self.states.values()):
            return _PREFIX + "compiled"
        if self.complete:
            return _PREFIX + "compiled; Wiener sums on numpy (expected on Apple Silicon)"
        return _PREFIX + ", ".join(f"{name}: {state}" for name, state in self.states.items())


def kernel_report() -> KernelReport:
    extension = debleed_kernels.load_extension()
    present = importlib.util.find_spec("podcast_mcp.engines._debleed_ckernels") is not None

    def state(chosen: object, reference: object) -> KernelState:
        if chosen is not reference:
            return "compiled"
        if extension is None:
            return "does not load" if present else "not built"
        return "rejected"

    sums = state(debleed_spectral._normal_equations, debleed_spectral._normal_equations_numpy)
    if (
        sums == "rejected"
        and extension is not None
        and debleed_kernels.only_numpy_rounds_differently(
            debleed_spectral._normal_equations_numpy, extension
        )
    ):
        sums = "numpy differs"
    return KernelReport(
        states={
            "band correlation": state(
                debleed_pair_frames._correlate, debleed_pair_frames._band_correlation_numpy
            ),
            WIENER_SUMS: sums,
            "postfilter gain": state(
                debleed_spectral._gain_recursion, debleed_spectral._gain_recursion_numpy
            ),
        },
        apple_silicon=(
            host_platform.current().name == "macos" and host_platform.machine() == "arm64"
        ),
    )
