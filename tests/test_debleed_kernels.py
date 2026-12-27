"""Each compiled de-bleed kernel returns numpy's bytes, or numpy runs."""

from __future__ import annotations

import importlib.util
import logging
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import cast

import numpy as np
import pytest

from podcast_mcp.engines import debleed_kernels
from podcast_mcp.engines import debleed_pair_frames as frames
from podcast_mcp.engines import debleed_spectral as spectral
from podcast_mcp.engines.debleed_kernel_report import kernel_report
from test_debleed_band_correlation import KINDS, _bands
from test_debleed_spectral_wiener import KINDS as SPECTRUM_KINDS
from test_debleed_spectral_wiener import _spec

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


def _raising(*args) -> None:
    raise TypeError("a stale binary with another signature")


def _negative_zero_on_overflow(vp, pp, window, out) -> None:
    _exact(vp, pp, window, out)
    huge = np.abs(pp).max(axis=1) > 1e70
    inside = np.lib.stride_tricks.sliding_window_view(huge, window).all(axis=1)
    out[inside & (out == 0.0)] = -0.0


def _band_dropping_nan(vp, pp, window, out) -> None:
    """As a finite-math build: a NaN correlation reads as none."""
    _exact(vp, pp, window, out)
    out[np.isnan(out)] = 0.0


@pytest.mark.parametrize(
    "wrong",
    [
        _one_ulp_off,
        _window_summed_backwards,
        _negative_zero_on_overflow,
        _band_dropping_nan,
        _raising,
    ],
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


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("clang") is None, reason="needs clang")
def test_fast_math_in_cflags_does_not_reach_the_process_through_the_link(tmp_path: Path) -> None:
    source = tmp_path / "a.c"
    source.write_text("int one(void) { return 1; }\n", encoding="utf-8")
    library = tmp_path / "a.so"
    link = _hatch_build()._link_args(msvc=False)
    subprocess.run(
        ["clang", "-shared", "-fPIC", "-ffast-math", str(source), "-o", str(library), *link],
        check=True,
        timeout=60,
    )
    probe = (
        "import ctypes, sys; ctypes.CDLL(sys.argv[1]); "
        "smallest = float.fromhex('0x1p-1022'); assert smallest / 2.0 > 0.0"
    )

    subprocess.run([sys.executable, "-c", probe, str(library)], check=True, timeout=60)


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


def test_a_built_extension_runs_every_kernel_it_must() -> None:
    report = kernel_report()
    if not report.built:
        pytest.skip("built without compiled kernels")

    assert report.complete, report.line


