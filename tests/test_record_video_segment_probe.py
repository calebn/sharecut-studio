from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from tests.video_segment_fixtures import h264_mp4, make_mp4, shift_fragment_clock

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.probe import ProbeIncomplete, ProbeInvalidData
from podcast_mcp.services.media import DownloadCancelled
from podcast_mcp.services.record import video_segment_probe as probe_mod
from podcast_mcp.services.record.video_segment_probe import (
    NotVideoError,
    ProbeToolMissingError,
    ProbeUnavailableError,
    VideoSegmentFacts,
    probe_staged_video,
)
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError


def test_a_plain_mp4_gives_its_scanned_length_and_first_pts(tmp_path: Path) -> None:
    facts = probe_staged_video(h264_mp4(tmp_path / "a.mp4", "plain_2s.mp4"))
    assert (facts.width, facts.height, facts.codec) == (320, 240, "h264")
    assert facts.duration_sec == pytest.approx(2.0, abs=0.01)
    assert facts.fps == 15.0


def test_the_facts_survive_a_json_round_trip(tmp_path: Path) -> None:
    facts = probe_staged_video(make_mp4(tmp_path / "a.mp4"))
    assert VideoSegmentFacts.from_json(facts.to_json()) == facts


def test_a_nonzero_start_is_the_first_packet_time(tmp_path: Path) -> None:
    facts = probe_staged_video(make_mp4(tmp_path / "a.mp4", ts_offset=0.5))
    assert facts.start_pts_sec == pytest.approx(0.5, abs=0.01)


@pytest.mark.parametrize("clock", [300, 950])
def test_a_fragmented_file_on_a_late_clock_is_measured_by_its_packets(
    tmp_path: Path, clock: int
) -> None:
    path = h264_mp4(tmp_path / "f.mp4", "fragmented_6s.mp4")
    shift_fragment_clock(path, clock)
    facts = probe_staged_video(path)
    assert facts.duration_sec == pytest.approx(6.0, abs=0.05)
    assert facts.start_pts_sec == pytest.approx(clock, abs=0.5)


def test_text_bytes_are_not_video(tmp_path: Path) -> None:
    path = tmp_path / "t.mp4"
    path.write_bytes(b"hello world " * 500)
    with pytest.raises(NotVideoError):
        probe_staged_video(path)


def test_audio_only_is_not_video(tmp_path: Path) -> None:
    with pytest.raises(NotVideoError):
        probe_staged_video(make_mp4(tmp_path / "a.mp4", video=False))


