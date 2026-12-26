"""The compiled band correlation returns numpy's bytes, or numpy runs."""

from __future__ import annotations

import importlib.util
import logging
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import cast

import numpy as np
import pytest

from podcast_mcp.engines import debleed_kernels
from podcast_mcp.engines import debleed_pair_frames as frames
from test_debleed_band_correlation import KINDS, _bands

_ROOT = Path(__file__).resolve().parents[1]
_EXTENSION = debleed_kernels.load_extension()
needs_extension = pytest.mark.skipif(_EXTENSION is None, reason="built without compiled kernels")
numpy_body = frames._band_correlation_numpy


def _inputs(kind: str, window: int, n_frames: int) -> tuple[np.ndarray, np.ndarray]:
    rows = n_frames + window - 1
    with np.errstate(over="ignore"):
        return _bands(kind, rows, 24, 1), _bands(kind, rows, 24, 2)


@needs_extension
@pytest.mark.filterwarnings("ignore::RuntimeWarning")
@pytest.mark.parametrize("n_frames", [1, 2, 7, 255, 256, 257, 6000])
@pytest.mark.parametrize("window", [5, 13, 41])
@pytest.mark.parametrize("kind", KINDS)
def test_compiled_matches_numpy_bytes(kind: str, window: int, n_frames: int) -> None:
    vp, pp = _inputs(kind, window, n_frames)
    out = np.empty(n_frames)

    _EXTENSION.band_corr(vp, pp, window, out)

    assert out.tobytes() == numpy_body(vp, pp, window).tobytes()


def _opposed_overflow(n_frames: int) -> tuple[np.ndarray, np.ndarray]:
    """Huge anticorrelated bands: numpy sums 24 values of -0.0 to +0.0."""
    ramp = 1e80 * np.arange(1.0, n_frames + 5.0)[:, None] * np.ones(24)
    return ramp, -ramp


@needs_extension
@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_compiled_keeps_numpys_zero_sign() -> None:
    vp, pp = _opposed_overflow(20)
    out = np.empty(20)

    _EXTENSION.band_corr(vp, pp, 5, out)

    assert out.tobytes() == np.zeros(20).tobytes()
    assert out.tobytes() == numpy_body(vp, pp, 5).tobytes()


@needs_extension
def test_pair_frames_runs_the_compiled_kernel(monkeypatch: pytest.MonkeyPatch) -> None:
    assert frames._correlate is not numpy_body
    calls: list[int] = []
    real = _EXTENSION.band_corr

    def counting(vp, pp, window, out) -> None:
        calls.append(window)
        real(vp, pp, window, out)

    monkeypatch.setattr(_EXTENSION, "band_corr", counting)
    rows = np.random.default_rng(3).random((500, 24))

    frames._band_correlation_rows(rows[:400], rows[100:], window_frames=13, n_total=400)

    assert calls == [13]


@needs_extension
@pytest.mark.parametrize(
    "rows, bands, window, frames_out",
    [(20, 24, 4, 17), (20, 23, 5, 16), (20, 24, 5, 17), (20, 24, 41, -20)],
)
def test_extension_refuses_shapes_that_do_not_match(
    rows: int, bands: int, window: int, frames_out: int
) -> None:
    x = np.zeros((rows, bands))
    with pytest.raises(ValueError):
        _EXTENSION.band_corr(x, x, window, np.empty(max(0, frames_out)))


@needs_extension
def test_extension_refuses_other_dtypes() -> None:
    x = np.zeros((9, 24), dtype=np.float32)
    with pytest.raises(ValueError, match="float64"):
        _EXTENSION.band_corr(x, x, 5, np.empty(5))


def test_a_missing_module_means_numpy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "podcast_mcp.engines._debleed_ckernels", None)

    extension = debleed_kernels.load_extension()

    assert extension is None
    assert debleed_kernels.select_band_correlation(numpy_body, extension) is numpy_body


