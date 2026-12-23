"""Marks tests that let FFmpeg write text, which needs a build with libass."""

from __future__ import annotations

import shutil

import pytest

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.util.binaries import FFmpegPairResolutionError


def _draws_text() -> bool:
    if shutil.which("ffmpeg") is None:
        return False
    try:
        return FFmpegEngine().draws_text()
    except FFmpegPairResolutionError:
        return False


needs_text_ffmpeg = pytest.mark.skipif(not _draws_text(), reason="needs an FFmpeg with libass")
