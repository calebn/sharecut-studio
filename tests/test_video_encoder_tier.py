from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.setup_cmd import setup_app
from podcast_mcp.engines import FFmpegEngine
from podcast_mcp.engines import video_encoder_tier as tier_mod
from podcast_mcp.engines.ffmpeg import runtime
from podcast_mcp.engines.video_encoder_tier import (
    VideoEncoderProbe,
    degraded_none_probe,
    probe_video_encoder_tier,
)
from podcast_mcp.services.support import doctor as doctor_mod
from podcast_mcp.util import host_platform, process
from podcast_mcp.util.binaries import FFmpegPair, FFmpegPairResolutionError


def _make_engine(
    monkeypatch: pytest.MonkeyPatch,
    ffmpeg_path: Path,
    *,
    listed: set[str] | None,
    listed_calls: list[str] | None = None,
) -> FFmpegEngine:
    pair = FFmpegPair(
        ffmpeg=str(ffmpeg_path),
        ffprobe=str(ffmpeg_path.with_name("ffprobe")),
        version=(9, 0, 2),
        source="explicit",
    )
    engine = FFmpegEngine(_admitted_pair=pair)

    def _listed(flag: str) -> set[str] | None:
        if listed_calls is not None:
            listed_calls.append(flag)
        return listed

    monkeypatch.setattr(engine, "_listed_names", _listed)
    return engine


def _codec_from_cmd(cmd: list[str]) -> str:
    idx = cmd.index("-c:v")
    return cmd[idx + 1]


def test_cache_hit_by_ffmpeg_sha256_and_invalidation_on_binary_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "ffmpeg"
    binary.write_bytes(b"ffmpeg-v1")
    digest_v1 = hashlib.sha256(b"ffmpeg-v1").hexdigest()

    listed_calls: list[str] = []
    smoke_calls: list[str] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        smoke_calls.append(_codec_from_cmd(cmd))
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(runtime, "run", fake_run)
    engine = _make_engine(
        monkeypatch,
        binary,
        listed={"h264_videotoolbox", "libopenh264", "libx264"},
        listed_calls=listed_calls,
    )

    with host_platform.using(host_platform.MACOS):
        first = probe_video_encoder_tier(engine)
        second = probe_video_encoder_tier(engine)

        assert first.tier == "hw"
        assert first.encoder == "h264_videotoolbox"
        assert first.hw_status == "hw: h264_videotoolbox"
        assert first.ffmpeg_sha256 == digest_v1
        assert first.cached is False
        assert first.summary() == "hw: h264_videotoolbox"
        assert listed_calls == ["-encoders", "-filters"]
        assert smoke_calls == ["h264_videotoolbox"]

        assert second.cached is True
        assert second.tier == "hw"
        assert second.encoder == "h264_videotoolbox"
        assert second.ffmpeg_sha256 == digest_v1
        assert listed_calls == ["-encoders", "-filters"]
        assert smoke_calls == ["h264_videotoolbox"]

        binary.write_bytes(b"ffmpeg-v2")
        digest_v2 = hashlib.sha256(b"ffmpeg-v2").hexdigest()
        third = probe_video_encoder_tier(engine)
        assert third.cached is False
        assert third.ffmpeg_sha256 == digest_v2
        assert listed_calls == ["-encoders", "-filters"] * 2
        assert smoke_calls == ["h264_videotoolbox", "h264_videotoolbox"]


def test_nt_hw_ladder_fallback_from_mf_to_nvenc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "ffmpeg.exe"
    binary.write_bytes(b"win-ffmpeg")
    tried: list[str] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        codec = _codec_from_cmd(cmd)
        tried.append(codec)
        if codec == "h264_mf":
            return SimpleNamespace(
                returncode=1,
                stdout=b"",
                stderr=b"[h264_mf @ 0x1] C:\\Windows\\System32\\mfplat.dll: init failed\n",
            )
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(runtime, "run", fake_run)
    engine = _make_engine(
        monkeypatch,
        binary,
        listed={"h264_mf", "h264_nvenc", "h264_qsv", "libopenh264", "libx264"},
    )

    with host_platform.using(host_platform.WINDOWS):
        probe = probe_video_encoder_tier(engine)

    assert tried == ["h264_mf", "h264_nvenc"]
    assert probe.tier == "hw"
    assert probe.encoder == "h264_nvenc"
    assert probe.hw_status == "hw: h264_nvenc"
    assert probe.candidates_listed == ("h264_mf", "h264_nvenc", "h264_qsv", "libopenh264")
    assert "libx264" not in probe.candidates_listed
    assert len(probe.failed_candidates) == 1
    assert probe.failed_candidates[0][0] == "h264_mf"
    assert "C:\\Windows" not in probe.failed_candidates[0][1]
    assert "mfplat.dll" in probe.failed_candidates[0][1]


