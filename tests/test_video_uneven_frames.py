"""Previews and exports of a file with uneven frame times show the frame on screen (#6035)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pytest
from tests.test_video_export_service import HW_PROBE

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.video_args import (
    ChunkRenderOptions,
    ChunkSourceMode,
    build_chunk_render_args,
    build_proxy_transcode_args,
)
from podcast_mcp.engines.video_export_presets import (
    VIDEO_EXPORT_PRESETS,
    ExportChunk,
    resolve_preset_availability,
)
from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError

RATE = 10
# A phone that drops frames, then a screen where nothing moves for six seconds.
KEPT = [*range(8), 9, 12, 13, 17, 18, *range(20, 25), *range(85, 120)]


@pytest.fixture(scope="module")
def ffmpeg() -> str:
    try:
        return FFmpegEngine().ffmpeg
    except FFmpegPairResolutionError as exc:
        pytest.skip(f"no ffmpeg binary resolvable on this host: {exc}")


@pytest.fixture(scope="module")
def clip(ffmpeg: str, tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Frame N is a flat gray of level N + 20, on screen from N / 10 s. One keyframe at the start."""
    out = tmp_path_factory.mktemp("uneven") / "screen.mov"
    kept = "+".join(f"eq(n,{n})" for n in KEPT)
    graph = f"color=black:size=64x64:rate={RATE}:duration=12,geq=lum='N+20':cb=128:cr=128"
    argv = [ffmpeg, "-v", "error", "-f", "lavfi", "-i", f"{graph},select='{kept}'"]
    argv += ["-fps_mode", "vfr", "-g", "300", "-c:v", "mpeg4", "-q:v", "1", str(out)]
    process.run(argv, check=True, capture_output=True)
    return out


def _frames(argv: Sequence[str], tmp_path: Path, count: int) -> list[int]:
    """The clip's frame that each frame of the output shows, without the real encoder."""
    raw = tmp_path / "out.raw"
    video = [*argv[: argv.index("-c:v")], "-pix_fmt", "gray", "-f", "rawvideo", str(raw)]
    process.run(video, check=True, capture_output=True)
    data = raw.read_bytes()
    size, rest = divmod(len(data), count)
    assert not rest, "not the number of frames that was asked for"
    # Gray counts its levels over the full range, the clip from 16 to 235.
    return [round(data[at + size // 2] * 219 / 255 + 16) - 20 for at in range(0, len(data), size)]


def _on_screen(at_sec: float) -> int:
    return max(n for n in KEPT if n / RATE <= at_sec + 1e-6)


def _near(shown: list[int], wanted: list[int]) -> bool:
    return all(abs(a - b) <= 1 for a, b in zip(shown, wanted, strict=True))


@pytest.mark.parametrize("start_sec", [0.0, 4.0, 8.0])
def test_a_preview_shows_the_frame_on_screen(
    ffmpeg: str, clip: Path, tmp_path: Path, start_sec: float
) -> None:
    argv = build_proxy_transcode_args(
        clip,
        tmp_path / "seg.mp4",
        tier="proxy_540p",
        source_width=64,
        source_height=64,
        probe=HW_PROBE,
        fps=20,
        start_sec=start_sec,
        duration_sec=4.0,
        ffmpeg_bin=ffmpeg,
    )
    assert _near(_frames(argv, tmp_path, 80), [_on_screen(start_sec + n / 20) for n in range(80)])


def _slice(
    ffmpeg: str, clip: Path, tmp_path: Path, start_sec: float, mode: ChunkSourceMode
) -> tuple[str, ...]:
    """Two seconds of an export at 20 frames per second."""
    preset = VIDEO_EXPORT_PRESETS["youtube_1080p"]
    return build_chunk_render_args(
        clip,
        tmp_path / "chunk.mp4",
        preset=preset,
        availability=resolve_preset_availability(preset, HW_PROBE, fps=20),
        chunk=ExportChunk(0, 0, 40, 40, 0.0, 2.0, 2.0, "h"),
        probe=HW_PROBE,
        options=ChunkRenderOptions(
            fps=20, source_start_sec=start_sec, source_mode=mode, ffmpeg_bin=ffmpeg
        ),
    )


@pytest.mark.parametrize("start_sec", [0.0, 1.55, 5.0, 8.45, 11.0])
@pytest.mark.parametrize("mode", ["play", "hold"])
def test_an_export_shows_the_frame_on_screen(
    ffmpeg: str, clip: Path, tmp_path: Path, start_sec: float, mode: ChunkSourceMode
) -> None:
    held = 0 if mode == "hold" else 1
    wanted = [_on_screen(start_sec + held * n / 20) for n in range(40)]
    argv = _slice(ffmpeg, clip, tmp_path, start_sec, mode)
    assert _near(_frames(argv, tmp_path, 40), wanted)


def test_a_hold_before_a_cut_does_not_show_the_frame_after_it(
    ffmpeg: str, clip: Path, tmp_path: Path
) -> None:
    # The still stretch ends at 8.5 s, and the cut there took the rest away.
    argv = _slice(ffmpeg, clip, tmp_path, 8.5 - 1e-6, "hold")
    assert _near(_frames(argv, tmp_path, 40), [24] * 40)


@pytest.mark.parametrize("mode", ["play", "hold"])
def test_a_video_that_starts_after_its_sound_shows_its_first_frame_until_then(
    ffmpeg: str, clip: Path, tmp_path: Path, mode: ChunkSourceMode
) -> None:
    late = tmp_path / "late.mov"
    argv = [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "sine=duration=12"]
    argv += ["-itsoffset", "2.5", "-i", str(clip), "-map", "0", "-map", "1", "-c:v", "copy"]
    process.run([*argv, str(late)], check=True, capture_output=True)
    shown = _frames(_slice(ffmpeg, late, tmp_path, 0.2, mode), tmp_path, 40)
    assert _near(shown, [0] * 40)