def test_a_file_cut_off_before_its_index_is_not_video(tmp_path: Path) -> None:
    whole = make_mp4(tmp_path / "w.mp4", seconds=2.0).read_bytes()
    cut = tmp_path / "c.mp4"
    cut.write_bytes(whole[: len(whole) // 2])
    with pytest.raises(NotVideoError):
        probe_staged_video(cut)


def test_fragments_without_the_init_segment_are_not_video(tmp_path: Path) -> None:
    whole = make_mp4(tmp_path / "f.mp4", fragmented=True, seconds=4).read_bytes()
    start = whole.index(b"moof") - 4
    headless = tmp_path / "h.mp4"
    headless.write_bytes(whole[start:])
    with pytest.raises(NotVideoError):
        probe_staged_video(headless)


def test_a_header_without_fragments_is_not_video(tmp_path: Path) -> None:
    whole = make_mp4(tmp_path / "f.mp4", fragmented=True, seconds=4).read_bytes()
    end = whole.index(b"moof") - 4
    header = tmp_path / "h.mp4"
    header.write_bytes(whole[:end])
    with pytest.raises(NotVideoError):
        probe_staged_video(header)


def test_b_frames_do_not_confuse_the_extent(tmp_path: Path) -> None:
    facts = probe_staged_video(h264_mp4(tmp_path / "b.mp4", "bframes_3s.mp4"))
    assert facts.duration_sec == pytest.approx(3.0, abs=0.01)
    assert facts.start_pts_sec >= 0.0


def test_a_negative_first_time_is_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = make_mp4(tmp_path / "n.mp4")
    monkeypatch.setattr(FFmpegEngine, "video_packet_extent", lambda *_a, **_k: (-0.1, 1.9))
    facts = probe_staged_video(path)
    assert facts.start_pts_sec == -0.1
    assert facts.duration_sec == pytest.approx(2.0)


def test_a_length_over_the_limit_is_not_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_mp4(tmp_path / "l.mp4")
    monkeypatch.setattr(FFmpegEngine, "video_packet_extent", lambda *_a, **_k: (0.0, 900.6))
    with pytest.raises(NotVideoError):
        probe_staged_video(path)
    monkeypatch.setattr(FFmpegEngine, "video_packet_extent", lambda *_a, **_k: (0.0, 900.4))
    assert probe_staged_video(path).duration_sec == pytest.approx(900.4)


def test_no_packets_is_not_video(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = make_mp4(tmp_path / "p.mp4")

    def none(*_a: Any, **_k: Any) -> Any:
        raise ProbeInvalidData("no packets")

    monkeypatch.setattr(FFmpegEngine, "video_packet_extent", none)
    with pytest.raises(NotVideoError):
        probe_staged_video(path)


@pytest.mark.parametrize(
    "failure",
    [ProbeIncomplete("timeout"), CodedValueError("other", code="probe_failed")],
)
def test_a_probe_that_did_not_finish_is_unreadable_not_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    path = make_mp4(tmp_path / "u.mp4")

    def boom(*_a: Any, **_k: Any) -> Any:
        raise failure

    monkeypatch.setattr(FFmpegEngine, "probe_video_json", boom)
    with pytest.raises(ProbeUnavailableError):
        probe_staged_video(path)


def test_a_missing_file_is_unreadable(tmp_path: Path) -> None:
    with pytest.raises(ProbeUnavailableError):
        probe_staged_video(tmp_path / "none.mp4")


def test_a_scan_that_did_not_finish_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_mp4(tmp_path / "s.mp4")

    def slow(*_a: Any, **_k: Any) -> Any:
        raise ProbeIncomplete("timeout")

    monkeypatch.setattr(FFmpegEngine, "video_packet_extent", slow)
    with pytest.raises(ProbeUnavailableError):
        probe_staged_video(path)


def test_a_missing_tool_is_told_apart(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = make_mp4(tmp_path / "m.mp4")

    def gone() -> Any:
        raise FFmpegPairResolutionError("no ffprobe")

    monkeypatch.setattr(probe_mod, "FFmpegEngine", gone)
    with pytest.raises(ProbeToolMissingError):
        probe_staged_video(path)


def test_a_killed_probe_is_incomplete_not_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = make_mp4(tmp_path / "k.mp4")
    real = subprocess.CompletedProcess(args=[], returncode=-9, stdout="", stderr="")
    monkeypatch.setattr("podcast_mcp.engines.ffmpeg.runtime.run", lambda *_a, **_k: real)
    with pytest.raises(ProbeIncomplete):
        FFmpegEngine().probe_video_json(path)


def test_a_cancelled_scan_raises_the_download_cancel(tmp_path: Path) -> None:
    path = make_mp4(tmp_path / "c.mp4", seconds=2)
    with pytest.raises(DownloadCancelled):
        probe_staged_video(path, cancel=lambda: True)


def _real_payload(path: Path) -> dict[str, Any]:
    return dict(FFmpegEngine().probe_video_json(path))


def _video_stream(payload: dict[str, Any]) -> dict[str, Any]:
    return next(s for s in payload["streams"] if s["codec_type"] == "video")


def _rotation_45(stream: dict[str, Any]) -> None:
    stream["side_data_list"] = [{"side_data_type": "Display Matrix", "rotation": 45}]


def _no_frames(stream: dict[str, Any]) -> None:
    stream["nb_frames"] = "0"


def _no_stream_duration(stream: dict[str, Any]) -> None:
    stream["duration"] = "0.000000"


def _control_character(stream: dict[str, Any]) -> None:
    stream["tags"] = {"encoder": "x\x01y"}


def _bad_timecode(stream: dict[str, Any]) -> None:
    stream["tags"] = {"timecode": "99:99:99:99"}


@pytest.mark.parametrize(
    "damage",
    [_rotation_45, _no_frames, _no_stream_duration, _control_character, _bad_timecode],
)
def test_a_good_file_with_an_odd_metadata_field_is_unreadable_not_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: Any
) -> None:
    path = make_mp4(tmp_path / "g.mp4")
    payload = _real_payload(path)
    damage(_video_stream(payload))
    monkeypatch.setattr(FFmpegEngine, "probe_video_json", lambda *_a, **_k: payload)
    with pytest.raises(ProbeUnavailableError):
        probe_staged_video(path)


def _drop_video(payload: dict[str, Any]) -> None:
    payload["streams"] = [s for s in payload["streams"] if s["codec_type"] != "video"]


def _refused_codec(payload: dict[str, Any]) -> None:
    _video_stream(payload)["codec_name"] = "prores_raw"


def _zero_width(payload: dict[str, Any]) -> None:
    _video_stream(payload)["width"] = 0


def _no_rates(payload: dict[str, Any]) -> None:
    stream = _video_stream(payload)
    stream["r_frame_rate"] = "0/0"
    stream["avg_frame_rate"] = "0/0"
    stream.pop("nb_frames", None)


def _no_codec_name(payload: dict[str, Any]) -> None:
    del _video_stream(payload)["codec_name"]


@pytest.mark.parametrize(
    "damage", [_drop_video, _refused_codec, _zero_width, _no_rates, _no_codec_name]
)
def test_a_payload_that_shows_no_video_is_not_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, damage: Any
) -> None:
    path = make_mp4(tmp_path / "g.mp4")
    payload = _real_payload(path)
    damage(payload)
    monkeypatch.setattr(FFmpegEngine, "probe_video_json", lambda *_a, **_k: payload)
    with pytest.raises(NotVideoError):
        probe_staged_video(path)
