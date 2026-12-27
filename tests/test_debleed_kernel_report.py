"""The kernel state ``podcast doctor`` prints and the desktop freeze requires."""

from __future__ import annotations

import pytest

from podcast_mcp.engines import debleed_kernels, debleed_pair_frames, debleed_spectral
from podcast_mcp.engines.debleed_kernel_report import KernelReport, kernel_report
from podcast_mcp.services.support import doctor

_NAMES = ("band correlation", "Wiener sums", "postfilter gain")
_APPLE = "compiled; Wiener sums on numpy (expected on Apple Silicon)"


def _report(*states: str, apple_silicon: bool = False) -> KernelReport:
    return KernelReport(dict(zip(_NAMES, states, strict=True)), apple_silicon)


@pytest.mark.parametrize("apple_silicon", [False, True])
def test_all_compiled_is_complete(apple_silicon: bool) -> None:
    report = _report("compiled", "compiled", "compiled", apple_silicon=apple_silicon)

    assert report.complete
    assert report.line == "de-bleed kernels: compiled"


def test_apple_silicon_may_run_the_wiener_sums_on_a_fused_numpy() -> None:
    report = _report("compiled", "numpy differs", "compiled", apple_silicon=True)

    assert report.complete
    assert report.line == f"de-bleed kernels: {_APPLE}"


@pytest.mark.parametrize(
    "states, apple_silicon",
    [
        (("compiled", "numpy differs", "compiled"), False),
        (("compiled", "rejected", "compiled"), True),
        (("compiled", "not built", "compiled"), True),
        (("rejected", "numpy differs", "compiled"), True),
        (("compiled", "compiled", "rejected"), True),
        (("numpy differs", "compiled", "compiled"), True),
    ],
)
def test_nothing_else_is_complete(states: tuple[str, ...], apple_silicon: bool) -> None:
    report = _report(*states, apple_silicon=apple_silicon)

    assert not report.complete
    assert report.line == "de-bleed kernels: " + ", ".join(
        f"{name}: {state}" for name, state in zip(_NAMES, states, strict=True)
    )


def _run_on_numpy(monkeypatch: pytest.MonkeyPatch) -> None:
    for module, name, reference in (
        (debleed_pair_frames, "_correlate", "_band_correlation_numpy"),
        (debleed_spectral, "_normal_equations", "_normal_equations_numpy"),
        (debleed_spectral, "_gain_recursion", "_gain_recursion_numpy"),
    ):
        monkeypatch.setattr(module, name, getattr(module, reference))
    monkeypatch.setattr(debleed_kernels, "load_extension", lambda: None)


@pytest.mark.parametrize(
    "present, packaged, status, line",
    [
        (False, False, "ok", "de-bleed kernels: numpy (not built)"),
        (False, True, "warn", "de-bleed kernels: numpy (not built)"),
        (
            True,
            False,
            "warn",
            "de-bleed kernels: " + ", ".join(f"{name}: does not load" for name in _NAMES),
        ),
    ],
)
def test_doctor_warns_when_an_install_that_should_run_the_kernels_does_not(
    monkeypatch: pytest.MonkeyPatch, present: bool, packaged: bool, status: str, line: str
) -> None:
    _run_on_numpy(monkeypatch)
    monkeypatch.delenv("PODCAST_MCP_FFMPEG_BUNDLE", raising=False)
    if packaged:
        monkeypatch.setenv("PODCAST_MCP_FFMPEG_BUNDLE", "sharecut-runtime/ffmpeg/bin")
    monkeypatch.setattr(
        "importlib.util.find_spec", lambda _name, *_a: object() if present else None
    )

    check = doctor._debleed_kernel_check()

    assert (check.status, check.message) == (status, line)
    assert not kernel_report().complete


def test_doctor_lists_the_kernels() -> None:
    lines = [c.message for c in doctor.run_doctor_checks().checks]

    assert kernel_report().line in lines