def test_linux_vaapi_failure_degrades_to_openh264(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "ffmpeg"
    binary.write_bytes(b"linux-ffmpeg")
    tried: list[str] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        codec = _codec_from_cmd(cmd)
        tried.append(codec)
        if codec == "h264_vaapi":
            return SimpleNamespace(
                returncode=1,
                stdout=b"",
                stderr=b"No VA display found for device /dev/dri/renderD128\n",
            )
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(runtime, "run", fake_run)
    engine = _make_engine(
        monkeypatch,
        binary,
        listed={"h264_vaapi", "libopenh264", "libx264", "libx265"},
    )

    with host_platform.using(host_platform.LINUX):
        probe = probe_video_encoder_tier(engine)

    assert tried == ["h264_vaapi", "libopenh264"]
    assert probe.tier == "openh264"
    assert probe.encoder == "libopenh264"
    assert probe.hw_status == "hw: none"
    assert probe.summary() == "openh264: libopenh264 (hw: none)"
    assert "libx264" not in probe.candidates_listed
    assert "libx265" not in probe.candidates_listed
    assert probe.failed_candidates == (("h264_vaapi", "No VA display found for device renderD128"),)


def test_missing_dynamic_libs_and_timeout_degrade_to_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "ffmpeg"
    binary.write_bytes(b"broken-libs")
    very_long = b"Cannot load /opt/vendor/nvidia/lib/nvcuda.so.1: " + b"x" * 300

    def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        codec = _codec_from_cmd(cmd)
        if codec == "h264_nvenc":
            return SimpleNamespace(returncode=1, stdout=b"", stderr=very_long)
        if codec == "h264_qsv":
            raise process.TimeoutExpired(cmd=cmd, timeout=10)
        if codec == "libopenh264":
            return SimpleNamespace(
                returncode=1,
                stdout=b"",
                stderr=b"libopenh264.so.8: cannot open shared object file\n",
            )
        raise OSError("exec failed")

    monkeypatch.setattr(runtime, "run", fake_run)
    engine = _make_engine(
        monkeypatch,
        binary,
        listed={"h264_nvenc", "h264_qsv", "libopenh264", "libx264", "ass"},
    )

    with host_platform.using(host_platform.GENERIC_POSIX):
        probe = probe_video_encoder_tier(engine)

    assert probe.tier == "none"
    assert probe.encoder is None
    assert probe.hw_status == "hw: none"
    assert probe.summary() == "none (hw: none)"
    assert "hw: none" in probe.summary()
    assert len(probe.failed_candidates) == 3
    assert probe.draws_text is True
    assert degraded_none_probe().to_dict()["draws_text"] is False
    for _enc, reason in probe.failed_candidates:
        assert len(reason) <= 160
    assert "/opt/vendor" not in probe.failed_candidates[0][1]
    assert "nvcuda.so.1" in probe.failed_candidates[0][1]
    assert "timed out" in probe.failed_candidates[1][1]
    assert "libopenh264.so.8" in probe.failed_candidates[2][1]

    as_dict = probe.to_dict()
    assert as_dict["tier"] == "none"
    assert as_dict["hw_status"] == "hw: none"
    assert as_dict["summary"] == "none (hw: none)"
    assert len(as_dict["failed_candidates"]) == 3


def test_unlisted_or_unavailable_encoders_return_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "ffmpeg"
    binary.write_bytes(b"minimal-ffmpeg")

    def fail_smoke(*_a: object, **_k: object) -> object:
        raise AssertionError("smoke encode should not run when no candidate is listed")

    monkeypatch.setattr(runtime, "run", fail_smoke)

    engine_only_gpl = _make_engine(monkeypatch, binary, listed={"libx264", "libx265", "aac"})
    with host_platform.using(host_platform.MACOS):
        probe_unlisted = probe_video_encoder_tier(engine_only_gpl)
    assert probe_unlisted.tier == "none"
    assert probe_unlisted.encoder is None
    assert probe_unlisted.hw_status == "hw: none"
    assert probe_unlisted.candidates_listed == ()
    assert probe_unlisted.summary() == "none (hw: none)"

    binary_none = tmp_path / "ffmpeg-none"
    binary_none.write_bytes(b"broken-ffmpeg")
    engine_none = _make_engine(monkeypatch, binary_none, listed=None)
    probe_null = probe_video_encoder_tier(engine_none)
    assert probe_null.tier == "none"
    assert probe_null.hw_status == "hw: none"
    assert probe_null.cached is False


def test_custom_overrides_skip_cache_and_missing_binary_is_uncached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = tmp_path / "ffmpeg"
    binary.write_bytes(b"custom-test")
    smoke_calls: list[str] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> SimpleNamespace:
        smoke_calls.append(_codec_from_cmd(cmd))
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(runtime, "run", fake_run)
    engine = _make_engine(
        monkeypatch,
        binary,
        listed={"h264_nvenc", "h264_videotoolbox", "libopenh264"},
    )

    custom_1 = probe_video_encoder_tier(
        engine, hw_candidates=("h264_nvenc",), sw_candidates=("libopenh264",)
    )
    custom_2 = probe_video_encoder_tier(
        engine, hw_candidates=("h264_nvenc",), sw_candidates=("libopenh264",)
    )
    assert custom_1.encoder == "h264_nvenc"
    assert custom_1.cached is False
    assert custom_2.cached is False
    assert smoke_calls == ["h264_nvenc", "h264_nvenc"]

    missing_engine = _make_engine(monkeypatch, tmp_path / "missing-ffmpeg", listed=None)
    missing_probe = probe_video_encoder_tier(missing_engine)
    assert missing_probe.tier == "none"
    assert missing_probe.ffmpeg_sha256 == ""
    assert missing_probe.cached is False

    def raise_pair_error() -> FFmpegEngine:
        raise FFmpegPairResolutionError("no ffmpeg")

    monkeypatch.setattr(tier_mod, "FFmpegEngine", raise_pair_error)
    assert probe_video_encoder_tier() == degraded_none_probe()


def test_doctor_reports_video_encoder_ok_even_when_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeEngine:
        ffmpeg = "ffmpeg"
        ffprobe = "ffprobe"
        source = "explicit"

        def check_available(self) -> tuple[bool, str]:
            return True, "FFmpeg/FFprobe 9.0.2"

    monkeypatch.setattr(doctor_mod, "FFmpegEngine", FakeEngine)
    monkeypatch.setattr(
        doctor_mod,
        "probe_video_encoder_tier",
        lambda _engine: VideoEncoderProbe(
            tier="none",
            encoder=None,
            hw_status="hw: none",
            candidates_listed=(),
            failed_candidates=(),
            ffmpeg_sha256="abc",
        ),
    )
    report = doctor_mod.run_doctor_checks()
    video_checks = [c for c in report.checks if c.message.startswith("video encoder:")]
    assert len(video_checks) == 1
    assert video_checks[0].status == "ok"
    assert video_checks[0].message == "video encoder: none (hw: none)"
    assert not any(c.status == "fail" and "video encoder" in c.message for c in report.checks)

    cli_result = CliRunner().invoke(setup_app, ["doctor"])
    assert "[ok] video encoder: none (hw: none)" in cli_result.stdout


def test_live_local_ffmpeg_probe() -> None:
    try:
        engine = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary pair not available in environment")

    ok, _msg = engine.check_available()
    if not ok:
        pytest.skip("FFmpeg binary pair unavailable")

    listed = engine.listed_encoders()
    assert listed is not None
    probe = probe_video_encoder_tier(engine)

    if host_platform.current().kernel == "darwin" and "h264_videotoolbox" in listed:
        assert probe.tier == "hw"
        assert probe.encoder == "h264_videotoolbox"
        assert probe.hw_status == "hw: h264_videotoolbox"
        assert probe.summary() == "hw: h264_videotoolbox"
        assert probe.ffmpeg_sha256

        cached_probe = probe_video_encoder_tier(engine)
        assert cached_probe.cached is True
        assert cached_probe.encoder == "h264_videotoolbox"
    else:
        assert probe.tier in {"hw", "openh264", "none"}
