"""Ordinary BT.709 colors from every camera file (#6034).

An iPhone records HLG with a Dolby Vision layer unless it is told not to, and other cameras
record HDR10. A preview, a still and an export are ordinary BT.709 pictures, so without this
their colors come out pale. FFmpeg's ``lut3d`` filter does the conversion: every build has it,
where ``zscale`` needs a library that ShareCut's build doesn't have. The table comes from here.

The math is BT.2100's for HLG and PQ on a 1000 nit display. BT.2390's curve then brings the
highlights under the 203 nits that BT.2408 gives white, by the brightest channel, so a hue
stays what it was. Everything up to a face in good light keeps its brightness.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np

from podcast_mcp.config.defaults import cache_dir
from podcast_mcp.models.video import VideoStreamInfo
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError

HdrCurve = Literal["hlg", "pq"]

#: Part of the file name. Raise it when the table changes, so that no old one is used.
_REV = 1

#: The curve by the name that ffprobe gives it.
_CURVES: dict[str, HdrCurve] = {"arib-std-b67": "hlg", "smpte2084": "pq"}
_GRID = 33
_PEAK_NITS = 1000.0
_WHITE_NITS = 203.0
_BT2020_LUMA = np.array([0.2627, 0.6780, 0.0593])
_BT2020_TO_709 = np.array(
    [[1.6605, -0.5876, -0.0728], [-0.1246, 1.1329, -0.0083], [-0.0182, -0.1006, 1.1187]]
)
_M1, _M2 = 2610 / 16384, 2523 / 32
_C1, _C2, _C3 = 3424 / 4096, 2413 / 128, 2392 / 128


@dataclass(frozen=True, slots=True)
class SourceColors:
    """How to read the colors of a video file."""

    #: The ``lut3d`` table that makes an HDR picture BT.709.
    table: Path | None = None
    #: Whether the file says which colors it has. One that doesn't is taken for BT.709.
    named: bool = True


def source_colors(video: VideoStreamInfo | None) -> SourceColors:
    space = (video.color or {}).get("space") if video is not None else None
    return SourceColors(_sdr_table(video), space not in (None, "unknown", "reserved"))


def hdr_curve(video: VideoStreamInfo | None) -> HdrCurve | None:
    """Which HDR curve the file's picture is coded with, or ``None`` for an ordinary one.

    Dolby Vision is a layer on top of a picture that most players show without it, and the
    file says which curve that one has. An iPhone's is HLG.
    """
    if video is None or video.hdr is None:
        return None
    if video.hdr != "dv":
        return video.hdr
    transfer = (video.color or {}).get("transfer")
    return _CURVES.get(transfer or "")


def _sdr_table(video: VideoStreamInfo | None) -> Path | None:
    curve = hdr_curve(video)
    if curve is None:
        return None
    path = cache_dir() / "video-colors" / f"{curve}-to-bt709-{_REV}.cube"
    if not path.is_file():
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_text_atomic(path, _table_text(curve))
        except OSError as exc:
            raise CodedValueError(
                "ShareCut can't write to its cache folder, which an HDR camera file needs.",
                code="cache_not_writable",
            ) from exc
    return path


def _table_text(curve: HdrCurve) -> str:
    steps = np.linspace(0.0, 1.0, _GRID)
    blue, green, red = np.meshgrid(steps, steps, steps, indexing="ij")
    rows = to_bt709(np.stack([red, green, blue], axis=-1), curve).reshape(-1, 3)
    lines = "\n".join(f"{r:.5f} {g:.5f} {b:.5f}" for r, g, b in rows)
    return f"LUT_3D_SIZE {_GRID}\n{lines}\n"


def to_bt709(rgb: np.ndarray, curve: HdrCurve) -> np.ndarray:
    """Coded BT.2020 RGB, 0 to 1 in the last axis, as coded BT.709 RGB."""
    nits = _hlg_nits(rgb) if curve == "hlg" else _pq_nits(rgb)
    brightest = nits.max(axis=-1, keepdims=True)
    held = nits * (_held_nits(brightest) / np.maximum(brightest, 1e-6)) / _WHITE_NITS
    return np.power(np.clip(held @ _BT2020_TO_709.T, 0.0, 1.0), 1 / 2.2)


def _hlg_nits(coded: np.ndarray) -> np.ndarray:
    a, b, c = 0.17883277, 0.28466892, 0.55991073
    scene = np.where(coded <= 0.5, coded**2 / 3, (np.exp((coded - c) / a) + b) / 12)
    luma = np.maximum((scene @ _BT2020_LUMA)[..., None], 1e-9)
    return _PEAK_NITS * luma**0.2 * scene


def _pq_nits(coded: np.ndarray) -> np.ndarray:
    root = np.power(np.clip(coded, 0.0, 1.0), 1 / _M2)
    return 10000 * np.power(np.maximum(root - _C1, 0.0) / (_C2 - _C3 * root), 1 / _M1)


def _pq_coded(nits: np.ndarray | float) -> np.ndarray:
    root = np.power(np.clip(np.asarray(nits) / 10000, 0.0, 1.0), _M1)
    return np.power((_C1 + _C2 * root) / (1 + _C3 * root), _M2)


def _held_nits(nits: np.ndarray) -> np.ndarray:
    """BT.2390's curve from the display's peak to white: straight up to a knee, then easing."""
    peak = _pq_coded(_PEAK_NITS)
    coded = _pq_coded(np.minimum(nits, _PEAK_NITS)) / peak
    white = _pq_coded(_WHITE_NITS) / peak
    knee = 1.5 * white - 0.5
    t = np.maximum(coded - knee, 0.0) / (1 - knee)
    eased = (
        (2 * t**3 - 3 * t**2 + 1) * knee
        + (t**3 - 2 * t**2 + t) * (1 - knee)
        + (3 * t**2 - 2 * t**3) * white
    )
    return _pq_nits(np.where(coded < knee, coded, eased) * peak)
