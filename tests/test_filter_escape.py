"""Paths and words of any kind inside an FFmpeg filter."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from ffmpeg_in_process_support import desktop_ffmpeg
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.diagnostics import _annotate_vf, _drawtext_font
from podcast_mcp.engines.filter_escape import escape_ffmpeg_filter_text


@desktop_ffmpeg("opens a file from a filter")
@pytest.mark.parametrize("folder", ["plain", "my models", "o'b", "c:d", "a\\b", "x,y;[1]"])
def test_a_filter_finds_a_file_in_any_folder(tmp_path: Path, folder: str) -> None:
    if os.name == "nt" and set(folder) & set(":\\"):
        pytest.skip("no such folder on Windows")
    lut = tmp_path / folder / "m.cube"
    lut.parent.mkdir()
    lut.write_text("LUT_3D_SIZE 2\n" + "0 0 0\n" * 8)
    graph = f"lut3d=file={escape_ffmpeg_filter_text(str(lut))}"
    source = ["-f", "lavfi", "-i", "color=s=16x16:d=0.04", "-vf", graph, "-f", "null", "-"]
    done = subprocess.run(["ffmpeg", "-v", "error", *source], capture_output=True, text=True)
    assert (done.returncode, done.stderr) == (0, "")


@desktop_ffmpeg("draws text onto a picture")
def test_any_word_can_stand_on_a_picture(tmp_path: Path) -> None:
    font = _drawtext_font()
    if font is None or not FFmpegEngine()._has_filter("drawtext"):
        pytest.skip("this FFmpeg draws no text")
    empty = tmp_path / "empty.png"
    black = ["-f", "lavfi", "-i", "color=s=200x60:d=0.04", "-frames:v", "1", str(empty)]
    subprocess.run(["ffmpeg", "-v", "error", *black], check=True)

    def drawn(label: str) -> bytes:
        out = tmp_path / "out.png"
        marks = [{"x": 0.0, "label": label}]
        given = {"window_start": None, "window_end": None, "font": font, "use_drawtext": True}
        assert FFmpegEngine()._overlay_png(
            empty, out, _annotate_vf(marks, plot_width=200, **given)
        ), label
        return out.read_bytes()

    words = ["don't", "it's 5:30", "50%", "%{pts}", "a\\b", "x,y;[1]", "hi\nthere\x01x"]
    assert len({drawn(word) for word in words}) == len(words)
