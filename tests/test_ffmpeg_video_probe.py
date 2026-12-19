"""Tests for ``FFmpegEngine.probe_video_json`` error paths and real FFprobe integration."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_probe_parser import parse_video_probe_payload
from podcast_mcp.util.binaries import FFmpegPair
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import CalledProcessError, Runner, TimeoutExpired, using_runner

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


def _engine(ffprobe: str = "/usr/bin/ffprobe") -> FFmpegEngine:
    return FFmpegEngine(
        _admitted_pair=FFmpegPair(
            ffmpeg="/usr/bin/ffmpeg", ffprobe=ffprobe, source="path", version=(7, 0, 0)
        )
    )


class _FakeChild:
    def __init__(
        self,
        cmd: list[str],
        *,
        stdout: Any = "",
        stderr: Any = "",
        returncode: int = 0,
        error: BaseException | None = None,
    ) -> None:
        self.args = cmd
        self.pid: int | None = None
        self.stdin: Any = None
        self.stdout: Any = None
        self.stderr: Any = None
        self._out = stdout
        self._err = stderr
        self.returncode: int | None = returncode
        self._error = error

    def __enter__(self) -> _FakeChild:
        return self

    def __exit__(self, *_exc: Any) -> None:
        return None

    def communicate(self, input: Any = None, timeout: float | None = None) -> tuple[Any, Any]:
        del input, timeout
        if self._error is not None:
            raise self._error
        return self._out, self._err

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        assert self.returncode is not None
        return self.returncode

    def poll(self) -> int:
        assert self.returncode is not None
        return self.returncode

    def kill(self) -> None:
        return None


def _make_runner(
    seen: list[list[str]] | None = None,
    *,
    stdout: Any = "",
    stderr: Any = "",
    returncode: int = 0,
    error: BaseException | None = None,
) -> Runner:
    def _runner(
        cmd: list[str],
        *,
        stdin: Any = None,
        stdout: Any = stdout,
        stderr: Any = stderr,
        text: bool | None = None,
        cwd: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        start_new_session: bool = False,
    ) -> _FakeChild:
        del stdin, stdout, stderr, text, cwd, env, start_new_session
        if seen is not None:
            seen.append(cmd)
        return _FakeChild(cmd, stdout=out_val, stderr=err_val, returncode=returncode, error=error)

    out_val, err_val = stdout, stderr
    return _runner


def test_probe_video_json_rejects_invalid_paths(tmp_path: Path) -> None:
    engine = _engine()
    bad_inputs: list[Any] = [
        123,
        "",
        "   ",
        "dir\nnewline.mp4",
        "dir\x00nul.mp4",
        Path("-flag.mp4"),
        Path("  -f"),
        tmp_path / "missing.mp4",
        tmp_path,
    ]
    for bad in bad_inputs:
        with pytest.raises(CodedValueError) as exc:
            engine.probe_video_json(bad)
        assert exc.value.code == "invalid_arguments"


def test_probe_video_json_handles_runner_failures_and_bad_json(tmp_path: Path) -> None:
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"00")
    engine = _engine()
    seen: list[list[str]] = []

    with using_runner(_make_runner(seen, stdout=json.dumps({"streams": [], "format": {}}))):
        payload = engine.probe_video_json(clip)
    assert payload == {"streams": [], "format": {}}
    assert seen[-1][-2:] == ["--", str(clip)]

    # Non-zero exit with stderr bytes and empty stderr
    with (
        using_runner(_make_runner(stderr=b"invalid data\n", returncode=1)),
        pytest.raises(CodedValueError) as exc,
    ):
        engine.probe_video_json(clip)
    assert exc.value.code == "probe_failed"

    with (
        using_runner(_make_runner(stderr="", returncode=2)),
        pytest.raises(CodedValueError) as exc,
    ):
        engine.probe_video_json(clip)
    assert exc.value.code == "probe_failed"

    # Exception paths: TimeoutExpired, CalledProcessError, OSError
    for error in (
        TimeoutExpired(["ffprobe"], 120.0),
        CalledProcessError(1, ["ffprobe"]),
        OSError("exec failed"),
    ):
        with using_runner(_make_runner(error=error)), pytest.raises(CodedValueError) as exc:
            engine.probe_video_json(clip)
        assert exc.value.code == "probe_failed"

    # Invalid JSON & non-object JSON
    for bad_out in ("not-json", b"[]", "null", "123"):
        with using_runner(_make_runner(stdout=bad_out)), pytest.raises(CodedValueError) as exc:
            engine.probe_video_json(clip)
        assert exc.value.code == "probe_failed"


def test_probe_video_json_real_ffmpeg_clip_parses_metadata(tmp_path: Path) -> None:
    if FFMPEG is None or FFPROBE is None:
        pytest.skip("ffmpeg and ffprobe are not installed")
    clip = tmp_path / "sample.mp4"
    done = subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=64x48:rate=25",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-t",
            "1",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            str(clip),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if done.returncode != 0:
        pytest.skip(f"mp4 encoder unavailable: {done.stderr[:120]}")

    payload = FFmpegEngine().probe_video_json(clip)
    meta = parse_video_probe_payload(payload)
    assert meta.codec_name == "mpeg4"
    assert (meta.coded_width, meta.coded_height) == (64, 48)
    assert meta.duration_sec is not None and meta.duration_sec > 0.5
