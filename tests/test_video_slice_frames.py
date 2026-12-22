"""Every rendered slice has the frames it was planned with, so many cuts never add up (#6038)."""

from __future__ import annotations

import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

from podcast_mcp.engines.ffmpeg.video_args import ChunkRenderOptions, build_chunk_render_args
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.engines.video_export_presets import (
    VIDEO_EXPORT_PRESETS,
    ExportChunk,
    FrameRate,
    resolve_preset_availability,
)
from podcast_mcp.util.binaries import resolve_ffmpeg

_PROBE = VideoEncoderProbe("hw", "h264_videotoolbox", "ok", ("h264_videotoolbox",), (), "a" * 64)
_SIDE = 16
_BLACK = 16
_STEP = 3


def _camera(path: Path, rate: str, frames: int) -> Path:
    """An uncompressed video whose frame *n* is a flat grey, each a step brighter than the last."""
    head = f"YUV4MPEG2 W{_SIDE} H{_SIDE} F{rate.replace('/', ':')} Ip A1:1 C420mpeg2\n".encode()
    chroma = bytes([128]) * (_SIDE * _SIDE // 2)
    body = b"".join(
        b"FRAME\n" + bytes([_BLACK + _STEP * n]) * (_SIDE * _SIDE) + chroma for n in range(frames)
    )
    path.write_bytes(head + body)
    return path


def _rendered(camera: Path, start: float, frames: int, fps: FrameRate) -> list[int]:
    """Which camera frame each output frame of a slice shows."""
    duration = float(Fraction(frames) / fps.fraction)
    preset = VIDEO_EXPORT_PRESETS["youtube_1080p"]
    argv = build_chunk_render_args(
        str(camera),
        "slice.mp4",
        preset=preset,
        availability=resolve_preset_availability(preset, _PROBE),
        chunk=ExportChunk(0, 0, frames, frames, 0.0, duration, duration, "a" * 64),
        probe=_PROBE,
        options=ChunkRenderOptions(fps=fps, source_start_sec=start, ffmpeg_bin=resolve_ffmpeg()),
    )
    raw = ("-s", f"{_SIDE}x{_SIDE}", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-")
    out = subprocess.run(
        [*argv[: argv.index("-c:v")], *raw], capture_output=True, check=True, timeout=60
    ).stdout
    size = _SIDE * _SIDE * 3 // 2
    return [round((out[at] - _BLACK) / _STEP) for at in range(0, len(out), size)]


@pytest.mark.parametrize("rate", ["30/1", "25/1", "30000/1001", "60/1"])
@pytest.mark.parametrize("start", [0.0, 0.5, 0.7345])
def test_a_slice_shows_the_camera_frame_on_screen_at_each_moment(
    tmp_path: Path, rate: str, start: float
) -> None:
    camera = _camera(tmp_path / "cam.y4m", rate, 70)
    fps = FrameRate(30, 1)

    shown = _rendered(camera, start, 12, fps)

    due = [
        int((Fraction(str(start)) + n / fps.fraction + Fraction(2, 1000)) * Fraction(rate))
        for n in range(12)
    ]
    assert shown == due


@pytest.mark.parametrize("frames", [1, 2, 7])
def test_a_slice_between_camera_frames_is_not_short(tmp_path: Path, frames: int) -> None:
    camera = _camera(tmp_path / "cam.y4m", "24/1", 40)
    for start in (0.51, 0.52, 0.53, 0.54):
        assert len(_rendered(camera, start, frames, FrameRate(30, 1))) == frames


def test_a_camera_that_ends_early_holds_its_last_frame(tmp_path: Path) -> None:
    camera = _camera(tmp_path / "cam.y4m", "30/1", 40)
    assert _rendered(camera, 1.2, 12, FrameRate(30, 1)) == [36, 37, 38, *[39] * 9]


def test_a_slice_just_past_the_end_of_the_camera_holds_its_last_frame(tmp_path: Path) -> None:
    camera = _camera(tmp_path / "cam.y4m", "30/1", 40)
    assert _rendered(camera, 1.4, 6, FrameRate(30, 1)) == [39] * 6