@pytest.mark.parametrize(
    "error, warnings", [(ModuleNotFoundError("absent"), 0), (ImportError("invalid ELF header"), 1)]
)
def test_only_a_binary_that_cannot_load_is_logged(
    error: ImportError,
    warnings: int,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def failing(name: str) -> ModuleType:
        raise error

    monkeypatch.setattr(debleed_kernels.importlib, "import_module", failing)

    assert debleed_kernels.load_extension() is None
    assert len([r for r in caplog.records if r.levelno == logging.WARNING]) == warnings


def _fake(band_corr) -> ModuleType:
    return cast(ModuleType, SimpleNamespace(band_corr=band_corr))


def _exact(vp, pp, window, out) -> None:
    out[:] = numpy_body(vp, pp, window)


def test_a_matching_kernel_is_used_for_the_arrays_it_takes() -> None:
    calls: list[int] = []

    def counting(vp, pp, window, out) -> None:
        calls.append(window)
        _exact(vp, pp, window, out)

    chosen = debleed_kernels.select_band_correlation(numpy_body, _fake(counting))
    assert chosen is not numpy_body
    vp, pp = _inputs("random", 5, 9)
    buffer = np.zeros(vp.nbytes + 1, dtype=np.uint8)
    unaligned = buffer[1:].view(np.float64).reshape(vp.shape)
    unaligned[:] = vp
    assert unaligned.flags.c_contiguous and not unaligned.flags.aligned

    for x, y in (
        (unaligned, pp),
        (vp.astype(np.float32), pp.astype(np.float32)),
        (np.asfortranarray(vp), pp),
        (vp[:, :2], pp[:, :2]),
    ):
        calls.clear()
        assert chosen(x, y, 5).tobytes() == numpy_body(x, y, 5).tobytes()
        assert calls == []
    assert chosen(vp, pp, 5).tobytes() == numpy_body(vp, pp, 5).tobytes()
    assert calls == [5]


def _one_ulp_off(vp, pp, window, out) -> None:
    _exact(vp, pp, window, out)
    out[0] = np.nextafter(out[0], 2.0)


def _window_summed_backwards(vp, pp, window, out) -> None:
    out[:] = numpy_body(vp[::-1], pp[::-1], window)[::-1]


def _raising(vp, pp, window, out) -> None:
    raise TypeError("a stale binary with another signature")


def _negative_zero_on_overflow(vp, pp, window, out) -> None:
    _exact(vp, pp, window, out)
    huge = np.abs(pp).max(axis=1) > 1e70
    inside = np.lib.stride_tricks.sliding_window_view(huge, window).all(axis=1)
    out[inside & (out == 0.0)] = -0.0


@pytest.mark.parametrize(
    "wrong", [_one_ulp_off, _window_summed_backwards, _negative_zero_on_overflow, _raising]
)
def test_the_probe_rejects_a_wrong_kernel(wrong, caplog: pytest.LogCaptureFixture) -> None:
    assert debleed_kernels.select_band_correlation(numpy_body, _fake(wrong)) is numpy_body
    assert "using numpy" in caplog.text


def _hatch_build() -> ModuleType:
    spec = importlib.util.spec_from_file_location("hatch_build", _ROOT / "hatch_build.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _hook(module: ModuleType, root: Path):
    config = {"web-dist": "gui/web/dist", "wheel-web-dist": "podcast_mcp/gui/web_dist"}
    return module.SharecutBuildHook(str(root), config, None, None, str(root), "wheel")


@pytest.mark.parametrize("value", [None, "", "0"])
def test_a_build_that_does_not_ask_stays_pure(
    value: str | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _hatch_build()
    if value is None:
        monkeypatch.delenv(module.KERNELS_ENV, raising=False)
    else:
        monkeypatch.setenv(module.KERNELS_ENV, value)
    monkeypatch.setattr(module, "_compile_kernels", lambda *_: pytest.fail("compiled"))
    hook = _hook(module, tmp_path)
    build_data: dict = {"force_include": {}}

    hook.initialize("standard", build_data)

    assert hook.dependencies() == []
    assert build_data == {"force_include": {}}


@pytest.mark.parametrize("version", ["standard", "editable"])
def test_an_asked_for_compile_puts_the_binary_where_it_is_imported_from(
    version: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _hatch_build()
    monkeypatch.setenv(module.KERNELS_ENV, "1")
    (tmp_path / "src/podcast_mcp/engines").mkdir(parents=True)

    def fake_compile(root: Path, work: Path) -> Path:
        binary = work / "_debleed_ckernels.abi3.so"
        binary.write_bytes(b"binary")
        return binary

    monkeypatch.setattr(module, "_compile_kernels", fake_compile)
    hook = _hook(module, tmp_path)
    build_data: dict = {"force_include": {}}

    hook.initialize(version, build_data)

    assert hook.dependencies() == ["setuptools==81.0.0"]
    shipped = tmp_path / "src/podcast_mcp/engines/_debleed_ckernels.abi3.so"
    if version == "editable":
        assert shipped.read_bytes() == b"binary"
        assert build_data == {"force_include": {}}
    else:
        assert not shipped.exists()
        assert list(build_data["force_include"].values()) == [
            "podcast_mcp/engines/_debleed_ckernels.abi3.so"
        ]
        assert build_data["pure_python"] is False
        assert build_data["tag"].startswith("cp311-abi3-")
    hook.finalize(version, build_data, "")


def test_an_asked_for_compile_that_fails_fails_the_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    module = _hatch_build()
    monkeypatch.setenv(module.KERNELS_ENV, "1")

    def broken(root: Path, work: Path) -> Path:
        raise RuntimeError("no compiler")

    monkeypatch.setattr(module, "_compile_kernels", broken)

    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(work))

    with pytest.raises(RuntimeError, match="no compiler"):
        _hook(module, tmp_path).initialize("standard", {"force_include": {}})

    assert list(work.iterdir()) == []


@pytest.mark.parametrize(
    "platform, env, tag",
    [
        ("darwin", {}, "macosx_15_0_arm64"),
        (
            "darwin",
            {"ARCHFLAGS": "-arch x86_64", "MACOSX_DEPLOYMENT_TARGET": "11.0"},
            "macosx_11_0_x86_64",
        ),
        ("darwin", {"ARCHFLAGS": "-arch x86_64 -arch arm64"}, "macosx_15_0_universal2"),
        ("linux", {"ARCHFLAGS": "-arch x86_64"}, "macosx_15_0_arm64"),
    ],
)
def test_the_wheel_tag_follows_the_macos_build_target(
    platform: str, env: dict[str, str], tag: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = _hatch_build()
    for name in ("ARCHFLAGS", "MACOSX_DEPLOYMENT_TARGET"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    # A macOS 15 arm64 host; off darwin the host's tag is used as it is.
    monkeypatch.setattr("packaging.tags.platform_tags", lambda: iter(["macosx_15_0_arm64"]))
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    monkeypatch.setattr(module.sys, "platform", platform)

    assert module._platform_tag() == tag
