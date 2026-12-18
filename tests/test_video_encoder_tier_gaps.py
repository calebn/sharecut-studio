from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from podcast_mcp.engines import FFmpegEngine
from podcast_mcp.engines import video_encoder_tier as tier_mod
from podcast_mcp.engines.ffmpeg import runtime
from podcast_mcp.engines.video_encoder_tier import (
    VideoEncoderProbe,
    default_hw_candidates,
    probe_video_encoder_tier,
)
from podcast_mcp.util import host_platform, process
from podcast_mcp.util.binaries import FFmpegPair


def _make_engine(
    monkeypatch: pytest.MonkeyPatch, ffmpeg_path: Path, *, listed: set[str] | None
) -> FFmpegEngine:
    pair = FFmpegPair(
        ffmpeg=str(ffmpeg_path),
        ffprobe=str(ffmpeg_path.with_name("ffprobe")),
        version=(9, 0, 2),
        source="explicit",
    )
    engine = FFmpegEngine(_admitted_pair=pair)
    monkeypatch.setattr(engine, "_listed_names", lambda _flag: listed)
    return engine


def test_default_hw_candidates_follow_the_kernel_ladder() -> None:
    assert default_hw_candidates("darwin") == ("h264_videotoolbox",)
    assert default_hw_candidates("nt") == ("h264_mf", "h264_nvenc", "h264_qsv", "h264_amf")
    assert default_hw_candidates("posix") == (
        "h264_nvenc",
        "h264_qsv",
        "h264_amf",
        "h264_vaapi",
    )
    with host_platform.using(host_platform.MACOS):
        assert default_hw_candidates() == ("h264_videotoolbox",)


def test_hash_is_empty_for_in_process_tools_and_blank_commands() -> None:
    assert tier_mod._hash_ffmpeg_binary("") == ""
    assert tier_mod._hash_ffmpeg_binary(process.IN_PROCESS_FFMPEG) == ""


def test_hash_is_empty_when_the_binary_cannot_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "ffmpeg"
    binary.write_bytes(b"unreadable")

    def _deny(_path: Path) -> str:
        raise PermissionError("denied")

    monkeypatch.setattr(tier_mod, "sha256_file", _deny)

    assert tier_mod._hash_ffmpeg_binary(str(binary)) == ""


def test_unreadable_binary_probes_without_caching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "ffmpeg"
    binary.write_bytes(b"unhashable-ffmpeg")
    smoke_calls: list[str] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        smoke_calls.append(cmd[cmd.index("-c:v") + 1])
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    def _deny(_path: Path) -> str:
        raise OSError("denied")

    monkeypatch.setattr(runtime, "run", fake_run)
    monkeypatch.setattr(tier_mod, "sha256_file", _deny)
    engine = _make_engine(monkeypatch, binary, listed={"libopenh264"})

    with host_platform.using(host_platform.LINUX):
        first = probe_video_encoder_tier(engine)
        second = probe_video_encoder_tier(engine)

    assert first.tier == second.tier == "openh264"
    assert first.ffmpeg_sha256 == ""
    assert second.cached is False
    assert smoke_calls == ["libopenh264", "libopenh264"]


def test_in_process_ffmpeg_engine_degrades_to_none_without_probing() -> None:
    engine = SimpleNamespace(ffmpeg=process.IN_PROCESS_FFMPEG)

    probe = probe_video_encoder_tier(engine)  # type: ignore[arg-type]

    assert probe.tier == "none"
    assert probe.encoder is None
    assert probe.ffmpeg_sha256 == ""
    assert probe.summary() == "none (hw: none)"


def test_failure_reasons_cover_empty_stderr_and_spawn_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "ffmpeg"
    binary.write_bytes(b"silent-failures")

    def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        codec = cmd[cmd.index("-c:v") + 1]
        if codec == "h264_nvenc":
            return SimpleNamespace(returncode=3, stdout=b"", stderr=b"  \n\n")
        raise OSError("exec format error")

    monkeypatch.setattr(runtime, "run", fake_run)
    engine = _make_engine(monkeypatch, binary, listed={"h264_nvenc", "libopenh264"})

    with host_platform.using(host_platform.LINUX):
        probe = probe_video_encoder_tier(engine)

    assert probe.tier == "none"
    assert probe.failed_candidates == (
        ("h264_nvenc", "exit code 3"),
        ("libopenh264", "OSError: exec format error"),
    )


def test_sanitize_reason_defaults_when_nothing_is_reported() -> None:
    assert tier_mod._sanitize_reason("") == "smoke encode failed"
    assert tier_mod._sanitize_reason("\n  \n", returncode=7) == "exit code 7"


def test_summary_of_an_encoderless_hw_or_openh264_probe_falls_back_to_none() -> None:
    hw_without_encoder = VideoEncoderProbe("hw", None, "hw: none", (), (), "sha")
    openh264_without_encoder = VideoEncoderProbe("openh264", None, "hw: none", (), (), "sha")

    assert hw_without_encoder.summary() == "none (hw: none)"
    assert openh264_without_encoder.summary() == "none (hw: none)"