def _in_order_sum(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Sum of ``a * b`` over axis 0 from +0.0, in order, rounding every product."""
    real = a.real * b.real - a.imag * b.imag
    imag = a.real * b.imag + a.imag * b.real
    out = np.empty(real.shape[1:], dtype=np.complex128)
    out.real = 0.0 + np.add.accumulate(real)[-1]
    out.imag = 0.0 + np.add.accumulate(imag)[-1]
    return out


def _numpy_sums_are_unfused() -> bool:
    """Whether numpy's Wiener sums round as the C kernel is written to, on the probe's inputs.

    Where they do not (a fused einsum), the probe rejects the C kernel and numpy runs.
    """
    with np.errstate(all="ignore"):
        for shape in ((64, 33, 7), (8200, 2, 2)):
            x = debleed_kernels._probe_spectrum(shape, 1)
            y = debleed_kernels._probe_spectrum(shape[:2], 2)
            conj = np.conj(x)
            want = (
                _in_order_sum(conj[..., :, None], x[..., None, :]),
                _in_order_sum(conj, y[..., None]),
            )
            got = spectral._normal_equations_numpy(x, y)
            if any(a.tobytes() != b.tobytes() for a, b in zip(got, want, strict=True)):
                return False
    return True


needs_unfused_sums = pytest.mark.skipif(
    not _numpy_sums_are_unfused(), reason="numpy's Wiener sums round differently here"
)

# kinds whose output can hold a NaN, whose sign bit is not output
_NAN_KINDS = ("nan", "inf", "huge")


def _assert_same(kind: str, got: np.ndarray, want: np.ndarray) -> None:
    assert got.shape == want.shape
    assert got.dtype == want.dtype
    if kind in _NAN_KINDS:
        np.testing.assert_array_equal(got, want)
    else:
        assert got.tobytes() == want.tobytes()


def _sums(x: np.ndarray, y: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    bins, taps = x.shape[1:]
    cov = np.full((bins, taps, taps), np.nan, dtype=np.complex128)
    rhs = np.full((bins, taps), np.nan, dtype=np.complex128)
    _EXTENSION.normal_equations(x, y, cov, rhs)
    return cov, rhs


@needs_extension
@needs_unfused_sums
@pytest.mark.filterwarnings("ignore::RuntimeWarning")
@pytest.mark.parametrize(
    "frames_, bins, taps",
    [
        (2, 2, 1),
        (1, 2, 7),
        (7, 3, 2),
        (63, 33, 7),
        (101, 34, 8),
        (101, 513, 7),
        (8193, 65, 3),
        (9000, 2, 7),
    ],
)
@pytest.mark.parametrize("kind", SPECTRUM_KINDS)
def test_compiled_wiener_sums_match_numpy_bytes(
    kind: str, frames_: int, bins: int, taps: int
) -> None:
    with np.errstate(all="ignore"):
        x = _spec(kind, frames_, bins * taps, 1).reshape(frames_, bins, taps)
        y = _spec(kind, frames_, bins, 2)
        got = _sums(x, y)
        want = spectral._normal_equations_numpy(x, y)

    for mine, theirs in zip(got, want, strict=True):
        _assert_same(kind, mine, theirs)


def _powers(kind: str, frames_: int, bins: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    x = rng.random((frames_, bins)) * 10.0 ** rng.integers(-6, 7, (frames_, bins))
    third = slice(frames_ // 3, 2 * frames_ // 3 + 1)
    if kind == "silent_middle":
        x[third] = 0.0
    elif kind == "zero":
        x[:] = 0.0
    elif kind == "negative_zero":
        x[:] = -0.0
    elif kind == "denormal":
        x *= 1e-310
    elif kind == "huge":
        x *= 1e250
    elif kind == "nan":
        x[frames_ // 2, 0] = np.nan
    elif kind == "inf":
        x[frames_ // 2, -1] = np.inf
    return x


_WEIGHTS = spectral._FREQ_SMOOTH_KERNEL


@needs_extension
@pytest.mark.filterwarnings("ignore::RuntimeWarning")
@pytest.mark.parametrize(
    "frames_, bins, smooth",
    [(1, 1, False), (5, 2, False), (1, 3, True), (7, 4, True), (101, 513, True), (64, 65, False)],
)
@pytest.mark.parametrize("kind", [k for k in SPECTRUM_KINDS if k != "real_bins"])
def test_compiled_gain_matches_numpy_bytes(
    kind: str, frames_: int, bins: int, smooth: bool
) -> None:
    with np.errstate(all="ignore"):
        noise = np.maximum(_powers(kind, frames_, bins, 1), 1e-12)
        inst, res = _powers(kind, frames_, bins, 2), _powers(kind, frames_, bins, 3)
        out = np.empty_like(res)
        _EXTENSION.gain_recursion(noise, inst, res, 0.86, 0.2, smooth, _WEIGHTS, out)
        want = spectral._gain_recursion_numpy(noise, inst, res, 0.86, 0.2, smooth, _WEIGHTS)

    _assert_same(kind, out, want)


@needs_extension
def test_the_gain_kernel_is_in_use() -> None:
    assert spectral._gain_recursion is not spectral._gain_recursion_numpy


@needs_extension
@needs_unfused_sums
def test_the_wiener_kernel_is_in_use() -> None:
    assert spectral._normal_equations is not spectral._normal_equations_numpy


def _spectral_tracks() -> dict[str, np.ndarray]:
    rng = np.random.default_rng(6)
    voices = [rng.standard_normal(48000) * 0.1 for _ in range(2)]
    voices[0][24000:] = 0.0
    voices[1][:24000] = 0.0
    return {
        name: (voices[i] + 0.2 * voices[1 - i]).astype(np.float32)
        for i, name in enumerate(("a", "b"))
    }


@needs_extension
def test_compiled_kernels_leave_a_spectral_pass_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tracks = _spectral_tracks()
    calls: list[str] = []
    for name in ("normal_equations", "gain_recursion"):
        real = getattr(_EXTENSION, name)

        def counting(*args, name=name, real=real) -> None:
            calls.append(name)
            real(*args)

        monkeypatch.setattr(_EXTENSION, name, counting)

    compiled = spectral.apply_spectral_debleed(tracks, 48000)
    assert "gain_recursion" in calls
    assert ("normal_equations" in calls) == _numpy_sums_are_unfused()
    monkeypatch.setattr(spectral, "_normal_equations", spectral._normal_equations_numpy)
    monkeypatch.setattr(spectral, "_gain_recursion", spectral._gain_recursion_numpy)
    plain = spectral.apply_spectral_debleed(tracks, 48000)

    for name in tracks:
        assert compiled.tracks[name].tobytes() == plain.tracks[name].tobytes()
    assert compiled.pair_reports == plain.pair_reports


@needs_extension
@pytest.mark.parametrize("output", ["band_out", "cov", "rhs", "rhs_on_cov", "gain_out"])
def test_extension_refuses_an_output_that_overlaps(output: str) -> None:
    rows = np.zeros((9, 24))
    wiener = _wiener_args()
    gain = _gain_args()
    if output == "band_out":
        call = lambda: _EXTENSION.band_corr(rows, rows.copy(), 5, rows.reshape(-1)[-5:])  # noqa: E731
    elif output == "gain_out":
        gain["out"] = gain["res"]
        call = lambda: _EXTENSION.gain_recursion(*gain.values())  # noqa: E731
    else:
        if output == "cov":
            wiener["cov"] = wiener["x"].reshape(-1)[-12:].reshape(3, 2, 2)
        elif output == "rhs":
            wiener["rhs"] = wiener["y"].reshape(-1)[:6].reshape(3, 2)
        else:
            wiener["rhs"] = wiener["cov"].reshape(-1)[-6:].reshape(3, 2)
        call = lambda: _EXTENSION.normal_equations(*wiener.values())  # noqa: E731

    with pytest.raises(ValueError, match="overlaps"):
        call()


@needs_extension
def test_extension_takes_outputs_that_only_touch() -> None:
    shared = np.zeros(18, complex)
    args = _wiener_args() | {"cov": shared[:12].reshape(3, 2, 2), "rhs": shared[12:].reshape(3, 2)}

    _EXTENSION.normal_equations(*args.values())


@pytest.mark.parametrize("msvc", [True, False])
def test_the_kernels_are_compiled_without_fast_math(msvc: bool) -> None:
    args = _hatch_build()._compile_args(msvc)

    if msvc:
        assert args == ["/O2", "/fp:precise"]
    else:
        assert {"-fno-fast-math", "-fno-finite-math-only", "-fsigned-zeros"} <= set(args)
        assert args.index("-ffp-contract=off") > args.index("-fno-fast-math")


def _read_only(a: np.ndarray) -> np.ndarray:
    a.flags.writeable = False
    return a


def _unaligned(a: np.ndarray) -> np.ndarray:
    buffer = np.zeros(a.nbytes + 1, dtype=np.uint8)
    moved = buffer[1:].view(a.dtype).reshape(a.shape)
    moved[...] = a
    return moved


def _wiener_args() -> dict[str, np.ndarray]:
    return {
        "x": np.zeros((5, 3, 2), complex),
        "y": np.zeros((5, 3), complex),
        "cov": np.zeros((3, 2, 2), complex),
        "rhs": np.zeros((3, 2), complex),
    }


@needs_extension
@pytest.mark.parametrize(
    "name, bad",
    [
        ("x", np.zeros((5, 3, 2))),
        ("x", np.zeros((5, 6), complex)),
        ("x", np.zeros((5, 3, 2), complex, order="F")),
        ("y", np.zeros((4, 3), complex)),
        ("y", np.zeros((5, 4), complex)),
        ("y", _unaligned(np.zeros((5, 3), complex))),
        ("cov", np.zeros((2, 2, 2), complex)),
        ("cov", np.zeros((3, 2, 3), complex)),
        ("cov", _read_only(np.zeros((3, 2, 2), complex))),
        ("rhs", np.zeros((3, 3), complex)),
        ("rhs", np.zeros((3, 2), np.complex64)),
    ],
)
def test_wiener_kernel_refuses_bad_arrays(name: str, bad: np.ndarray) -> None:
    args = _wiener_args() | {name: bad}
    with pytest.raises((ValueError, BufferError)):
        _EXTENSION.normal_equations(*args.values())


def _gain_args() -> dict:
    return {
        "noise": np.ones((5, 4)),
        "inst": np.zeros((5, 4)),
        "res": np.zeros((5, 4)),
        "alpha": 0.86,
        "min_gain": 0.2,
        "smooth": True,
        "weights": np.array([0.2, 0.6, 0.2]),
        "out": np.zeros((5, 4)),
    }


@needs_extension
@pytest.mark.parametrize(
    "changes",
    [
        {"noise": np.ones((5, 4), np.float32)},
        {"inst": np.zeros((4, 4))},
        {"res": np.zeros((5, 5))},
        {"res": np.zeros(20)},
        {"weights": np.zeros(2)},
        {"out": np.zeros((5, 3))},
        {"out": np.zeros((5, 4), order="F")},
        {"out": _read_only(np.zeros((5, 4)))},
        {name: np.ones((0, 4)) for name in ("noise", "inst", "res", "out")},
        {name: np.ones((5, 2)) for name in ("noise", "inst", "res", "out")},
    ],
)
def test_gain_kernel_refuses_bad_arrays(changes: dict) -> None:
    args = _gain_args() | changes
    with pytest.raises((ValueError, BufferError)):
        _EXTENSION.gain_recursion(*args.values())


def _exact_sums(x, y, cov, rhs) -> None:
    cov[...], rhs[...] = spectral._normal_equations_numpy(x, y)


def _exact_gain(noise, inst, res, alpha, min_gain, smooth, weights, out) -> None:
    out[...] = spectral._gain_recursion_numpy(noise, inst, res, alpha, min_gain, smooth, weights)


def test_matching_spectral_kernels_are_used_for_the_arrays_they_take() -> None:
    calls: list[str] = []

    def sums(*args) -> None:
        calls.append("sums")
        _exact_sums(*args)

    def gain(*args) -> None:
        calls.append("gain")
        _exact_gain(*args)

    fake = cast(ModuleType, SimpleNamespace(normal_equations=sums, gain_recursion=gain))
    reference_sums, reference_gain = (
        spectral._normal_equations_numpy,
        spectral._gain_recursion_numpy,
    )
    normal = debleed_kernels.select_normal_equations(reference_sums, fake)
    gains = debleed_kernels.select_gain_recursion(reference_gain, fake)
    assert normal is not reference_sums and gains is not reference_gain
    x = _spec("random", 9, 6, 1).reshape(9, 3, 2)
    y = _spec("random", 9, 3, 2)

    for a, b in (
        (x.astype(np.complex64), y),
        (x, y.astype(np.complex64)),
        (np.asfortranarray(x), y),
        (x, _unaligned(y)),
    ):
        calls.clear()
        for mine, theirs in zip(normal(a, b), reference_sums(a, b), strict=True):
            assert mine.tobytes() == theirs.tobytes()
        assert calls == []
    calls.clear()
    assert normal(x, y)[0].tobytes() == reference_sums(x, y)[0].tobytes()
    assert calls == ["sums"]

    planes = [_powers("random", 6, 4, seed) + 1.0 for seed in (1, 2, 3)]
    for noise, inst, res, smooth in (
        (planes[0].astype(np.float32), planes[1], planes[2], True),
        (np.asfortranarray(planes[0]), planes[1], planes[2], True),
        (*(p[:, :2].copy() for p in planes), False),
    ):
        calls.clear()
        args = (noise, inst, res, 0.86, 0.2, smooth, _WEIGHTS)
        assert gains(*args).tobytes() == reference_gain(*args).tobytes()
        assert calls == ([] if smooth else ["gain"])
    for weights in (
        _WEIGHTS.astype(np.float32),
        np.repeat(_WEIGHTS, 2)[::2],
        _unaligned(_WEIGHTS),
    ):
        calls.clear()
        args = (*planes, 0.86, 0.2, True, weights)
        assert gains(*args).tobytes() == reference_gain(*args).tobytes()
        assert calls == []
    calls.clear()
    args = (*planes, 0.86, 0.2, True, _WEIGHTS)
    assert gains(*args).tobytes() == reference_gain(*args).tobytes()
    assert calls == ["gain"]


@needs_extension
def test_compiled_wiener_sums_round_every_product_on_every_platform() -> None:
    for x, y in debleed_kernels._probe_spectra():
        with np.errstate(all="ignore"):
            conj = np.conj(x)
            want = (
                _in_order_sum(conj[..., :, None], x[..., None, :]),
                _in_order_sum(conj, y[..., None]),
            )

        for mine, theirs in zip(_sums(x, y), want, strict=True):
            assert mine.tobytes() == theirs.tobytes()


def _plain_wiener_sums(x, y, cov, rhs) -> None:
    conj = np.conj(x)
    cov[...] = _in_order_sum(conj[..., :, None], x[..., None, :])
    rhs[...] = _in_order_sum(conj, y[..., None])


def _numpy_that_rounds_otherwise(x, y) -> tuple[np.ndarray, np.ndarray]:
    cov = np.empty((x.shape[1], x.shape[2], x.shape[2]), dtype=np.complex128)
    rhs = np.empty((x.shape[1], x.shape[2]), dtype=np.complex128)
    _plain_wiener_sums(x, y, cov, rhs)
    rhs.real[-1, 0] = np.nextafter(rhs.real[-1, 0], np.inf)
    return cov, rhs


def _plain_sums_one_ulp_off(x, y, cov, rhs) -> None:
    _plain_wiener_sums(x, y, cov, rhs)
    rhs.real[0, 0] = np.nextafter(rhs.real[0, 0], np.inf)


@pytest.mark.parametrize(
    "kernel, level",
    [(_plain_wiener_sums, logging.INFO), (_plain_sums_one_ulp_off, logging.WARNING)],
    ids=["only numpy differs", "wrong kernel where numpy differs too"],
)
def test_only_a_wrong_kernel_is_warned_about_where_numpy_rounds_otherwise(
    kernel, level: int, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger=debleed_kernels.__name__)
    fake = cast(ModuleType, SimpleNamespace(normal_equations=kernel))

    chosen = debleed_kernels.select_normal_equations(_numpy_that_rounds_otherwise, fake)

    assert chosen is _numpy_that_rounds_otherwise
    assert [r.levelno for r in caplog.records] == [level]


def test_a_lone_bin_of_wiener_sums_stays_with_numpy() -> None:
    fake = cast(ModuleType, SimpleNamespace(normal_equations=_exact_sums))
    reference = spectral._normal_equations_numpy
    chosen = debleed_kernels.select_normal_equations(reference, fake)
    assert chosen is not reference
    fake.normal_equations = _raising
    x = _spec("random", 9, 2, 1).reshape(9, 1, 2)
    y = _spec("random", 9, 1, 2)

    for mine, theirs in zip(chosen(x, y), reference(x, y), strict=True):
        assert mine.tobytes() == theirs.tobytes()


@pytest.mark.parametrize("select", ["band_correlation", "normal_equations", "gain_recursion"])
def test_a_host_that_raises_on_float_errors_still_gets_the_kernel(select: str) -> None:
    reference, fake = {
        "band_correlation": (numpy_body, _fake(_exact)),
        "normal_equations": (
            spectral._normal_equations_numpy,
            SimpleNamespace(normal_equations=_exact_sums),
        ),
        "gain_recursion": (
            spectral._gain_recursion_numpy,
            SimpleNamespace(gain_recursion=_exact_gain),
        ),
    }[select]

    with np.errstate(all="raise"):
        chosen = getattr(debleed_kernels, f"select_{select}")(reference, fake)

    assert chosen is not reference


def _sums_one_ulp_off(x, y, cov, rhs) -> None:
    _exact_sums(x, y, cov, rhs)
    rhs.real[0, 0] = np.nextafter(rhs.real[0, 0], np.inf)


def _sums_backwards(x, y, cov, rhs) -> None:
    _exact_sums(x[::-1].copy(), y[::-1].copy(), cov, rhs)


def _sums_bare_conjugate_mirror(x, y, cov, rhs) -> None:
    _exact_sums(x, y, cov, rhs)
    low = np.tril_indices(cov.shape[1], -1)
    cov[:, low[0], low[1]] = np.conj(cov[:, low[1], low[0]])


def _gain_one_ulp_off(*args) -> None:
    _exact_gain(*args)
    args[-1][-1, -1] = np.nextafter(args[-1][-1, -1], 2.0)


def _gain_smoothed_from_the_right(noise, inst, res, alpha, min_gain, smooth, weights, out) -> None:
    _exact_gain(noise, inst, res, alpha, min_gain, smooth, weights[::-1] * (1 + 2**-52), out)


def _gain_forgetting_the_last_frame(*args) -> None:
    _exact_gain(*args)
    args[-1][-1] = 1.0


def _gain_clamping_nan(noise, inst, res, alpha, min_gain, smooth, weights, out) -> None:
    """As a finite-math build: a NaN ratio takes the minimum gain."""
    _exact_gain(noise, inst, res, alpha, min_gain, smooth, weights, out)
    out[np.isnan(out)] = min_gain


def _gain_off_in_a_vector_tail(remainder: int):
    def wrong(*args) -> None:
        _exact_gain(*args)
        if args[-1].shape[1] % 4 == remainder:
            args[-1][-1, -1] = np.nextafter(args[-1][-1, -1], 2.0)

    return wrong


@pytest.mark.parametrize(
    "wrong", [_sums_one_ulp_off, _sums_backwards, _sums_bare_conjugate_mirror, _raising]
)
def test_the_probe_rejects_wrong_wiener_sums(wrong, caplog: pytest.LogCaptureFixture) -> None:
    fake = cast(ModuleType, SimpleNamespace(normal_equations=wrong))
    reference = spectral._normal_equations_numpy

    assert debleed_kernels.select_normal_equations(reference, fake) is reference
    assert "using numpy" in caplog.text


@pytest.mark.parametrize(
    "wrong",
    [
        _gain_one_ulp_off,
        _gain_smoothed_from_the_right,
        _gain_forgetting_the_last_frame,
        _gain_clamping_nan,
        *(_gain_off_in_a_vector_tail(r) for r in range(4)),
        _raising,
    ],
)
def test_the_probe_rejects_a_wrong_gain(wrong, caplog: pytest.LogCaptureFixture) -> None:
    fake = cast(ModuleType, SimpleNamespace(gain_recursion=wrong))
    reference = spectral._gain_recursion_numpy

    assert debleed_kernels.select_gain_recursion(reference, fake) is reference
    assert "using numpy" in caplog.text


def test_a_binary_from_before_these_kernels_means_numpy_for_them() -> None:
    old = _fake(_exact)

    assert (
        debleed_kernels.select_normal_equations(spectral._normal_equations_numpy, old)
        is spectral._normal_equations_numpy
    )
    assert (
        debleed_kernels.select_gain_recursion(spectral._gain_recursion_numpy, old)
        is spectral._gain_recursion_numpy
    )
    assert (
        debleed_kernels.select_normal_equations(spectral._normal_equations_numpy, None)
        is spectral._normal_equations_numpy
    )
    assert (
        debleed_kernels.select_gain_recursion(spectral._gain_recursion_numpy, None)
        is spectral._gain_recursion_numpy
    )
