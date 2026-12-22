"""Tests for chunked video render, cache reuse, social clip render, and master mux service."""

from __future__ import annotations

import hashlib
import json
import struct
import subprocess
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from tests.video_master_fixtures import trust_planted_master

from podcast_mcp.engines import video_export_orchestrator as _vo
from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe, probe_video_encoder_tier
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    Shot,
    SourceRecording,
    Track,
    Transcript,
    TranscriptWord,
    VideoStreamInfo,
    save_project,
)
from podcast_mcp.models.timeline import TrackRole
from podcast_mcp.models.video import FrameBox, Overlay, ProgramOutput, SyncStep
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import _video_render_captions as vcap
from podcast_mcp.services.media import _video_render_overlays as vov
from podcast_mcp.services.media import _video_render_sources as vsrc
from podcast_mcp.services.media import video_export as ve
from podcast_mcp.services.media import video_render as svc
from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress, RecordingProgress, bind_progress
from podcast_mcp.util.project_state import render_cancel_scope


@pytest.fixture(autouse=True)
def _planted_master(monkeypatch: pytest.MonkeyPatch) -> None:
    trust_planted_master(monkeypatch)


_HW_PROBE = VideoEncoderProbe(
    tier="hw",
    encoder="h264_videotoolbox",
    hw_status="hw: h264_videotoolbox",
    candidates_listed=("h264_videotoolbox",),
    failed_candidates=(),
    ffmpeg_sha256="a" * 64,
)
_SW_PROBE = VideoEncoderProbe(
    tier="openh264",
    encoder="libopenh264",
    hw_status="hw: none",
    candidates_listed=("libopenh264",),
    failed_candidates=(),
    ffmpeg_sha256="b" * 64,
)
_NONE_PROBE = VideoEncoderProbe(
    tier="none",
    encoder=None,
    hw_status="hw: none",
    candidates_listed=(),
    failed_candidates=(),
    ffmpeg_sha256="",
)


def _setup_video_ws(
    workspace: Path,
    *,
    duration_sec: float = 1.0,
    with_video_file: bool = True,
    with_master_audio: bool = True,
    synced: bool = True,
) -> ProjectWorkspace:
    workspace.mkdir(parents=True, exist_ok=True)
    raw_dir = workspace / "raw"
    raw_dir.mkdir(exist_ok=True)
    cam_file = raw_dir / "cam_a.mp4"
    if with_video_file:
        cam_file.write_bytes(b"synthetic-camera-bytes")
    if with_master_audio:
        artifacts = workspace / "artifacts"
        artifacts.mkdir(exist_ok=True)
        (artifacts / "mastered.wav").write_bytes(b"RIFF-synthetic-wav")

    proj = EpisodeProject.create("Video Render Ep", str(workspace))
    proj.sources.append(
        SourceRecording(
            id="audio_host",
            path="raw/host.wav",
            speaker="Alice",
            duration_sec=duration_sec,
            sample_rate=48_000,
            channels=1,
        )
    )
    proj.sources.append(
        SourceRecording(
            id="src_cam_a",
            label="Cam A",
            path="raw/cam_a.mp4",
            duration_sec=duration_sec,
            channels=2,
            sample_rate=48_000,
            video=VideoStreamInfo(
                codec="h264",
                width=1920,
                height=1080,
                fps_num=30,
                fps_den=1,
                duration_sec=duration_sec,
            ),
        )
    )
    sync_refs = (
        [
            CameraSync(
                id="sync_1",
                lead_source_id="audio_host",
                offset_sec=0.0,
                method="timecode",
                confidence=5.0,
                confirmed=True,
            )
        ]
        if synced
        else [
            CameraSync(
                id="sync_1",
                lead_source_id="audio_host",
                offset_sec=0.0,
                method="audio",
                confidence=1.0,
                confirmed=False,
            )
        ]
    )
    proj.timeline.tracks.append(
        Track(id="t1", label="Alice", role=TrackRole.DIALOGUE, speaker="Alice")
    )
    proj.timeline.cameras.append(
        Camera(
            id="cam_a",
            label="Cam A",
            follows_track_id="t1",
            media=[CameraMedia(id="cam_a_m1", source_id="src_cam_a", sync=sync_refs)],
        )
    )
    proj.timeline.clips.append(
        Clip(
            id="clip_t1",
            source_id="audio_host",
            track_id="t1",
            source_start=0.0,
            source_end=duration_sec,
            timeline_start=0.0,
        )
    )
    proj.timeline.duration_sec = duration_sec
    proj.timeline.program.shots = [Shot(id="shot_1", start=0.0, end=duration_sec, cam="cam_a")]
    proj.transcript_data.per_track.append(
        Transcript(
            track_id="t1",
            source_id="audio_host",
            words=[TranscriptWord(text="Hello", start=0.1, end=0.4)],
        )
    )
    proj_path = workspace / "podcast.json"
    save_project(proj, proj_path)
    return ProjectWorkspace.open(proj_path)


def _fake_runner(calls: list[list[str]], *, empty_on_call: int | None = None) -> svc.Runner:
    def _run(argv: Sequence[str]) -> None:
        calls.append(list(argv))
        if empty_on_call is not None and len(calls) == empty_on_call:
            Path(argv[-1]).write_bytes(b"")
            return
        Path(argv[-1]).write_bytes(f"mp4-payload-{len(calls)}".encode())

    return _run


def test_real_ffmpeg_chunk_render_cache_reuse_and_social_clip(tmp_path: Path) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    live_probe = probe_video_encoder_tier(eng)
    if live_probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")

    ws_dir = tmp_path / "ep_live"
    ws = _setup_video_ws(ws_dir, duration_sec=0.5, with_video_file=False, with_master_audio=False)
    assert ws.project.sources[1].video is not None
    ws.project.sources[1].video.width = 320
    ws.project.sources[1].video.height = 240
    save_project(ws.project, ws.path)
    raw_cam = ws_dir / "raw" / "cam_a.mp4"
    master_wav = ws_dir / "artifacts" / "mastered.wav"
    master_wav.parent.mkdir(parents=True, exist_ok=True)

    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=navy:s=320x240:r=30:d=0.5",
            "-c:v",
            live_probe.encoder or "libopenh264",
            "-pix_fmt",
            "yuv420p",
            str(raw_cam),
        ],
        check=True,
    )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=0.5",
            "-c:a",
            "pcm_s16le",
            str(master_wav),
        ],
        check=True,
    )

    first = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(preset_id="youtube_1080p", output_path="live_out.mp4"),
        probe=live_probe,
    )
    out_file = ws_dir / "export" / "live_out.mp4"
    assert out_file.is_file()
    assert first.bytes_written > 0
    assert first.total_chunks == 1
    assert first.cache_hits == 0
    assert first.chunks_rendered == 1
    assert first.master_audio_muxed is True
    assert first.output_relpath == "export/live_out.mp4"

    probed = subprocess.run(
        [
            eng.ffprobe,
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name",
            "-of",
            "json",
            str(out_file),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    streams = json.loads(probed.stdout)["streams"]
    codec_types = {s["codec_type"] for s in streams}
    assert {"video", "audio"} <= codec_types

    # Second run hits 100% cached chunks without re-encoding chunks
    second = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(preset_id="youtube_1080p", output_path="live_out_2.mp4"),
        probe=live_probe,
    )
    assert second.cache_hits == 1
    assert second.chunks_rendered == 0
    assert second.bytes_written > 0

    # Live mid-episode social clip [0.5, 1.5] from a 2.0s synthetic video+audio source
    ws_mid_dir = tmp_path / "ep_live_mid"
    ws_mid = _setup_video_ws(
        ws_mid_dir, duration_sec=2.0, with_video_file=False, with_master_audio=False
    )
    ws_mid.project.transcript_data.per_track[0].words = [
        TranscriptWord(text="Early", start=0.1, end=0.3),
        TranscriptWord(text="Inside", start=0.7, end=1.2),
        TranscriptWord(text="Late", start=1.7, end=1.9),
    ]
    assert ws_mid.project.sources[1].video is not None
    ws_mid.project.sources[1].video.width = 320
    ws_mid.project.sources[1].video.height = 240
    save_project(ws_mid.project, ws_mid.path)
    mid_cam = ws_mid_dir / "raw" / "cam_a.mp4"
    mid_wav = ws_mid_dir / "artifacts" / "mastered.wav"
    mid_wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=teal:s=320x240:r=30:d=2.0",
            "-c:v",
            live_probe.encoder or "libopenh264",
            "-pix_fmt",
            "yuv420p",
            str(mid_cam),
        ],
        check=True,
    )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2.0",
            "-c:a",
            "pcm_s16le",
            str(mid_wav),
        ],
        check=True,
    )
    mid_clip = svc.render_project_social_clip(
        ws_mid,
        clip_id="clip_live_mid",
        start_sec=0.5,
        end_sec=1.5,
        options=svc.SocialClipRenderOptions(burn_captions=False, write_sidecar=True),
        probe=live_probe,
    )
    mid_out = ws_mid_dir / mid_clip.video_relpath
    assert mid_out.is_file()
    probed_mid = subprocess.run(
        [
            eng.ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type",
            "-of",
            "json",
            str(mid_out),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    parsed_mid = json.loads(probed_mid.stdout)
    assert {"video", "audio"} <= {s["codec_type"] for s in parsed_mid["streams"]}
    assert 0.8 <= float(parsed_mid["format"]["duration"]) <= 1.2
    assert mid_clip.sidecar_relpath is not None
    mid_sidecar = json.loads((ws_mid_dir / mid_clip.sidecar_relpath).read_text(encoding="utf-8"))
    assert mid_sidecar["encoder"]["encoder_name"] == mid_clip.encoder_used
    assert mid_sidecar["captions_format"] == "none"

    # Social clip render with real FFmpeg at t=0.0
    clip_res = svc.VideoRenderService(probe=live_probe).render_project_social_clip(
        ws,
        clip_id="clip_live_1",
        start_sec=0.0,
        end_sec=0.5,
        options=svc.SocialClipRenderOptions(burn_captions=False, write_sidecar=True),
    )
    assert (ws_dir / clip_res.video_relpath).is_file()
    assert clip_res.sidecar_relpath is not None
    assert (ws_dir / clip_res.sidecar_relpath).is_file()
    assert clip_res.captions_burned_in is False
    assert clip_res.master_audio_muxed is True


def test_chunked_video_render_cache_and_social_clip_with_mock_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "'\\''" in vsrc.concat_line(tmp_path / "chunk'name.mp4")
    monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda *_a: _HW_PROBE)
    monkeypatch.setattr(svc, "probe_video_encoder_tier", lambda *_a: _HW_PROBE)

    ws = _setup_video_ws(tmp_path / "ep_multi", duration_sec=90.0)
    calls: list[list[str]] = []
    first = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(
            preset_id="youtube_1080p",
            cache_dir_rel="cache/custom_chunks",
            allow_hevc_hardware=True,
        ),
        probe=_HW_PROBE,
        runner=_fake_runner(calls),
        ffmpeg_bin="ffmpeg",
    )
    assert first.total_chunks == 2
    assert first.chunks_rendered == 2
    assert first.cache_hits == 0
    assert first.encoder_used == "h264_videotoolbox"
    assert len(calls) == 3  # 2 chunks + 1 mux
    assert first.to_dict()["chunks_rendered"] == 2

    # Delete chunk 1 from cache while keeping chunk 0 -> partial cache reuse (1 hit, 1 rendered)
    cache_files = sorted((tmp_path / "ep_multi" / "cache" / "custom_chunks").glob("*.mp4"))
    assert len(cache_files) == 2
    cache_files[1].unlink()

    calls2: list[list[str]] = []
    second = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(
            preset_id="youtube_1080p",
            cache_dir_rel="cache/custom_chunks",
            allow_hevc_hardware=True,
        ),
        probe=lambda: _HW_PROBE,
        runner=_fake_runner(calls2),
        ffmpeg_bin="ffmpeg",
    )
    assert second.cache_hits == 1
    assert second.chunks_rendered == 1
    assert len(calls2) == 2  # 1 missing chunk + 1 mux

    # Burned-in ASS captions clip render verifies temporary .ass creation, cleanup, and sidecar
    cap_calls: list[list[str]] = []
    cap_svc = svc.VideoRenderService(
        probe=_HW_PROBE, runner=_fake_runner(cap_calls), ffmpeg_bin="ffmpeg"
    )
    cap_res = cap_svc.render_project_social_clip(
        ws,
        clip_id="clip_burn_cap",
        start_sec=0.0,
        end_sec=1.0,
        options=svc.SocialClipRenderOptions(burn_captions=True, write_sidecar=True),
    )
    assert cap_res.captions_burned_in is True
    assert any("ass=filename=" in tok for tok in cap_calls[0])
    assert not list((tmp_path / "ep_multi" / "export" / "clips").glob(".captions-*"))
    assert cap_res.sidecar_relpath is not None
    assert (tmp_path / "ep_multi" / cap_res.sidecar_relpath).is_file()

    # Third run without master audio on 1-chunk project with require_master_audio=False -> copy_file_atomic
    ws_one = _setup_video_ws(tmp_path / "ep_one", duration_sec=1.0, with_master_audio=False)
    calls3: list[list[str]] = []
    one_res = svc.render_project_video(
        ws_one,
        options=svc.VideoRenderOptions(require_master_audio=False),
        probe=_SW_PROBE,
        runner=_fake_runner(calls3),
        ffmpeg_bin="ffmpeg",
    )
    assert one_res.master_audio_muxed is False
    assert len(calls3) == 1
    assert (tmp_path / "ep_one" / one_res.output_relpath).is_file()

    # Social clip via service without captions or sidecar + no master audio
    ws_clip = _setup_video_ws(tmp_path / "ep_clip", duration_sec=2.0, with_master_audio=False)
    clip_calls: list[list[str]] = []
    clip_svc = svc.VideoRenderService(
        probe=_SW_PROBE, runner=_fake_runner(clip_calls), ffmpeg_bin="ffmpeg"
    )
    clip_res = clip_svc.render_project_social_clip(
        ws_clip,
        clip_id="clip_no_cap",
        start_sec=0.0,
        end_sec=1.0,
        options=svc.SocialClipRenderOptions(
            burn_captions=False, write_sidecar=False, require_master_audio=False
        ),
    )
    assert clip_res.sidecar_relpath is None
    assert clip_res.captions_burned_in is False
    assert clip_res.master_audio_muxed is False
    assert clip_res.to_dict()["clip_id"] == "clip_no_cap"
    assert not (tmp_path / "ep_clip" / "export" / "clips" / "clip_no_cap.json").exists()

    # Top-level render_project_social_clip forwarding probe + ffmpeg_bin + ASS shift + active shot camera
    monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda *_a: _HW_PROBE)
    calls_top: list[list[str]] = []
    # Multi-camera workspace: shot_1 uses cam_a [0..30), shot_2 uses cam_b [30..90)
    (tmp_path / "ep_multi" / "raw" / "cam_b.mp4").write_bytes(b"cam-b-bytes")
    ws.project.sources.append(
        SourceRecording(
            id="src_cam_b",
            label="Cam B",
            path="raw/cam_b.mp4",
            duration_sec=90.0,
            channels=2,
            sample_rate=48_000,
            video=VideoStreamInfo(
                codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=90.0
            ),
        )
    )
    ws.project.timeline.cameras.append(
        Camera(
            id="cam_b",
            label="Cam B",
            follows_track_id="t1",
            media=[
                CameraMedia(
                    id="cam_b_m1",
                    source_id="src_cam_b",
                    sync=[
                        CameraSync(
                            id="sync_2",
                            lead_source_id="audio_host",
                            offset_sec=0.0,
                            method="timecode",
                            confidence=5.0,
                            confirmed=True,
                        )
                    ],
                )
            ],
        )
    )
    ws.project.timeline.program.shots = [
        Shot(id="shot_1", start=0.0, end=30.0, cam="cam_a"),
        Shot(id="shot_2", start=30.0, end=90.0, cam="cam_b"),
    ]
    ws.project.transcript_data.per_track[0].words = [
        TranscriptWord(text="Before", start=1.0, end=2.0),
        TranscriptWord(text="Inside", start=65.2, end=66.0),
        TranscriptWord(text="After", start=78.0, end=79.0),
    ]
    save_project(ws.project, ws.path)
    captured_ass: list[str] = []

    def _capture_ass_runner(argv: Sequence[str]) -> None:
        if "-filter_complex" in argv:
            fc = argv[argv.index("-filter_complex") + 1]
            if "ass=filename=" in fc:
                raw_path = (
                    fc.split("ass=filename=", 1)[1]
                    .split("[", 1)[0]
                    .replace("\\\\", "\\")
                    .replace("\\:", ":")
                )
                captured_ass.append(Path(raw_path).read_text(encoding="utf-8"))
        _fake_runner(calls_top)(argv)

    top_res = svc.render_project_social_clip(
        ws,
        clip_id="clip_top_1",
        start_sec=65.0,
        end_sec=75.0,
        options=svc.SocialClipRenderOptions(burn_captions=True, write_sidecar=True),
        probe=_SW_PROBE,
        runner=_capture_ass_runner,
        ffmpeg_bin="ffmpeg",
    )
    assert top_res.clip_id == "clip_top_1"
    assert top_res.encoder_used == "libopenh264"
    assert len(calls_top) == 2
    assert any("cam_b.mp4" in tok for tok in calls_top[0])
    assert any(
        tok == "atrim=start=1.000000:duration=10.000000,asetpts=PTS-STARTPTS"
        for tok in calls_top[1]
    )
    assert captured_ass and "0:00:00.20,0:00:01.00" in captured_ass[0]
    assert "Before" not in captured_ass[0] and "After" not in captured_ass[0]
    assert top_res.sidecar_relpath is not None
    top_sc = json.loads(
        (tmp_path / "ep_multi" / top_res.sidecar_relpath).read_text(encoding="utf-8")
    )
    assert top_sc["encoder"]["tier"] == "openh264"
    assert top_sc["captions_format"] == "burned_in"

    # Unit checks for ASS shifting, sub-centisecond drop, karaoke trimming & shot gap fallback
    sample_ass = (
        "[Script Info]\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:02.00,Default,Host,0,0,0,,Before\n"
        "Dialogue: bad,line\n"
        "Dialogue: 0,not_a_time,0:00:05.00,Default,Host,0,0,0,,BadTime\n"
        "Dialogue: 0,0:00:08.00,0:00:10.00,Default,Host,0,0,0,,SubCsStart\n"
        "Dialogue: 0,0:00:09.00,0:00:12.00,Default,Host,0,0,0,,OverlapStart\n"
        "Dialogue: 0,0:00:14.00,0:00:18.00,Default,Host,0,0,0,,OverlapEnd\n"
        "Dialogue: 0,0:00:15.00,0:00:17.00,Default,Host,0,0,0,,SubCsEnd\n"
        "Dialogue: 0,0:00:25.00,0:00:26.00,Default,Host,0,0,0,,After\n"
    )
    shifted = vcap.shift_ass_text(sample_ass, start_sec=10.0, end_sec=15.0)
    assert "OverlapStart" in shifted and "0:00:00.00,0:00:02.00" in shifted
    assert "OverlapEnd" in shifted and "0:00:04.00,0:00:05.00" in shifted
    assert "Before" not in shifted and "After" not in shifted and "BadTime" not in shifted
    assert "SubCsStart" not in shifted and "SubCsEnd" not in shifted

    # Sub-centisecond boundary graze (< 5 ms) rounds Start == End and is dropped cleanly
    graze_ass = (
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:10.00,0:00:10.02,Default,Host,0,0,0,,TooShortStart\n"
        "Dialogue: 0,0:00:14.99,0:00:15.05,Default,Host,0,0,0,,Kept\n"
    )
    graze_shifted = vcap.shift_ass_text(graze_ass, start_sec=10.017, end_sec=15.0)
    assert "TooShortStart" not in graze_shifted and "Kept" in graze_shifted
    graze_tail = vcap.shift_ass_text(graze_ass, start_sec=10.0, end_sec=14.994)
    assert "Kept" not in graze_tail and "TooShortStart" in graze_tail

    # Straddling karaoke {\k}/{\kf}/{\ko} trimming consumes elapsed lead centiseconds
    karaoke_ass = (
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:08.00,0:00:11.00,Default,Host,0,0,0,,{\\k50}{\\k80}First{\\k40} second{\\k60} third\n"
        "Dialogue: 0,0:00:08.50,0:00:10.50,Default,Host,0,0,0,,{\\b1\\kf60}{\\ko50}Alpha\n"
        "Dialogue: 0,0:00:09.00,0:00:10.00,Default,Host,0,0,0,,{\\k20}Short\n"
        "Dialogue: 0,0:00:11.00,0:00:12.00,Default,Host,0,0,0,,{\\k30}Intact\n"
    )
    k_shifted = vcap.shift_ass_text(karaoke_ass, start_sec=9.0, end_sec=15.0)
    assert "{\\k0}{\\k30}First{\\k40} second{\\k60} third" in k_shifted
    assert "{\\b1\\kf10}{\\ko50}Alpha" in k_shifted
    assert "{\\k20}Short" in k_shifted
    assert "{\\k30}Intact" in k_shifted
    assert vcap.trim_karaoke_tags("{\\k20}Done", 100) == "{\\k0}Done"
    assert vcap.trim_karaoke_tags("{\\k20\\k50}Dual", 20) == "{\\k0\\k50}Dual"
    assert vcap.trim_karaoke_tags("plain", 50) == "plain"
    sub_cs_trim = vcap.shift_ass_text(
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:09.00,0:00:10.00,Default,Host,0,0,0,,{\\k30}MicroTrim\n",
        start_sec=9.002,
        end_sec=10.0,
    )
    assert "{\\k30}MicroTrim" in sub_cs_trim

    empty_win = vcap.shift_ass_text(sample_ass, start_sec=100.0, end_sec=105.0)
    assert "Dialogue:" not in empty_win and "[Events]" in empty_win
    cp_gap = ve.plan_project_social_clip(
        ws, clip_id="clip_gap_fb", start_sec=85.0, end_sec=86.0, write_sidecar=False
    )
    ws.project.timeline.program.shots.clear()
    gap_slices = vsrc.resolve_social_shot_slices(
        ws.project,
        {"src_cam_a": Path("/a"), "src_cam_b": Path("/b")},
        SessionTimeline(ws.project),
        cp_gap,
        _vp.FrameRate(30, 1),
    )
    assert gap_slices[0].src_file == Path("/a") and gap_slices[0].source_start_sec == 85.0


def test_video_render_validation_readiness_and_failure_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda *_a: _HW_PROBE)
    # Audio-only sovereignty -> no_video
    audio_dir = tmp_path / "ep_audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    audio_proj = audio_dir / "podcast.json"
    save_project(EpisodeProject.create("Audio Only", str(audio_dir)), audio_proj)
    audio_ws = ProjectWorkspace.open(audio_proj)
    with pytest.raises(CodedValueError) as no_vid:
        svc.render_project_video(
            audio_ws, probe=_HW_PROBE, runner=lambda _a: None, ffmpeg_bin="ffmpeg"
        )
    assert no_vid.value.code == "no_video"

    ws = _setup_video_ws(tmp_path / "ep_errs", duration_sec=2.0)

    def _bad_probe() -> VideoEncoderProbe:
        return "not-a-probe"  # type: ignore[return-value]

    # Bad init / type validations
    for bad_init in (
        lambda: svc.VideoRenderService(ffmpeg_bin="  "),
        lambda: svc.VideoRenderService(runner="bad"),  # type: ignore[arg-type]
        lambda: svc.render_project_video("bad"),  # type: ignore[arg-type]
        lambda: svc.render_project_video(ws, options="bad"),  # type: ignore[arg-type]
        lambda: svc.VideoRenderService(probe=_HW_PROBE).render_project_social_clip(
            "bad",  # type: ignore[arg-type]
            clip_id="c1",
            start_sec=0.0,
            end_sec=1.0,
        ),
        lambda: svc.VideoRenderService(probe=_HW_PROBE).render_project_social_clip(
            ws,
            clip_id="c1",
            start_sec=0.0,
            end_sec=1.0,
            options="bad",  # type: ignore[arg-type]
        ),
        lambda: svc.VideoRenderService(probe=_HW_PROBE).render_project_social_clip(
            ws,
            clip_id="c1",
            start_sec=0.0,
            end_sec=1.0,
            options=svc.SocialClipRenderOptions(burn_captions="yes"),  # type: ignore[arg-type]
        ),
        lambda: svc.VideoRenderService(probe=_HW_PROBE).render_project_social_clip(
            ws,
            clip_id="c1",
            start_sec=0.0,
            end_sec=1.0,
            options=svc.SocialClipRenderOptions(allow_hevc_hardware="yes"),  # type: ignore[arg-type]
        ),
        lambda: svc.render_project_video(ws, probe=_bad_probe, runner=lambda _a: None),
        lambda: svc.render_project_video(
            ws,
            options=svc.VideoRenderOptions(cache_dir_rel="../escape"),
            probe=_HW_PROBE,
            runner=lambda _a: None,
        ),
    ):
        with pytest.raises(CodedValueError):
            bad_init()

    # Probe none -> no_encoder; 4K with OpenH264 -> no_encoder
    with pytest.raises(CodedValueError) as enc_none:
        svc.render_project_video(ws, probe=_NONE_PROBE, runner=lambda _a: None, ffmpeg_bin="ffmpeg")
    assert enc_none.value.code == "no_encoder"

    with pytest.raises(CodedValueError) as clip_enc_none:
        svc.VideoRenderService(probe=_NONE_PROBE).render_project_social_clip(
            ws, clip_id="c_noenc", start_sec=0.0, end_sec=1.0
        )
    assert clip_enc_none.value.code == "no_encoder"

    with pytest.raises(CodedValueError) as enc_4k:
        svc.render_project_video(
            ws,
            options=svc.VideoRenderOptions(preset_id="youtube_4k"),
            probe=_SW_PROBE,
            runner=lambda _a: None,
            ffmpeg_bin="ffmpeg",
        )
    assert enc_4k.value.code == "no_encoder"

    # Unsynced camera & missing media & missing master audio & multi-chunk without master audio
    ws_unsync = _setup_video_ws(tmp_path / "ep_unsync", synced=False)
    with pytest.raises(CodedValueError):
        svc.render_project_video(
            ws_unsync, probe=_HW_PROBE, runner=lambda _a: None, ffmpeg_bin="ffmpeg"
        )

    ws_miss = _setup_video_ws(tmp_path / "ep_miss_file", with_video_file=False)
    with pytest.raises(CodedValueError) as miss_exc:
        svc.render_project_video(
            ws_miss, probe=_HW_PROBE, runner=lambda _a: None, ffmpeg_bin="ffmpeg"
        )
    assert miss_exc.value.code == "missing_media"

    ws_nomaster = _setup_video_ws(
        tmp_path / "ep_nomaster", duration_sec=90.0, with_master_audio=False
    )
    with pytest.raises(CodedValueError) as nm1:
        svc.render_project_video(
            ws_nomaster, probe=_HW_PROBE, runner=lambda _a: None, ffmpeg_bin="ffmpeg"
        )
    assert nm1.value.code == "missing_media"

    with pytest.raises(CodedValueError) as nm2:
        svc.render_project_video(
            ws_nomaster,
            options=svc.VideoRenderOptions(require_master_audio=False),
            probe=_HW_PROBE,
            runner=_fake_runner([]),
            ffmpeg_bin="ffmpeg",
        )
    assert nm2.value.code == "missing_media"

    # Missing explicit camera media / unknown source_id in resolve_camera_sources
    ws_empty_cam = _setup_video_ws(tmp_path / "ep_nocammedia")
    ws_empty_cam.project.timeline.cameras[0].media.clear()
    with pytest.raises(CodedValueError) as ec_exc:
        vsrc.resolve_camera_sources(ws_empty_cam, ws_empty_cam.path.parent)
    assert ec_exc.value.code == "missing_media"

    ws_bad_src = _setup_video_ws(tmp_path / "ep_badsrc")
    ws_bad_src.project.sources.clear()
    with pytest.raises(CodedValueError) as bs_exc:
        vsrc.resolve_camera_sources(ws_bad_src, ws_bad_src.path.parent)
    assert bs_exc.value.code == "missing_media"

    # Duplicate source_id referenced across cameras caches cleanly
    ws_dup = _setup_video_ws(tmp_path / "ep_dup")
    ws_dup.project.timeline.cameras.append(
        Camera(
            id="cam_b",
            label="Cam B",
            follows_track_id="t1",
            media=[
                CameraMedia(
                    id="cam_b_m1",
                    source_id="src_cam_a",
                    sync=[
                        CameraSync(
                            id="sync_b",
                            lead_source_id="audio_host",
                            offset_sec=0.0,
                            method="timecode",
                            confidence=5.0,
                            confirmed=True,
                        )
                    ],
                )
            ],
        )
    )
    resolved_dups = vsrc.resolve_camera_sources(ws_dup, ws_dup.path.parent)
    assert set(resolved_dups) == {"src_cam_a"}

    # Missing explicit master_audio_path -> missing_media
    with pytest.raises(CodedValueError) as ma_exc:
        svc.render_project_video(
            ws,
            options=svc.VideoRenderOptions(master_audio_path="export/missing.wav"),
            probe=_HW_PROBE,
            runner=lambda _a: None,
            ffmpeg_bin="ffmpeg",
        )
    assert ma_exc.value.code == "missing_media"

    # Runner failure modes (CalledProcessError, TimeoutExpired, OSError, empty output) + no orphan temp/sidecar
    def _failing_runner(err: Exception) -> svc.Runner:
        def _run(_argv: Sequence[str]) -> None:
            raise err

        return _run

    for exc_obj in (
        process.CalledProcessError(2, ["ffmpeg"]),
        process.TimeoutExpired(["ffmpeg"], 1.0),
        OSError("exec failed"),
    ):
        with pytest.raises(CodedValueError) as r_exc:
            svc.render_project_video(
                ws,
                probe=_HW_PROBE,
                runner=_failing_runner(exc_obj),
                ffmpeg_bin="ffmpeg",
            )
        assert r_exc.value.code == "video_render_failed"
        assert str(tmp_path) not in str(r_exc.value)

    with pytest.raises(CodedValueError) as empty_exc:
        svc.render_project_video(
            ws,
            probe=_HW_PROBE,
            runner=_fake_runner([], empty_on_call=1),
            ffmpeg_bin="ffmpeg",
        )
    assert empty_exc.value.code == "video_render_failed"
    assert not list((tmp_path / "ep_errs" / "cache").rglob(".part-*"))

    # Pre-render sidecar symlink rejection fails fast BEFORE invoking FFmpeg runner
    outside_target = tmp_path / "outside.json"
    outside_target.write_text("keep", encoding="utf-8")
    clips_dir = tmp_path / "ep_errs" / "export" / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    (clips_dir / "sym_clip.json").symlink_to(outside_target)
    sym_calls: list[list[str]] = []
    with pytest.raises(CodedValueError) as sym_exc:
        svc.render_project_social_clip(
            ws,
            clip_id="sym_clip",
            start_sec=0.0,
            end_sec=1.0,
            options=svc.SocialClipRenderOptions(write_sidecar=True),
            probe=_HW_PROBE,
            runner=_fake_runner(sym_calls),
            ffmpeg_bin="ffmpeg",
        )
    assert sym_exc.value.code == "invalid_path"
    assert sym_calls == []
    assert outside_target.read_text(encoding="utf-8") == "keep"

    def _raise_cpe(_argv: Sequence[str]) -> None:
        raise process.CalledProcessError(2, ["ffmpeg"])

    monkeypatch.setattr(process, "run", lambda *_a, **_kw: None)
    svc._default_runner(["ffmpeg", "-version"])
    monkeypatch.undo()

    # Lazy FFmpegEngine error -> ffmpeg_unavailable, plus _raise_cpe cleans up unused runner check
    monkeypatch.setattr(
        svc,
        "FFmpegEngine",
        lambda *_a, **_kw: (_ for _ in ()).throw(FFmpegPairResolutionError("no")),
    )
    with pytest.raises(CodedValueError) as no_ff:
        svc.VideoRenderService(probe=_HW_PROBE)._bin()
    assert no_ff.value.code == "ffmpeg_unavailable"

    def _dummy_argv(p: Path) -> tuple[str, ...]:
        return ("ffmpeg", str(p))

    with pytest.raises(CodedValueError):
        svc._run_ffmpeg_to_path(_raise_cpe, _dummy_argv, tmp_path / "dummy.mp4")


def test_video_render_fps_level_and_session_timeline_sync_pts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda *_a: _HW_PROBE)
    ws_dir = tmp_path / "ep_sync"
    ws = _setup_video_ws(ws_dir, duration_sec=90.0)
    (ws_dir / "raw" / "cam_b.mp4").write_bytes(b"cam-b-seg2")
    # Reconfigure project to 60 fps + multi-segment CameraSync with non-zero offset_sec
    ws.project.sources[1] = SourceRecording(
        id="src_cam_a",
        label="Cam A Seg 1",
        path="raw/cam_a.mp4",
        duration_sec=35.0,
        channels=2,
        sample_rate=48_000,
        video=VideoStreamInfo(
            codec="h264", width=1920, height=1080, fps_num=60, fps_den=1, duration_sec=35.0
        ),
    )
    ws.project.sources.append(
        SourceRecording(
            id="src_cam_b",
            label="Cam A Seg 2",
            path="raw/cam_b.mp4",
            duration_sec=90.0,
            channels=2,
            sample_rate=48_000,
            video=VideoStreamInfo(
                codec="h264", width=1920, height=1080, fps_num=60, fps_den=1, duration_sec=90.0
            ),
        )
    )
    ws.project.timeline.cameras[0] = Camera(
        id="cam_a",
        label="Cam A",
        follows_track_id="t1",
        media=[
            CameraMedia(
                id="cam_a_m1",
                source_id="src_cam_a",
                sync=[
                    CameraSync(
                        id="sync_1",
                        lead_source_id="audio_host",
                        offset_sec=5.0,
                        method="timecode",
                        confidence=5.0,
                        confirmed=True,
                    )
                ],
            ),
            CameraMedia(
                id="cam_a_m2",
                source_id="src_cam_b",
                sync=[
                    CameraSync(
                        id="sync_2",
                        lead_source_id="audio_host",
                        offset_sec=-25.0,
                        method="timecode",
                        confidence=5.0,
                        confirmed=True,
                    )
                ],
            ),
        ],
    )
    ws.project.timeline.program.outputs = [
        ProgramOutput(id="out_1080", aspect="16:9", preset="youtube_1080p", fps_num=60, fps_den=1),
        ProgramOutput(
            id="out_vert", aspect="9:16", preset="social_vertical", fps_num=60, fps_den=1
        ),
    ]
    save_project(ws.project, ws.path)

    vid_calls: list[list[str]] = []
    vid_res = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(preset_id="youtube_1080p"),
        probe=_HW_PROBE,
        runner=_fake_runner(vid_calls),
        ffmpeg_bin="ffmpeg",
    )
    assert vid_res.total_chunks == 2
    assert len(vid_calls) == 5  # Chunk 0 (seg0 [0..30] + seg1 [30..60] + concat) + Chunk 1 + mux
    # Chunk 0 sub-slice 0 (t=0..30): cam_a_m1 (src_cam_a) at PTS 5.0, H.264 level 4.2 for 60 fps
    assert any("cam_a.mp4" in tok for tok in vid_calls[0])
    assert vid_calls[0][vid_calls[0].index("-level:v") + 1] == "4.2"
    assert (
        "trim=start=1.000000:duration=30.000000,setpts=PTS-STARTPTS"
        in (vid_calls[0][vid_calls[0].index("-filter_complex") + 1])
    )
    # Chunk 0 sub-slice 1 (t=30..60) switches cleanly at seg1 boundary, then Chunk 1 [60..90] PTS 35.0
    assert any("cam_b.mp4" in tok for tok in vid_calls[1])
    assert vid_calls[2][vid_calls[2].index("-f") + 1] == "concat"
    assert any("cam_b.mp4" in tok for tok in vid_calls[3])
    assert "34.000000" in vid_calls[3]

    # Social clip at [40.0, 45.0]: slices cam_b.mp4 at PTS 15.0 (40 - 25), audio still windows 40..45
    clip_calls: list[list[str]] = []
    clip_res = svc.render_project_social_clip(
        ws,
        clip_id="clip_sync_seg2",
        start_sec=40.0,
        end_sec=45.0,
        options=svc.SocialClipRenderOptions(preset_id="social_vertical", write_sidecar=False),
        probe=_HW_PROBE,
        runner=_fake_runner(clip_calls),
        ffmpeg_bin="ffmpeg",
    )
    assert clip_res.clip_id == "clip_sync_seg2"
    assert len(clip_calls) == 2
    assert any("cam_b.mp4" in tok for tok in clip_calls[0])
    assert clip_calls[0][clip_calls[0].index("-level:v") + 1] == "4.2"
    assert "14.000000" in clip_calls[0]  # MediaSeek at 15.0 with 1.0s preroll -> -ss 14.0
    assert "39.000000" in clip_calls[1]  # master audio seek at timeline 40.0 -> -ss 39.0

    # Fallback branches in _fallback_camera_source / resolve_social_shot_slices without sync or cameras
    fb_path, fb_sid, fb_pts = vsrc._fallback_camera_source(
        ws.project,
        {"src_cam_a": Path("/a")},
        "unknown_cam",
        fallback_source_id="src_cam_a",
    )
    assert fb_path == Path("/a") and fb_sid == "src_cam_a" and fb_pts is None
    fb_any_path, fb_any_sid, fb_any_pts = vsrc._fallback_camera_source(
        ws.project,
        {"src_cam_x": Path("/x")},
        "unknown_cam",
    )
    assert fb_any_path == Path("/x") and fb_any_sid == "src_cam_x" and fb_any_pts is None

    ws_missing_disk = _setup_video_ws(tmp_path / "ep_nodisk")
    (tmp_path / "ep_nodisk" / "raw" / "cam_a.mp4").unlink()
    with pytest.raises(CodedValueError) as md_exc:
        vsrc.resolve_camera_sources(ws_missing_disk, ws_missing_disk.path.parent)
    assert md_exc.value.code == "missing_media"

    ws_unsynced = _setup_video_ws(tmp_path / "ep_unsync", duration_sec=5.0, synced=False)
    un_path, un_sid, un_pts = vsrc._fallback_camera_source(
        ws_unsynced.project,
        {"src_cam_a": Path("/u")},
        "cam_a",
    )
    assert un_path == Path("/u") and un_sid == "src_cam_a" and un_pts is None

    un_fb, un_fb_sid, un_fb_pts = vsrc._fallback_camera_source(
        ws_unsynced.project,
        {"src_cam_a": Path("/fb")},
        "cam_a",
        fallback_source_id="src_cam_a",
    )
    assert un_fb == Path("/fb") and un_fb_sid == "src_cam_a" and un_fb_pts is None

    ws_unsynced.project.timeline.cameras[0].media.clear()
    un_empty, un_empty_sid, un_empty_pts = vsrc._fallback_camera_source(
        ws_unsynced.project,
        {"src_cam_a": Path("/em")},
        "cam_a",
    )
    assert un_empty == Path("/em") and un_empty_sid == "src_cam_a" and un_empty_pts is None

    ws_unsynced.project.timeline.program.shots.clear()
    ws_unsynced.project.timeline.cameras.clear()
    cp_nocam = ve.plan_project_social_clip(
        ws, clip_id="clip_nc", start_sec=0.0, end_sec=1.0, write_sidecar=False
    )
    no_cam_slices = vsrc.resolve_social_shot_slices(
        ws_unsynced.project,
        {"src_cam_a": Path("/nc")},
        SessionTimeline(ws_unsynced.project),
        cp_nocam,
        _vp.FrameRate(30, 1),
    )
    assert no_cam_slices[0].src_file == Path("/nc") and no_cam_slices[0].source_start_sec is None


def test_multicam_multishot_sync_cache_start_pts_and_xx5_ass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda *_a: _HW_PROBE)

    # Exact .xx5 centisecond half-up rounding parity between format_ass_timestamp and trim_karaoke_tags
    xx5_ass = (
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:00.00,0:00:01.00,Default,Host,0,0,0,,{\\k5}{\\k20}HalfUp\n"
    )
    xx5_shifted = vcap.shift_ass_text(xx5_ass, start_sec=0.025, end_sec=1.0)
    assert "0:00:00.00,0:00:00.98" in xx5_shifted
    assert "{\\k2}{\\k20}HalfUp" in xx5_shifted

    # Setup 2-camera project with non-zero container start_pts_sec=100.0 on cam_a
    ws_dir = tmp_path / "ep_mc"
    ws = _setup_video_ws(ws_dir, duration_sec=2.0)
    (ws_dir / "raw" / "cam_b.mp4").write_bytes(b"cam-b-mc")
    ws.project.sources[1] = SourceRecording(
        id="src_cam_a",
        label="Cam A",
        path="raw/cam_a.mp4",
        duration_sec=10.0,
        channels=2,
        sample_rate=48_000,
        video=VideoStreamInfo(
            codec="h264",
            width=1920,
            height=1080,
            fps_num=30,
            fps_den=1,
            duration_sec=10.0,
            start_pts_sec=100.0,
        ),
    )
    ws.project.sources.append(
        SourceRecording(
            id="src_cam_b",
            label="Cam B",
            path="raw/cam_b.mp4",
            duration_sec=10.0,
            channels=2,
            sample_rate=48_000,
            video=VideoStreamInfo(
                codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=10.0
            ),
        )
    )
    ws.project.timeline.cameras[0].media[0].sync = [
        CameraSync(
            id="sync_a",
            lead_source_id="audio_host",
            offset_sec=105.0,
            method="timecode",
            confidence=5.0,
            confirmed=True,
        )
    ]
    ws.project.timeline.cameras.append(
        Camera(
            id="cam_b",
            label="Cam B",
            follows_track_id="t1",
            media=[
                CameraMedia(
                    id="cam_b_m1",
                    source_id="src_cam_b",
                    sync=[
                        CameraSync(
                            id="sync_b",
                            lead_source_id="audio_host",
                            offset_sec=0.0,
                            method="timecode",
                            confidence=5.0,
                            confirmed=True,
                        )
                    ],
                )
            ],
        )
    )
    ws.project.timeline.program.shots = [
        Shot(id="sh_1", start=0.0, end=1.0, cam="cam_a"),
        Shot(id="sh_2", start=1.0, end=2.0, cam="cam_b"),
    ]
    ws.project.transcript_data.per_track[0].words = [
        TranscriptWord(text="One", start=0.5, end=0.9),
        TranscriptWord(text="Two", start=1.1, end=1.5),
    ]
    save_project(ws.project, ws.path)

    # Chunk 0 spans BOTH shots -> 2 subchunks + 1 video concat + 1 master mux = 4 calls
    calls_1: list[list[str]] = []
    res_1 = svc.render_project_video(
        ws,
        probe=_HW_PROBE,
        runner=_fake_runner(calls_1),
        ffmpeg_bin="ffmpeg",
    )
    assert res_1.chunks_rendered == 1
    assert res_1.cache_hits == 0
    assert len(calls_1) == 4
    assert any("cam_a.mp4" in tok for tok in calls_1[0])
    # frame.pts_sec = 0.0 + 105.0 = 105.0; normalized by start_pts_sec=100.0 -> rel 5.0 -> -ss 4.0
    assert "4.000000" in calls_1[0]
    assert any("cam_b.mp4" in tok for tok in calls_1[1])
    assert calls_1[2][calls_1[2].index("-f") + 1] == "concat"
    assert calls_1[2][calls_1[2].index("-c:v") + 1] == "copy"
    assert not list((ws_dir / "cache").rglob(".sub-*"))
    assert not list((ws_dir / "cache").rglob(".concat-*"))

    # Second run hits synced chunk cache (0 new renders)
    calls_2: list[list[str]] = []
    res_2 = svc.render_project_video(
        ws,
        probe=_HW_PROBE,
        runner=_fake_runner(calls_2),
        ffmpeg_bin="ffmpeg",
    )
    assert res_2.cache_hits == 1
    assert res_2.chunks_rendered == 0
    assert len(calls_2) == 1  # mux only

    # Changing CameraSync.offset_sec invalidates cached chunk cleanly without touching base chunk hash
    ws.project.timeline.cameras[0].media[0].sync[0].offset_sec = 106.5
    save_project(ws.project, ws.path)
    calls_3: list[list[str]] = []
    res_3 = svc.render_project_video(
        ws,
        probe=_HW_PROBE,
        runner=_fake_runner(calls_3),
        ffmpeg_bin="ffmpeg",
    )
    assert res_3.cache_hits == 0
    assert res_3.chunks_rendered == 1
    assert len(calls_3) == 4
    # New offset 106.5 -> normalized 6.5 -> MediaSeek -ss 6.0 + trim=start=0.5
    assert "6.000000" in calls_3[0]
    assert (
        "trim=start=0.500000:duration=1.000000"
        in calls_3[0][calls_3[0].index("-filter_complex") + 1]
    )

    # Multicam social clip [0.4, 1.6] spanning cam_a [0.4, 1.0] & cam_b [1.0, 1.6] + burned ASS
    # Verify render_project_captions is called ONCE per clip (not once per sub-slice).
    render_cap_count = 0
    real_render_caps = vcap.render_project_captions

    def _spy_render_caps(*args: object, **kwargs: object) -> object:
        nonlocal render_cap_count
        render_cap_count += 1
        return real_render_caps(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(vcap, "render_project_captions", _spy_render_caps)
    sc_calls: list[list[str]] = []
    sc_res = svc.render_project_social_clip(
        ws,
        clip_id="clip_mc",
        start_sec=0.4,
        end_sec=1.6,
        options=svc.SocialClipRenderOptions(burn_captions=True, write_sidecar=True),
        probe=_HW_PROBE,
        runner=_fake_runner(sc_calls),
        ffmpeg_bin="ffmpeg",
    )
    assert render_cap_count == 1
    assert sc_res.clip_id == "clip_mc"
    assert len(sc_calls) == 4  # 2 sub-clips + 1 video concat + 1 master mux
    assert any("cam_a.mp4" in tok for tok in sc_calls[0]) and any(
        "ass=filename=" in tok for tok in sc_calls[0]
    )
    assert any("cam_b.mp4" in tok for tok in sc_calls[1]) and any(
        "ass=filename=" in tok for tok in sc_calls[1]
    )
    assert sc_calls[2][sc_calls[2].index("-f") + 1] == "concat"
    assert not list((ws_dir / "export" / "clips").glob(".sub-*"))
    assert not list((ws_dir / "export" / "clips").glob(".captions-*"))

    # Edge branches: shot gap fill, CFR quantization, & consecutive continuous camera coalescing
    ws.project.timeline.program.shots = [
        Shot(id="g1", start=0.0, end=0.4, cam="cam_b"),
        Shot(id="g2", start=0.8, end=1.2, cam="cam_b"),
        Shot(id="g3", start=1.2, end=2.0, cam="cam_b"),
    ]
    tl = SessionTimeline(ws.project)
    srcs = vsrc.resolve_camera_sources(ws, ws_dir)
    cplan = ve.plan_project_social_clip(
        ws, clip_id="clip_gap", start_sec=0.0, end_sec=2.0, write_sidecar=False
    )
    gap_slices = vsrc.resolve_social_shot_slices(ws.project, srcs, tl, cplan, _vp.FrameRate(30, 1))
    # g1(cam_b 0..0.4) -> gap(cam_a 0.4..0.8) -> g2+g3 coalesced(cam_b 0.8..2.0) = 3 slices, 60f
    assert [sl.source_id for sl in gap_slices] == ["src_cam_b", "src_cam_a", "src_cam_b"]
    assert sum(sl.chunk.frame_count for sl in gap_slices) == 60

    # resolve_chunk_shot_slices ALSO fills [0.4, 0.8] gap, coalesces g2+g3, and preserves 60f/2.0s
    save_project(ws.project, ws.path)
    ep_gap_plan = ve.plan_project_video_export(ws, preset_id="youtube_1080p", probe=_HW_PROBE)
    chunk_gap_slices = vsrc.resolve_chunk_shot_slices(
        ws.project, srcs, tl, ep_gap_plan.chunks[0], ep_gap_plan.render_plan.entries[0]
    )
    assert [sl.source_id for sl in chunk_gap_slices] == ["src_cam_b", "src_cam_a", "src_cam_b"]
    assert sum(sl.chunk.frame_count for sl in chunk_gap_slices) == 60
    assert sum(sl.chunk.duration_sec for sl in chunk_gap_slices) == pytest.approx(2.0)

    # Sub-frame (<0.5f) shot + non-grid shot boundary (0.51s) preserve exact total frames on CFR grid
    ws.project.timeline.program.shots = [
        Shot(id="tiny", start=0.0, end=0.004, cam="cam_b"),
        Shot(id="ng1", start=0.004, end=0.51, cam="cam_a"),
        Shot(id="ng2", start=0.51, end=1.0, cam="cam_b"),
    ]
    cplan_ng = ve.plan_project_social_clip(
        ws, clip_id="clip_ng", start_sec=0.0, end_sec=1.0, write_sidecar=False
    )
    ng_slices = vsrc.resolve_social_shot_slices(
        ws.project, srcs, tl, cplan_ng, _vp.FrameRate(30, 1)
    )
    assert [sl.chunk.frame_count for sl in ng_slices] == [15, 15]
    assert [sl.chunk.duration_sec for sl in ng_slices] == [0.5, 0.5]

    # Sync-discontinuity / unsynced vs synced break prevents improper coalescing
    sl_synced = vsrc.ResolvedSlice(
        chunk=ng_slices[0].chunk,
        src_file=Path("/a"),
        source_id="s1",
        source_start_sec=0.0,
    )
    sl_unsync = vsrc.ResolvedSlice(
        chunk=ng_slices[1].chunk,
        src_file=Path("/a"),
        source_id="s1",
        source_start_sec=None,
    )
    assert len(vsrc._coalesce_slices((sl_synced, sl_unsync))) == 2
    assert len(vsrc._coalesce_slices((sl_unsync, sl_unsync))) == 1

    # Degenerate zero-overlap chunk shot_spans falls back cleanly via _fill_shot_gaps to 30 frames
    degen_spec = _vo.ExportChunkSpec(
        index=0,
        start_sec=0.0,
        end_sec=1.0,
        frame_count=30,
        shot_spans=(_vo.ChunkShotSpan("src_cam_a", 5.0, 6.0, "cam_a"),),
    )
    degen_entry = _vo.IncrementalChunkEntry(0, 0.0, 1.0, 30, "a" * 64, False, "cache/c0.mp4")
    degen_slices = vsrc.resolve_chunk_shot_slices(ws.project, srcs, tl, degen_spec, degen_entry)
    assert len(degen_slices) == 1 and degen_slices[0].chunk.duration_sec == 1.0


def test_real_ffmpeg_two_camera_multicam_episode_and_social_clip(tmp_path: Path) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    live_probe = probe_video_encoder_tier(eng)
    if live_probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")

    ws_dir = tmp_path / "ep_live_mc"
    ws = _setup_video_ws(ws_dir, duration_sec=1.0, with_video_file=False, with_master_audio=False)
    cam_a = ws_dir / "raw" / "cam_a.mp4"
    cam_b = ws_dir / "raw" / "cam_b.mp4"
    master_wav = ws_dir / "artifacts" / "mastered.wav"
    master_wav.parent.mkdir(parents=True, exist_ok=True)
    enc = live_probe.encoder or "libopenh264"

    for cam_path, color in ((cam_a, "blue"), (cam_b, "red")):
        subprocess.run(
            [
                eng.ffmpeg,
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:s=320x240:r=30:d=1.5",
                "-c:v",
                enc,
                "-pix_fmt",
                "yuv420p",
                "-g",
                "15",
                str(cam_path),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1.2",
            "-ar",
            "48000",
            "-ac",
            "1",
            str(master_wav),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )

    assert ws.project.sources[1].video is not None
    ws.project.sources[1].video.width = 320
    ws.project.sources[1].video.height = 240
    ws.project.sources.append(
        SourceRecording(
            id="src_cam_b",
            label="Cam B",
            path="raw/cam_b.mp4",
            duration_sec=1.5,
            channels=2,
            sample_rate=48_000,
            video=VideoStreamInfo(
                codec="h264", width=320, height=240, fps_num=30, fps_den=1, duration_sec=1.5
            ),
        )
    )
    ws.project.timeline.cameras.append(
        Camera(
            id="cam_b",
            label="Cam B",
            follows_track_id="t1",
            media=[
                CameraMedia(
                    id="cam_b_m1",
                    source_id="src_cam_b",
                    sync=[
                        CameraSync(
                            id="sync_2",
                            lead_source_id="audio_host",
                            offset_sec=0.0,
                            method="timecode",
                            confidence=5.0,
                            confirmed=True,
                        )
                    ],
                )
            ],
        )
    )
    ws.project.timeline.program.shots = [
        Shot(id="s1", start=0.0, end=0.51, cam="cam_a"),
        Shot(id="s2", start=0.51, end=1.0, cam="cam_b"),
    ]
    save_project(ws.project, ws.path)

    ep_res = svc.render_project_video(
        ws, options=svc.VideoRenderOptions(preset_id="youtube_1080p"), ffmpeg_bin=eng.ffmpeg
    )
    ep_out = ws_dir / ep_res.output_relpath
    assert ep_res.chunks_rendered == 1 and ep_out.is_file() and ep_out.stat().st_size > 0

    clip_res = svc.render_project_social_clip(
        ws,
        clip_id="live_mc_clip",
        start_sec=0.2,
        end_sec=0.8,
        options=svc.SocialClipRenderOptions(preset_id="social_vertical", burn_captions=False),
        ffmpeg_bin=eng.ffmpeg,
    )
    clip_out = ws_dir / clip_res.video_relpath
    assert (
        clip_res.master_audio_muxed is True and clip_out.is_file() and clip_out.stat().st_size > 0
    )

    # Also verify live FFmpeg shot-gap fill (gap between shots preserves exact 30 frames / 1.0 s)
    ws.project.timeline.program.shots = [
        Shot(id="lg1", start=0.0, end=0.3, cam="cam_b"),
        Shot(id="lg2", start=0.7, end=1.0, cam="cam_b"),
    ]
    save_project(ws.project, ws.path)
    gap_ep_res = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(
            preset_id="youtube_1080p", output_path="export/gap_live.mp4"
        ),
        ffmpeg_bin=eng.ffmpeg,
    )
    gap_ep_out = ws_dir / gap_ep_res.output_relpath
    assert gap_ep_out.is_file()

    for out_file, lo, hi, min_frames in (
        (ep_out, 0.9, 1.2, 30),
        (gap_ep_out, 0.9, 1.2, 30),
        (clip_out, 0.5, 0.75, 18),
    ):
        info = json.loads(
            subprocess.check_output(
                [
                    eng.ffprobe,
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_type,nb_frames:format=duration",
                    "-of",
                    "json",
                    str(out_file),
                ],
                text=True,
                timeout=30,
            )
        )
        stream_types = {st["codec_type"] for st in info["streams"]}
        assert stream_types == {"video", "audio"}
        v_stream = next(st for st in info["streams"] if st["codec_type"] == "video")
        assert int(v_stream["nb_frames"]) == min_frames
        dur = float(info["format"]["duration"])
        assert lo <= dur <= hi


def test_intrashot_camera_spans_ripple_segment_step_hole_and_ass_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda *_a: _HW_PROBE)

    # 1. Audio ripple cut mid-shot splits 1 shot into 2 slices with jumped source PTS + new cache key
    ws_rip_dir = tmp_path / "ep_rip"
    ws_rip = _setup_video_ws(ws_rip_dir, duration_sec=2.0)
    ws_rip.project.sources[1] = SourceRecording(
        id="src_cam_a",
        label="Cam A",
        path="raw/cam_a.mp4",
        duration_sec=10.0,
        channels=2,
        sample_rate=48_000,
        video=VideoStreamInfo(
            codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=10.0
        ),
    )
    ws_rip.project.sources[0] = SourceRecording(
        id="audio_host",
        path="raw/host.wav",
        speaker="Alice",
        duration_sec=10.0,
        sample_rate=48_000,
        channels=1,
    )
    ws_rip.project.timeline.clips = [
        Clip(
            id="c_pre",
            source_id="audio_host",
            track_id="t1",
            source_start=0.0,
            source_end=0.8,
            timeline_start=0.0,
        ),
        Clip(
            id="c_post",
            source_id="audio_host",
            track_id="t1",
            source_start=5.0,
            source_end=6.2,
            timeline_start=0.8,
        ),
    ]
    ws_rip.project.timeline.program.shots = [Shot(id="sh_one", start=0.0, end=2.0, cam="cam_a")]
    save_project(ws_rip.project, ws_rip.path)

    rip_plan = ve.plan_project_video_export(ws_rip, preset_id="youtube_1080p", probe=_HW_PROBE)
    rip_srcs = vsrc.resolve_camera_sources(ws_rip, ws_rip_dir)
    rip_slices = vsrc.resolve_chunk_shot_slices(
        ws_rip.project,
        rip_srcs,
        SessionTimeline(ws_rip.project),
        rip_plan.chunks[0],
        rip_plan.render_plan.entries[0],
    )
    assert len(rip_slices) == 2
    assert rip_slices[0].source_start_sec == pytest.approx(0.0)
    assert rip_slices[0].chunk.frame_count == 24
    assert rip_slices[1].source_start_sec == pytest.approx(5.0)
    assert rip_slices[1].chunk.frame_count == 36
    key_before = vsrc.chunk_sync_cache_key(rip_plan.render_plan.entries[0].chunk_hash, rip_slices)

    ws_rip.project.timeline.clips[1] = Clip(
        id="c_post",
        source_id="audio_host",
        track_id="t1",
        source_start=6.5,
        source_end=7.7,
        timeline_start=0.8,
    )
    save_project(ws_rip.project, ws_rip.path)
    rip_slices_2 = vsrc.resolve_chunk_shot_slices(
        ws_rip.project,
        rip_srcs,
        SessionTimeline(ws_rip.project),
        rip_plan.chunks[0],
        rip_plan.render_plan.entries[0],
    )
    assert rip_slices_2[1].source_start_sec == pytest.approx(6.5)
    assert (
        vsrc.chunk_sync_cache_key(rip_plan.render_plan.entries[0].chunk_hash, rip_slices_2)
        != key_before
    )

    # 2. Multi-file CameraMedia segment switch mid-shot + start_pts_sec normalization
    ws_seg_dir = tmp_path / "ep_seg"
    ws_seg = _setup_video_ws(ws_seg_dir, duration_sec=2.0)
    (ws_seg_dir / "raw" / "cam_seg1.mp4").write_bytes(b"seg1-bytes")
    ws_seg.project.sources[1] = SourceRecording(
        id="src_cam_a",
        label="Cam Seg 0",
        path="raw/cam_a.mp4",
        duration_sec=1.0,
        channels=2,
        sample_rate=48_000,
        video=VideoStreamInfo(
            codec="h264",
            width=1920,
            height=1080,
            fps_num=30,
            fps_den=1,
            duration_sec=1.0,
            start_pts_sec=10.0,
        ),
    )
    ws_seg.project.sources.append(
        SourceRecording(
            id="src_seg1",
            label="Cam Seg 1",
            path="raw/cam_seg1.mp4",
            duration_sec=2.0,
            channels=2,
            sample_rate=48_000,
            video=VideoStreamInfo(
                codec="h264",
                width=1920,
                height=1080,
                fps_num=30,
                fps_den=1,
                duration_sec=2.0,
                start_pts_sec=20.0,
            ),
        )
    )
    ws_seg.project.timeline.cameras[0].media = [
        CameraMedia(
            id="seg_m0",
            source_id="src_cam_a",
            sync=[
                CameraSync(
                    id="s0",
                    lead_source_id="audio_host",
                    offset_sec=10.0,
                    method="timecode",
                    confidence=5.0,
                    confirmed=True,
                )
            ],
        ),
        CameraMedia(
            id="seg_m1",
            source_id="src_seg1",
            sync=[
                CameraSync(
                    id="s1",
                    lead_source_id="audio_host",
                    offset_sec=19.0,
                    method="timecode",
                    confidence=5.0,
                    confirmed=True,
                )
            ],
        ),
    ]
    ws_seg.project.timeline.program.shots = [Shot(id="sh_seg", start=0.0, end=2.0, cam="cam_a")]
    save_project(ws_seg.project, ws_seg.path)

    seg_calls: list[list[str]] = []
    seg_res = svc.render_project_video(
        ws_seg,
        probe=_HW_PROBE,
        runner=_fake_runner(seg_calls),
        ffmpeg_bin="ffmpeg",
    )
    assert seg_res.chunks_rendered == 1 and len(seg_calls) == 4
    assert any("cam_a.mp4" in tok for tok in seg_calls[0])
    assert any("cam_seg1.mp4" in tok for tok in seg_calls[1])
    assert (
        "trim=start=0.000000:duration=1.000000"
        in (seg_calls[0][seg_calls[0].index("-filter_complex") + 1])
    )
    assert (
        "trim=start=0.000000:duration=1.000000"
        in (seg_calls[1][seg_calls[1].index("-filter_complex") + 1])
    )

    # 3. CameraSync step jump mid-shot splits cleanly at step seam
    ws_step_dir = tmp_path / "ep_step"
    ws_step = _setup_video_ws(ws_step_dir, duration_sec=2.0)
    ws_step.project.sources[1] = SourceRecording(
        id="src_cam_a",
        label="Cam Step",
        path="raw/cam_a.mp4",
        duration_sec=10.0,
        channels=2,
        sample_rate=48_000,
        video=VideoStreamInfo(
            codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=10.0
        ),
    )
    ws_step.project.timeline.cameras[0].media[0].sync = [
        CameraSync(
            id="s_step",
            lead_source_id="audio_host",
            offset_sec=0.0,
            steps=[SyncStep(at_sec=1.0, delta_sec=0.5)],
            method="timecode",
            confidence=5.0,
            confirmed=True,
        )
    ]
    save_project(ws_step.project, ws_step.path)
    step_plan = ve.plan_project_video_export(ws_step, preset_id="youtube_1080p", probe=_HW_PROBE)
    step_slices = vsrc.resolve_chunk_shot_slices(
        ws_step.project,
        vsrc.resolve_camera_sources(ws_step, ws_step_dir),
        SessionTimeline(ws_step.project),
        step_plan.chunks[0],
        step_plan.render_plan.entries[0],
    )
    assert len(step_slices) == 2
    assert step_slices[0].source_start_sec == pytest.approx(0.0)
    assert step_slices[1].source_start_sec == pytest.approx(1.5)

    # 4. Mid-shot HoleSpan (long audio gap) falls back cleanly and preserves exact sum(nf) == 60
    ws_hole_dir = tmp_path / "ep_hole"
    ws_hole = _setup_video_ws(ws_hole_dir, duration_sec=2.0)
    ws_hole.project.sources[0].duration_sec = 5.0
    ws_hole.project.sources[1].duration_sec = 5.0
    assert ws_hole.project.sources[1].video is not None
    ws_hole.project.sources[1].video.duration_sec = 5.0
    ws_hole.project.timeline.clips = [
        Clip(
            id="c_h1",
            source_id="audio_host",
            track_id="t1",
            source_start=0.0,
            source_end=0.6,
            timeline_start=0.0,
        ),
        Clip(
            id="c_h2",
            source_id="audio_host",
            track_id="t1",
            source_start=2.0,
            source_end=2.6,
            timeline_start=1.4,
        ),
    ]
    save_project(ws_hole.project, ws_hole.path)
    hole_plan = ve.plan_project_video_export(ws_hole, preset_id="youtube_1080p", probe=_HW_PROBE)
    hole_slices = vsrc.resolve_chunk_shot_slices(
        ws_hole.project,
        vsrc.resolve_camera_sources(ws_hole, ws_hole_dir),
        SessionTimeline(ws_hole.project),
        hole_plan.chunks[0],
        hole_plan.render_plan.entries[0],
    )
    assert [sl.chunk.frame_count for sl in hole_slices] == [18, 24, 18]
    assert sum(sl.chunk.frame_count for sl in hole_slices) == 60
    assert hole_slices[1].source_start_sec is None

    # Fallback parity in resolve_chunk_shot_slices: Hole on cam_a never inherits cam_b's sp0.source_id
    ws_fb_par = _setup_video_ws(ws_hole_dir, duration_sec=1.0, synced=False)
    (ws_hole_dir / "raw" / "cam_b_par.mp4").write_bytes(b"cam-b-par")
    ws_fb_par.project.sources.append(
        SourceRecording(
            id="src_cam_b_par",
            label="Cam B",
            path="raw/cam_b_par.mp4",
            duration_sec=1.0,
            channels=2,
            sample_rate=48_000,
            video=VideoStreamInfo(
                codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=1.0
            ),
        )
    )
    ws_fb_par.project.timeline.program.shots.clear()
    save_project(ws_fb_par.project, ws_fb_par.path)
    degen_other = _vo.ExportChunkSpec(
        index=0,
        start_sec=0.0,
        end_sec=1.0,
        frame_count=30,
        shot_spans=(_vo.ChunkShotSpan("src_cam_b_par", 5.0, 6.0, "cam_b"),),
    )
    par_slices = vsrc.resolve_chunk_shot_slices(
        ws_fb_par.project,
        {"src_cam_a": Path("/cam_a"), "src_cam_b_par": Path("/cam_b")},
        SessionTimeline(ws_fb_par.project),
        degen_other,
        _vo.IncrementalChunkEntry(0, 0.0, 1.0, 30, "a" * 64, False, "cache/c0.mp4"),
    )
    assert par_slices[0].source_id == "src_cam_a"

    # 5. Unconditional .captions-*.ass cleanup even when _bin() fails after ass_cb executes
    err_svc = svc.VideoRenderService(probe=_HW_PROBE, runner=_fake_runner([]), ffmpeg_bin=None)
    monkeypatch.setattr(
        svc,
        "FFmpegEngine",
        lambda *_a, **_kw: (_ for _ in ()).throw(FFmpegPairResolutionError("missing")),
    )
    with pytest.raises(CodedValueError) as ass_err:
        err_svc.render_project_social_clip(
            ws_step,
            clip_id="clip_ass_cleanup",
            start_sec=0.0,
            end_sec=1.0,
            options=svc.SocialClipRenderOptions(burn_captions=True, write_sidecar=False),
        )
    assert ass_err.value.code == "ffmpeg_unavailable"
    assert not list((ws_step_dir / "export" / "clips").glob(".captions-*"))


def test_real_ffmpeg_intrashot_segment_switch_episode_and_social_clip(tmp_path: Path) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    live_probe = probe_video_encoder_tier(eng)
    if live_probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")

    ws_dir = tmp_path / "ep_live_seg"
    ws = _setup_video_ws(ws_dir, duration_sec=1.0, with_video_file=False, with_master_audio=False)
    seg0 = ws_dir / "raw" / "cam_a.mp4"
    seg1 = ws_dir / "raw" / "cam_seg1.mp4"
    master_wav = ws_dir / "artifacts" / "mastered.wav"
    master_wav.parent.mkdir(parents=True, exist_ok=True)
    enc = live_probe.encoder or "libopenh264"

    for seg_path, color in ((seg0, "green"), (seg1, "yellow")):
        subprocess.run(
            [
                eng.ffmpeg,
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:s=320x240:r=30:d=0.6",
                "-c:v",
                enc,
                "-pix_fmt",
                "yuv420p",
                "-g",
                "15",
                str(seg_path),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1.1",
            "-ar",
            "48000",
            "-ac",
            "1",
            str(master_wav),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )

    ws.project.sources[1] = SourceRecording(
        id="src_cam_a",
        label="Seg 0",
        path="raw/cam_a.mp4",
        duration_sec=0.5,
        channels=2,
        sample_rate=48_000,
        video=VideoStreamInfo(
            codec="h264", width=320, height=240, fps_num=30, fps_den=1, duration_sec=0.5
        ),
    )
    ws.project.sources.append(
        SourceRecording(
            id="src_seg1",
            label="Seg 1",
            path="raw/cam_seg1.mp4",
            duration_sec=0.6,
            channels=2,
            sample_rate=48_000,
            video=VideoStreamInfo(
                codec="h264", width=320, height=240, fps_num=30, fps_den=1, duration_sec=0.6
            ),
        )
    )
    ws.project.timeline.cameras[0].media = [
        CameraMedia(
            id="live_seg0",
            source_id="src_cam_a",
            sync=[
                CameraSync(
                    id="ls0",
                    lead_source_id="audio_host",
                    offset_sec=0.0,
                    method="timecode",
                    confidence=5.0,
                    confirmed=True,
                )
            ],
        ),
        CameraMedia(
            id="live_seg1",
            source_id="src_seg1",
            sync=[
                CameraSync(
                    id="ls1",
                    lead_source_id="audio_host",
                    offset_sec=-0.5,
                    method="timecode",
                    confidence=5.0,
                    confirmed=True,
                )
            ],
        ),
    ]
    ws.project.timeline.program.shots = [Shot(id="one_shot", start=0.0, end=1.0, cam="cam_a")]
    save_project(ws.project, ws.path)

    ep_res = svc.render_project_video(
        ws, options=svc.VideoRenderOptions(preset_id="youtube_1080p"), ffmpeg_bin=eng.ffmpeg
    )
    ep_out = ws_dir / ep_res.output_relpath
    clip_res = svc.render_project_social_clip(
        ws,
        clip_id="live_intrashot_seg",
        start_sec=0.2,
        end_sec=0.8,
        options=svc.SocialClipRenderOptions(preset_id="social_vertical", burn_captions=False),
        ffmpeg_bin=eng.ffmpeg,
    )
    clip_out = ws_dir / clip_res.video_relpath

    for out_file, lo, hi, expected_frames in (
        (ep_out, 0.9, 1.2, 30),
        (clip_out, 0.5, 0.75, 18),
    ):
        info = json.loads(
            subprocess.check_output(
                [
                    eng.ffprobe,
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_type,nb_frames:format=duration",
                    "-of",
                    "json",
                    str(out_file),
                ],
                text=True,
                timeout=30,
            )
        )
        stream_types = {st["codec_type"] for st in info["streams"]}
        assert stream_types == {"video", "audio"}
        v_stream = next(st for st in info["streams"] if st["codec_type"] == "video")
        assert int(v_stream["nb_frames"]) == expected_frames
        dur = float(info["format"]["duration"])
        assert lo <= dur <= hi


def test_video_render_hold_and_hole_slate_slices(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ep_hold_slate"
    ws = _setup_video_ws(ws_dir, duration_sec=1.5)
    ws.project.sources[0].duration_sec = 5.0
    ws.project.sources[1].duration_sec = 0.8
    assert ws.project.sources[1].video is not None
    ws.project.sources[1].video.duration_sec = 0.8
    ws.project.timeline.clips = [
        Clip(
            id="c_a",
            source_id="audio_host",
            track_id="t1",
            source_start=0.0,
            source_end=0.4,
            timeline_start=0.0,
        ),
        Clip(
            id="c_b",
            source_id="audio_host",
            track_id="t1",
            source_start=0.6,
            source_end=0.8,
            timeline_start=0.7,
        ),
        Clip(
            id="c_c",
            source_id="audio_host",
            track_id="t1",
            source_start=2.0,
            source_end=2.6,
            timeline_start=0.9,
        ),
    ]
    save_project(ws.project, ws.path)

    plan = ve.plan_project_video_export(ws, preset_id="youtube_1080p", probe=_HW_PROBE)
    sources = vsrc.resolve_camera_sources(ws, ws_dir)
    slices = vsrc.resolve_chunk_shot_slices(
        ws.project,
        sources,
        SessionTimeline(ws.project),
        plan.chunks[0],
        plan.render_plan.entries[0],
    )
    assert [sl.source_mode for sl in slices] == ["play", "hold", "play", "slate"]
    assert slices[1].source_start_sec == pytest.approx(0.4)
    assert slices[3].source_start_sec is None
    assert sum(sl.chunk.frame_count for sl in slices) == 45

    # Cache keys separate play, hold, and slate modes even at identical timestamps
    play_key = vsrc.chunk_sync_cache_key("h" * 64, [replace(slices[0], source_mode="play")])
    hold_key = vsrc.chunk_sync_cache_key("h" * 64, [replace(slices[0], source_mode="hold")])
    slate_key = vsrc.chunk_sync_cache_key(
        "h" * 64, [replace(slices[0], source_mode="slate", source_start_sec=None)]
    )
    assert len({play_key, hold_key, slate_key}) == 3

    # Coalescing merges matching slates / matching holds, never mixed modes or drifting holds
    c0 = slices[0].chunk
    c1 = replace(c0, index=1, start_frame=1, end_frame=2, frame_count=1, start_sec=0.5, end_sec=1.0)
    assert not vsrc._slices_continuous(slices[0], replace(slices[0], source_mode="hold", chunk=c1))
    assert vsrc._slices_continuous(
        replace(slices[3], chunk=c0),
        replace(slices[3], chunk=c1),
    )
    assert vsrc._slices_continuous(
        replace(slices[1], chunk=c0, source_start_sec=0.4),
        replace(slices[1], chunk=c1, source_start_sec=0.4),
    )
    assert not vsrc._slices_continuous(
        replace(slices[1], chunk=c0, source_start_sec=0.4),
        replace(slices[1], chunk=c1, source_start_sec=0.8),
    )
    assert not vsrc._slices_continuous(
        replace(slices[0], chunk=c0, source_start_sec=0.0),
        replace(slices[0], chunk=c1, source_start_sec=None),
    )

    calls: list[list[str]] = []
    svc.render_project_video(ws, probe=_HW_PROBE, runner=_fake_runner(calls), ffmpeg_bin="ffmpeg")
    hold_fc = calls[1][calls[1].index("-filter_complex") + 1]
    assert "tpad=stop_mode=clone:stop_duration=2.0,fps=fps=30:start_time=" in hold_fc
    assert calls[3][calls[3].index("-i") + 1] == "color=c=black:s=1920x1080:r=30:d=0.600000"

    # Unsynced HoleSpan falls back to play instead of synthesizing black slate
    ws.project.timeline.cameras[0].media[0].sync = []
    save_project(ws.project, ws.path)
    unsynced_slices = vsrc.resolve_chunk_shot_slices(
        ws.project,
        sources,
        SessionTimeline(ws.project),
        plan.chunks[0],
        plan.render_plan.entries[0],
    )
    assert all(sl.source_mode == "play" for sl in unsynced_slices)


def test_real_ffmpeg_hold_and_slate_render(tmp_path: Path) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    live_probe = probe_video_encoder_tier(eng)
    if live_probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")

    ws_dir = tmp_path / "ep_live_hold_slate"
    ws = _setup_video_ws(ws_dir, duration_sec=1.5, with_video_file=False, with_master_audio=False)
    cam_a = ws_dir / "raw" / "cam_a.mp4"
    master_wav = ws_dir / "artifacts" / "mastered.wav"
    master_wav.parent.mkdir(parents=True, exist_ok=True)
    enc = live_probe.encoder or "libopenh264"

    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=320x240:r=30:d=0.8",
            "-c:v",
            enc,
            "-pix_fmt",
            "yuv420p",
            "-g",
            "15",
            str(cam_a),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1.6",
            "-ar",
            "48000",
            "-ac",
            "1",
            str(master_wav),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )

    ws.project.sources[0].duration_sec = 5.0
    ws.project.sources[1] = SourceRecording(
        id="src_cam_a",
        label="Cam A Short",
        path="raw/cam_a.mp4",
        duration_sec=0.8,
        channels=2,
        sample_rate=48_000,
        video=VideoStreamInfo(
            codec="h264", width=320, height=240, fps_num=30, fps_den=1, duration_sec=0.8
        ),
    )
    ws.project.timeline.clips = [
        Clip(
            id="c_live_1",
            source_id="audio_host",
            track_id="t1",
            source_start=0.0,
            source_end=0.3,
            timeline_start=0.0,
        ),
        Clip(
            id="c_live_2",
            source_id="audio_host",
            track_id="t1",
            source_start=0.6,
            source_end=0.8,
            timeline_start=0.5,
        ),
        Clip(
            id="c_live_3",
            source_id="audio_host",
            track_id="t1",
            source_start=2.0,
            source_end=2.5,
            timeline_start=1.0,
        ),
    ]
    save_project(ws.project, ws.path)

    live_sources = vsrc.resolve_camera_sources(ws, ws_dir)
    live_plan = ve.plan_project_video_export(ws, preset_id="youtube_1080p", probe=live_probe)
    live_slices = vsrc.resolve_chunk_shot_slices(
        ws.project,
        live_sources,
        SessionTimeline(ws.project),
        live_plan.chunks[0],
        live_plan.render_plan.entries[0],
    )
    assert [sl.source_mode for sl in live_slices] == ["play", "hold", "play", "hold", "slate"]
    assert live_slices[3].source_start_sec == pytest.approx(0.8)

    res = svc.render_project_video(
        ws, options=svc.VideoRenderOptions(preset_id="youtube_1080p"), ffmpeg_bin=eng.ffmpeg
    )
    info = json.loads(
        subprocess.check_output(
            [
                eng.ffprobe,
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,nb_frames:format=duration",
                "-of",
                "json",
                str(ws_dir / res.output_relpath),
            ],
            text=True,
            timeout=30,
        )
    )
    stream_types = {st["codec_type"] for st in info["streams"]}
    assert stream_types == {"video", "audio"}
    v_stream = next(st for st in info["streams"] if st["codec_type"] == "video")
    assert int(v_stream["nb_frames"]) == 45
    assert 1.4 <= float(info["format"]["duration"]) <= 1.65


def test_video_render_overlay_resolution_gating_and_cache_invalidation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda *_a: _HW_PROBE)
    ws_dir = tmp_path / "ep_ov_unit"
    ws = _setup_video_ws(ws_dir, duration_sec=2.0)
    broll_file = ws_dir / "raw" / "broll_clip.mp4"
    still_file = ws_dir / "raw" / "logo_still.png"
    broll_file.write_bytes(b"fake-broll-bytes-v1")
    still_file.write_bytes(b"fake-still-bytes-v1")

    ws.project.sources.extend(
        [
            SourceRecording(
                id="src_broll",
                label="B-roll",
                path="raw/broll_clip.mp4",
                duration_sec=1.5,
                video=VideoStreamInfo(
                    codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=1.5
                ),
            ),
            SourceRecording(
                id="src_still",
                label="Still PNG",
                path="raw/logo_still.png",
                duration_sec=0.0,
            ),
        ]
    )
    ws.project.timeline.program.overlays = [
        Overlay(id="lt_1", kind="lower_third", start=0.0, end=2.0, ref="host", z=5),
        Overlay(id="st_1", kind="still", start=1.2, end=1.8, ref="src_still", z=2),
        Overlay(
            id="br_1",
            kind="broll",
            start=0.2,
            end=1.4,
            ref="src_broll",
            z=1,
            framing={"16:9": FrameBox(aspect="16:9", cx=0.5, cy=0.5, zoom=1.2)},
        ),
    ]
    save_project(ws.project, ws.path)

    preset = _vp.VIDEO_EXPORT_PRESETS["youtube_1080p"]
    avail = _vp.resolve_preset_availability(preset, _HW_PROBE, fps=30)

    # 1. Resolution filters out lower_third and orders (z=1 broll) before (z=2 still)
    resolved = vov.resolve_project_render_overlays(ws, ws_dir, preset=preset, availability=avail)
    assert [r.overlay_input.overlay.overlay_id for r in resolved] == ["br_1", "st_1"]
    assert resolved[0].overlay_input.rect.width == 1920
    assert resolved[0].overlay_input.rect.height == 1080

    # Empty slice overlay preserves base hash verbatim
    assert vov.chunk_overlay_cache_key("base123", ()) == "base123"
    assert vov.overlays_for_slices(resolved, ()) == ()
    assert vov.overlays_for_range(resolved, 0.0, 0.15) == ()

    # 2. Social clip window clipping shifts broll source_start_sec while keeping still == 0.0
    win_ov = vov.resolve_project_render_overlays(
        ws, ws_dir, preset=preset, availability=avail, window=(0.5, 1.5)
    )
    assert [r.overlay_input.overlay.overlay_id for r in win_ov] == ["br_1", "st_1"]
    assert win_ov[0].overlay_input.overlay.start_sec == pytest.approx(0.5)
    assert win_ov[0].overlay_input.overlay.end_sec == pytest.approx(1.4)
    assert win_ov[0].overlay_input.overlay.content.source_start_sec == pytest.approx(0.3)
    assert win_ov[1].overlay_input.overlay.start_sec == pytest.approx(1.2)
    assert win_ov[1].overlay_input.overlay.end_sec == pytest.approx(1.5)
    assert win_ov[1].overlay_input.overlay.content.source_start_sec == pytest.approx(0.0)

    # 3. Render video wires -loop 1 still & MediaSeek broll, hits cache cleanly, invalidates on edits
    calls: list[list[str]] = []
    r1 = svc.render_project_video(
        ws, probe=_HW_PROBE, runner=_fake_runner(calls), ffmpeg_bin="ffmpeg"
    )
    assert r1.chunks_rendered == 1 and r1.cache_hits == 0 and len(calls) == 2
    assert str(broll_file.resolve()) in calls[0]
    assert "-loop" in calls[0] and str(still_file.resolve()) in calls[0]

    r2 = svc.render_project_video(
        ws, probe=_HW_PROBE, runner=_fake_runner(calls), ffmpeg_bin="ffmpeg"
    )
    assert r2.chunks_rendered == 0 and r2.cache_hits == 1 and len(calls) == 3

    # Replacing overlay bytes invalidates cache cleanly
    still_file.write_bytes(b"fake-still-bytes-modified-v2")
    r3 = svc.render_project_video(
        ws, probe=_HW_PROBE, runner=_fake_runner(calls), ffmpeg_bin="ffmpeg"
    )
    assert r3.chunks_rendered == 1 and r3.cache_hits == 0 and len(calls) == 5

    # Updating timing or framing invalidates cache AND changes FFmpeg crop= filter cleanly
    ws.project.timeline.program.overlays[2].framing = {
        "16:9": FrameBox(aspect="16:9", cx=0.3, cy=0.5, zoom=1.6)
    }
    save_project(ws.project, ws.path)
    r4 = svc.render_project_video(
        ws, probe=_HW_PROBE, runner=_fake_runner(calls), ffmpeg_bin="ffmpeg"
    )
    assert r4.chunks_rendered == 1 and r4.cache_hits == 0 and len(calls) == 7
    ov_fc = calls[5][calls[5].index("-filter_complex") + 1]
    assert "crop=1200:676:0:202,scale=1920:1080:flags=lanczos[ov1]" in ov_fc

    # Social clip render also includes active overlays cleanly with 9:16 aspect-cover crop
    clip_calls: list[list[str]] = []
    svc.render_project_social_clip(
        ws,
        clip_id="ov_social",
        start_sec=0.5,
        end_sec=1.5,
        options=svc.SocialClipRenderOptions(preset_id="social_vertical", burn_captions=False),
        probe=_HW_PROBE,
        runner=_fake_runner(clip_calls),
        ffmpeg_bin="ffmpeg",
    )
    assert len(clip_calls) == 2  # chunk + mux
    assert str(broll_file.resolve()) in clip_calls[0]
    assert str(still_file.resolve()) in clip_calls[0]
    assert (
        "crop=608:1080:656:0,scale=1080:1920:flags=lanczos[ov1]"
        in clip_calls[0][clip_calls[0].index("-filter_complex") + 1]
    )

    # 4. Containment & missing-media failure modes fail closed with CodedValueError
    ws.project.timeline.program.overlays = [
        Overlay(id="bad_ref", kind="broll", start=0.0, end=0.5, ref="missing_src", z=0)
    ]
    with pytest.raises(CodedValueError) as err_missing_src:
        vov.resolve_project_render_overlays(ws, ws_dir, preset=preset, availability=avail)
    assert err_missing_src.value.code == "missing_media"

    ws.project.sources.append(SourceRecording(id="dir_src", path="raw"))
    ws.project.timeline.program.overlays = [
        Overlay(id="dir_ov", kind="still", start=0.0, end=0.5, ref="dir_src", z=0)
    ]
    with pytest.raises(CodedValueError) as err_dir:
        vov.resolve_project_render_overlays(ws, ws_dir, preset=preset, availability=avail)
    assert err_dir.value.code == "invalid_path"

    ws.project.sources.append(SourceRecording(id="absent_src", path="raw/absent_file.mp4"))
    ws.project.timeline.program.overlays = [
        Overlay(id="absent_ov", kind="broll", start=0.0, end=0.5, ref="absent_src", z=0)
    ]
    with pytest.raises(CodedValueError) as err_absent:
        vov.resolve_project_render_overlays(ws, ws_dir, preset=preset, availability=avail)
    assert err_absent.value.code == "missing_media"

    ws.project.sources.append(SourceRecording(id="esc_src", path="../../etc/passwd"))
    ws.project.timeline.program.overlays = [
        Overlay(id="esc_ov", kind="broll", start=0.0, end=0.5, ref="esc_src", z=0)
    ]
    with pytest.raises(CodedValueError) as err_esc:
        vov.resolve_project_render_overlays(ws, ws_dir, preset=preset, availability=avail)
    assert err_esc.value.code == "invalid_path"


def test_real_ffmpeg_project_broll_and_still_overlays(tmp_path: Path) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    live_probe = probe_video_encoder_tier(eng)
    if live_probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")

    ws_dir = tmp_path / "ep_live_overlays"
    ws = _setup_video_ws(ws_dir, duration_sec=1.0, with_video_file=False, with_master_audio=False)
    cam_a = ws_dir / "raw" / "cam_a.mp4"
    broll_mp4 = ws_dir / "raw" / "broll_red.mp4"
    still_png = ws_dir / "raw" / "still_green.png"
    master_wav = ws_dir / "artifacts" / "mastered.wav"
    master_wav.parent.mkdir(parents=True, exist_ok=True)
    enc = live_probe.encoder or "libopenh264"

    for out_p, color in ((cam_a, "blue"), (broll_mp4, "red")):
        subprocess.run(
            [
                eng.ffmpeg,
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:s=320x240:r=30:d=1.0",
                "-c:v",
                enc,
                "-pix_fmt",
                "yuv420p",
                "-g",
                "15",
                str(out_p),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=green:s=160x120:d=1",
            "-frames:v",
            "1",
            str(still_png),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1.1",
            "-ar",
            "48000",
            "-ac",
            "1",
            str(master_wav),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )

    ws.project.sources[1] = SourceRecording(
        id="src_cam_a",
        label="Cam A",
        path="raw/cam_a.mp4",
        duration_sec=1.0,
        channels=2,
        sample_rate=48_000,
        video=VideoStreamInfo(
            codec="h264", width=320, height=240, fps_num=30, fps_den=1, duration_sec=1.0
        ),
    )
    ws.project.sources.extend(
        [
            SourceRecording(
                id="src_broll",
                label="B-roll Red",
                path="raw/broll_red.mp4",
                duration_sec=1.0,
                channels=2,
                sample_rate=48_000,
                video=VideoStreamInfo(
                    codec="h264", width=320, height=240, fps_num=30, fps_den=1, duration_sec=1.0
                ),
            ),
            SourceRecording(id="src_still", label="Green Still", path="raw/still_green.png"),
        ]
    )
    ws.project.timeline.program.overlays = [
        Overlay(
            id="ov_broll",
            kind="broll",
            start=0.2,
            end=0.5,
            ref="src_broll",
            z=1,
            framing={"16:9": FrameBox(aspect="16:9", cx=0.3, cy=0.5, zoom=1.5)},
        ),
        Overlay(id="ov_still", kind="still", start=0.6, end=0.9, ref="src_still", z=2),
    ]
    save_project(ws.project, ws.path)

    ep_res = svc.render_project_video(
        ws, options=svc.VideoRenderOptions(preset_id="youtube_1080p"), ffmpeg_bin=eng.ffmpeg
    )
    ep_out = ws_dir / ep_res.output_relpath
    clip_res = svc.render_project_social_clip(
        ws,
        clip_id="live_ov_clip",
        start_sec=0.2,
        end_sec=0.8,
        options=svc.SocialClipRenderOptions(preset_id="social_vertical", burn_captions=False),
        ffmpeg_bin=eng.ffmpeg,
    )
    clip_out = ws_dir / clip_res.video_relpath

    for out_file, lo, hi, expected_frames in (
        (ep_out, 0.9, 1.2, 30),
        (clip_out, 0.5, 0.75, 18),
    ):
        info = json.loads(
            subprocess.check_output(
                [
                    eng.ffprobe,
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_type,nb_frames:format=duration",
                    "-of",
                    "json",
                    str(out_file),
                ],
                text=True,
                timeout=30,
            )
        )
        assert {st["codec_type"] for st in info["streams"]} == {"video", "audio"}
        v_stream = next(st for st in info["streams"] if st["codec_type"] == "video")
        assert int(v_stream["nb_frames"]) == expected_frames
        assert lo <= float(info["format"]["duration"]) <= hi

    def _center_rgb(video_path: Path, at_sec: float, w: int, h: int) -> tuple[int, int, int]:
        raw = subprocess.check_output(
            [
                eng.ffmpeg,
                "-v",
                "error",
                "-ss",
                f"{at_sec:.3f}",
                "-i",
                str(video_path),
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ],
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
        idx = ((h // 2) * w + (w // 2)) * 3
        return raw[idx], raw[idx + 1], raw[idx + 2]

    r_base, g_base, b_base = _center_rgb(ep_out, 0.05, 1920, 1080)
    r_broll, g_broll, b_broll = _center_rgb(ep_out, 0.35, 1920, 1080)
    r_still, g_still, b_still = _center_rgb(ep_out, 0.75, 1920, 1080)
    assert b_base > 200 and r_base < 30 and g_base < 30
    assert r_broll > 200 and b_broll < 30 and g_broll < 30
    assert g_still > 100 and r_still < 30 and b_still < 30

    # Re-rendering unchanged overlays hits chunk cache, then updating PNG invalidates cache
    re_res = svc.render_project_video(
        ws, options=svc.VideoRenderOptions(preset_id="youtube_1080p"), ffmpeg_bin=eng.ffmpeg
    )
    assert re_res.chunks_rendered == 0 and re_res.cache_hits == 1
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=yellow:s=160x120:d=1",
            "-frames:v",
            "1",
            str(still_png),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    mod_res = svc.render_project_video(
        ws, options=svc.VideoRenderOptions(preset_id="youtube_1080p"), ffmpeg_bin=eng.ffmpeg
    )
    assert mod_res.chunks_rendered == 1 and mod_res.cache_hits == 0


def test_video_render_multicam_shot_also_split_grid_and_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda *_a: _HW_PROBE)
    ws_dir = tmp_path / "ep_multicam_unit"
    ws = _setup_video_ws(ws_dir, duration_sec=2.0)
    cam_b_path = ws_dir / "raw" / "cam_b.mp4"
    cam_c_path = ws_dir / "raw" / "cam_c.mp4"
    cam_b_path.write_bytes(b"fake-cam-b")
    cam_c_path.write_bytes(b"fake-cam-c")
    ws.project.sources.extend(
        [
            SourceRecording(
                id="src_cam_b",
                label="Cam B",
                path="raw/cam_b.mp4",
                duration_sec=1.0,
                video=VideoStreamInfo(
                    codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=1.0
                ),
            ),
            SourceRecording(
                id="src_cam_c",
                label="Cam C",
                path="raw/cam_c.mp4",
                duration_sec=2.0,
                video=VideoStreamInfo(
                    codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=2.0
                ),
            ),
        ]
    )
    ws.project.timeline.cameras.extend(
        [
            Camera(
                id="cam_b",
                label="Cam B",
                follows_track_id="t1",
                media=[
                    CameraMedia(
                        id="mc_b",
                        source_id="src_cam_b",
                        sync=[
                            CameraSync(
                                id="sb",
                                lead_source_id="audio_host",
                                offset_sec=0.0,
                                method="timecode",
                                confidence=5.0,
                                confirmed=True,
                            )
                        ],
                    )
                ],
            ),
            Camera(
                id="cam_c",
                label="Cam C",
                follows_track_id="t1",
                media=[
                    CameraMedia(
                        id="mc_c",
                        source_id="src_cam_c",
                        sync=[
                            CameraSync(
                                id="sc",
                                lead_source_id="audio_host",
                                offset_sec=0.0,
                                method="timecode",
                                confidence=5.0,
                                confirmed=True,
                            )
                        ],
                    )
                ],
            ),
        ]
    )
    # Shot 1: [0, 1] single camera (also repeats cam_a -> deduped to 1-up!),
    # Shot 2: [1, 2] 3-up with cam_b past EOF -> cam_b falls to slate while cam_a & cam_c play!
    ws.project.timeline.program.shots = [
        Shot(id="sh_s1", start=0.0, end=1.0, cam="cam_a", also=["cam_a"]),
        Shot(id="sh_s2", start=1.0, end=2.0, cam="cam_a", also=["cam_b", "cam_c", "cam_b"]),
    ]
    save_project(ws.project, ws.path)

    plan = ve.plan_project_video_export(ws, preset_id="youtube_1080p", probe=_HW_PROBE)
    sources = vsrc.resolve_camera_sources(ws, ws_dir)
    slices = vsrc.resolve_chunk_shot_slices(
        ws.project,
        sources,
        SessionTimeline(ws.project),
        plan.chunks[0],
        plan.render_plan.entries[0],
    )
    assert len(slices) == 2
    assert slices[0].tiles == ()
    assert [t.camera_id for t in slices[1].tiles] == ["cam_a", "cam_b", "cam_c"]
    assert [t.source_mode for t in slices[1].tiles] == ["play", "slate", "play"]
    assert sum(sl.chunk.frame_count for sl in slices) == 60

    calls: list[list[str]] = []
    res = svc.render_project_video(
        ws, probe=_HW_PROBE, runner=_fake_runner(calls), ffmpeg_bin="ffmpeg"
    )
    assert res.chunks_rendered == 1
    assert (
        "[comp2][tile3]overlay=x=960:y=540:shortest=0[comp3]"
        in (calls[1][calls[1].index("-filter_complex") + 1])
    )

    # Social clip on portrait preset renders 2-up stacked layout cleanly
    ws.project.timeline.program.shots[1].also = ["cam_c"]
    save_project(ws.project, ws.path)
    social_calls: list[list[str]] = []
    svc.render_project_social_clip(
        ws,
        clip_id="multicam_vert",
        start_sec=1.0,
        end_sec=2.0,
        options=svc.SocialClipRenderOptions(preset_id="social_vertical", burn_captions=False),
        probe=_HW_PROBE,
        runner=_fake_runner(social_calls),
        ffmpeg_bin="ffmpeg",
    )
    assert (
        "overlay=x=0:y=960:shortest=0[comp2]"
        in (social_calls[0][social_calls[0].index("-filter_complex") + 1])
    )

    # Mid-shot co-camera EOF splits cleanly inside Shot.also, coalesces continuous tiles, and caps at 4 cameras
    ws.project.sources[2] = SourceRecording(
        id="src_cam_b",
        label="Cam B",
        path="raw/cam_b.mp4",
        duration_sec=1.5,
        video=VideoStreamInfo(
            codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=1.5
        ),
    )
    ws.project.timeline.program.shots = [
        Shot(
            id="sh_mid",
            start=0.0,
            end=2.0,
            cam="cam_a",
            also=["cam_b", "cam_c", "cam_b"],
        )
    ]
    save_project(ws.project, ws.path)
    mid_plan = ve.plan_project_video_export(ws, preset_id="youtube_1080p", probe=_HW_PROBE)
    mid_slices = vsrc.resolve_chunk_shot_slices(
        ws.project,
        sources,
        SessionTimeline(ws.project),
        mid_plan.chunks[0],
        mid_plan.render_plan.entries[0],
    )
    assert len(mid_slices) == 2
    assert len(mid_slices[0].tiles) == 3
    assert [t.source_mode for t in mid_slices[0].tiles] == ["play", "play", "play"]
    assert [t.source_mode for t in mid_slices[1].tiles] == ["play", "slate", "play"]

    # Window splitting by Shot.also + cap at 9 unique cameras + coalescing continuity
    ws.project.timeline.program.shots = [
        Shot(id="sh_a", start=0.0, end=1.0, cam="cam_a", also=[]),
        Shot(
            id="sh_b",
            start=1.0,
            end=2.0,
            cam="cam_a",
            also=[f"cam_{c}" for c in "bcdefghij"],
        ),
    ]
    split_win = vsrc._split_windows_by_shot_also(ws.project, [("cam_a", None, 0.0, 2.0)])
    assert split_win == [
        (("cam_a",), None, 0.0, 1.0),
        (tuple(f"cam_{c}" for c in "abcdefghi"), None, 1.0, 2.0),
    ]
    t_base = mid_slices[0].tiles
    c_a = mid_slices[0].chunk
    c_b = replace(
        c_a,
        index=1,
        start_frame=c_a.end_frame,
        end_frame=c_a.end_frame + 15,
        frame_count=15,
        start_sec=c_a.end_sec,
        end_sec=c_a.end_sec + 0.5,
        duration_sec=0.5,
    )
    cont_tiles = tuple(
        replace(t, source_start_sec=(t.source_start_sec or 0.0) + c_a.duration_sec) for t in t_base
    )
    assert vsrc._slices_continuous(
        replace(mid_slices[0], chunk=c_a), replace(mid_slices[0], chunk=c_b, tiles=cont_tiles)
    )
    assert not vsrc._slices_continuous(mid_slices[0], replace(mid_slices[0], tiles=()))
    assert not vsrc._slices_continuous(mid_slices[0], mid_slices[1])
    assert vsrc._tile_continuous(
        replace(t_base[1], source_mode="slate", source_start_sec=None),
        replace(t_base[1], source_mode="slate", source_start_sec=None),
        0.5,
    )
    assert vsrc._tile_continuous(
        replace(t_base[0], source_mode="hold", source_start_sec=0.4),
        replace(t_base[0], source_mode="hold", source_start_sec=0.4),
        0.5,
    )

    # Unknown / blank camera IDs in Shot.also never clone cam_a; unknown yields slate & blank collapses cleanly
    ws.project.timeline.program.shots = [
        Shot(id="sh_blank", start=0.0, end=1.0, cam="cam_a", also=["  ", "cam_a"]),
        Shot(id="sh_unknown", start=1.0, end=2.0, cam="cam_a", also=["missing_cam"]),
    ]
    save_project(ws.project, ws.path)
    unk_plan = ve.plan_project_video_export(ws, preset_id="youtube_1080p", probe=_HW_PROBE)
    unk_slices = vsrc.resolve_chunk_shot_slices(
        ws.project,
        sources,
        SessionTimeline(ws.project),
        unk_plan.chunks[0],
        unk_plan.render_plan.entries[0],
    )
    assert len(unk_slices) == 2
    assert unk_slices[0].tiles == ()
    assert [t.camera_id for t in unk_slices[1].tiles] == ["cam_a", "missing_cam"]
    assert [t.source_mode for t in unk_slices[1].tiles] == ["play", "slate"]
    assert unk_slices[1].tiles[1].src_file is None
    with pytest.raises(CodedValueError) as err_empty:
        vsrc.resolve_chunk_shot_slices(
            ws.project,
            {},
            SessionTimeline(ws.project),
            unk_plan.chunks[0],
            unk_plan.render_plan.entries[0],
        )
    assert err_empty.value.code == "missing_media"


def test_real_ffmpeg_2up_split_screen_shot_also(tmp_path: Path) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    live_probe = probe_video_encoder_tier(eng)
    if live_probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")

    ws_dir = tmp_path / "ep_live_2up"
    ws = _setup_video_ws(ws_dir, duration_sec=1.0, with_video_file=False, with_master_audio=False)
    cam_a = ws_dir / "raw" / "cam_a.mp4"
    cam_b = ws_dir / "raw" / "cam_b.mp4"
    master_wav = ws_dir / "artifacts" / "mastered.wav"
    master_wav.parent.mkdir(parents=True, exist_ok=True)
    enc = live_probe.encoder or "libopenh264"

    for out_p, color in ((cam_a, "red"), (cam_b, "blue")):
        subprocess.run(
            [
                eng.ffmpeg,
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:s=320x240:r=30:d=1.0",
                "-c:v",
                enc,
                "-pix_fmt",
                "yuv420p",
                "-g",
                "15",
                str(out_p),
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1.1",
            "-ar",
            "48000",
            "-ac",
            "1",
            str(master_wav),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )

    ws.project.sources[1] = SourceRecording(
        id="src_cam_a",
        label="Cam A Red",
        path="raw/cam_a.mp4",
        duration_sec=1.0,
        channels=2,
        sample_rate=48_000,
        video=VideoStreamInfo(
            codec="h264", width=320, height=240, fps_num=30, fps_den=1, duration_sec=1.0
        ),
    )
    ws.project.sources.append(
        SourceRecording(
            id="src_cam_b",
            label="Cam B Blue",
            path="raw/cam_b.mp4",
            duration_sec=1.0,
            channels=2,
            sample_rate=48_000,
            video=VideoStreamInfo(
                codec="h264", width=320, height=240, fps_num=30, fps_den=1, duration_sec=1.0
            ),
        )
    )
    ws.project.timeline.cameras.append(
        Camera(
            id="cam_b",
            label="Cam B",
            follows_track_id="t1",
            media=[
                CameraMedia(
                    id="live_mc_b",
                    source_id="src_cam_b",
                    sync=[
                        CameraSync(
                            id="live_sb",
                            lead_source_id="audio_host",
                            offset_sec=0.0,
                            method="timecode",
                            confidence=5.0,
                            confirmed=True,
                        )
                    ],
                )
            ],
        )
    )
    ws.project.timeline.program.shots = [
        Shot(id="sh_live_2up", start=0.0, end=1.0, cam="cam_a", also=["cam_b"])
    ]
    save_project(ws.project, ws.path)

    res = svc.render_project_video(
        ws, options=svc.VideoRenderOptions(preset_id="youtube_1080p"), ffmpeg_bin=eng.ffmpeg
    )
    out_mp4 = ws_dir / res.output_relpath
    info = json.loads(
        subprocess.check_output(
            [
                eng.ffprobe,
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type,width,height,nb_frames:format=duration",
                "-of",
                "json",
                str(out_mp4),
            ],
            text=True,
            timeout=30,
        )
    )
    assert {st["codec_type"] for st in info["streams"]} == {"video", "audio"}
    v_stream = next(st for st in info["streams"] if st["codec_type"] == "video")
    assert (v_stream["width"], v_stream["height"], int(v_stream["nb_frames"])) == (1920, 1080, 30)
    assert 0.9 <= float(info["format"]["duration"]) <= 1.2

    raw_rgb = subprocess.check_output(
        [
            eng.ffmpeg,
            "-v",
            "error",
            "-ss",
            "0.5",
            "-i",
            str(out_mp4),
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        stderr=subprocess.DEVNULL,
        timeout=30,
    )
    left_idx = (540 * 1920 + 480) * 3
    right_idx = (540 * 1920 + 1440) * 3
    rl, gl, bl = raw_rgb[left_idx : left_idx + 3]
    rr, gr, br = raw_rgb[right_idx : right_idx + 3]
    assert rl > 200 and gl < 30 and bl < 30
    assert br > 200 and rr < 30 and gr < 30

    # Removing Shot.also invalidates chunk cache cleanly and switches back to full-frame red
    ws.project.timeline.program.shots[0].also = []
    save_project(ws.project, ws.path)
    single_res = svc.render_project_video(
        ws, options=svc.VideoRenderOptions(preset_id="youtube_1080p"), ffmpeg_bin=eng.ffmpeg
    )
    assert single_res.chunks_rendered == 1 and single_res.cache_hits == 0


def test_video_render_lower_third_ass_overlays_and_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.engines.video_overlays import BrandTemplate

    monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda *_a: _HW_PROBE)
    monkeypatch.setattr(svc, "probe_video_encoder_tier", lambda *_a: _HW_PROBE)

    assert vcap.hex_to_ass_color("#1D4ED8") == "&H00D84E1D"
    assert vcap.hex_to_ass_color("#0F172AE6", opacity=0.9) == "&H192A170F"
    assert vcap.hex_to_ass_color("#11223380") == "&H7F332211"
    for bad_hex in ("1D4ED8", "#12345", 123):
        with pytest.raises(CodedValueError):
            vcap.hex_to_ass_color(bad_hex)  # type: ignore[arg-type]
    for bad_op in (True, float("nan"), "1"):
        with pytest.raises(CodedValueError):
            vcap.hex_to_ass_color("#FFFFFF", opacity=bad_op)  # type: ignore[arg-type]

    ws_dir = tmp_path / "ep_lower_third"
    ws = _setup_video_ws(ws_dir, duration_sec=2.0)
    ws.project.timeline.tracks = [
        Track(id="t_host", label="Host", speaker=r"Alice {\pos(0,0)}\N\nBob"),
        Track(id="t_guest", label="Guest", speaker="Dr. Priya Patel, PhD"),
    ]
    ws.project.timeline.program.overlays = [
        Overlay(id="lt_second", kind="lower_third", start=0.5, end=1.8, ref="t_guest", z=2),
        Overlay(
            id="lt_first",
            kind="lower_third",
            start=0.2,
            end=1.4,
            ref="t_host",
            z=1,
            framing={"16:9": FrameBox(aspect="16:9", cx=0.0, cy=1.0, zoom=1.0)},
        ),
        Overlay(
            id="lt_unmatched", kind="lower_third", start=1.5, end=2.0, ref="host_fallback", z=0
        ),
    ]
    save_project(ws.project, ws.path)

    preset_169 = _vp.VIDEO_EXPORT_PRESETS["youtube_1080p"]
    avail_169 = _vp.resolve_preset_availability(preset_169, _HW_PROBE, fps=30)
    lts_169 = vcap.resolve_project_lower_thirds(ws, preset=preset_169, availability=avail_169)
    assert [lt.overlay_id for lt in lts_169] == ["lt_unmatched", "lt_first", "lt_second"]
    # ASS injection tokens sanitized safely
    assert "{" not in lts_169[1].display_text and "}" not in lts_169[1].display_text
    assert "\n" not in lts_169[1].display_text and "\r" not in lts_169[1].display_text
    assert "\\N" not in lts_169[1].display_text
    assert lts_169[0].display_text == "host_fallback"
    # Framing clamps strictly within safe area
    assert lts_169[1].pos_x is not None and lts_169[1].pos_x > 0
    assert lts_169[1].pos_y is not None and lts_169[1].pos_y < 1080

    # Safe zones across 9:16 & 1:1 preserve aspect margins
    for pid, expected_ml in (("social_vertical", 108), ("social_square", 86)):
        pr = _vp.VIDEO_EXPORT_PRESETS[pid]
        av = _vp.resolve_preset_availability(pr, _HW_PROBE, fps=30)
        lts_p = vcap.resolve_project_lower_thirds(ws, preset=pr, availability=av, window=(0.4, 1.6))
        lt_guest = next(lt for lt in lts_p if lt.overlay_id == "lt_second")
        assert lt_guest.margin_l == expected_ml
        assert lt_guest.start_sec == pytest.approx(0.5)
        assert lt_guest.end_sec == pytest.approx(1.6)

    # Multi-slice chunk fade behavior: fade-in on start slice only, fade-out on end slice only
    c0 = _vp.ExportChunk(0, 0, 24, 24, 0.0, 0.8, 0.8, "a" * 64)
    c1 = _vp.ExportChunk(1, 24, 60, 36, 0.8, 2.0, 1.2, "a" * 64)
    ass0 = vcap.build_chunk_ass_text(
        None, (lts_169[1],), BrandTemplate(), c0, geometry=(1920, 1080, "16:9")
    )
    ass1 = vcap.build_chunk_ass_text(
        None, (lts_169[1],), BrandTemplate(), c1, geometry=(1920, 1080, "16:9")
    )
    assert ass0 is not None and "\\fad(250,0)" in ass0
    assert ass1 is not None and "\\fad(0,250)" in ass1
    assert (
        vcap.build_chunk_ass_text(None, (), BrandTemplate(), c0, geometry=(1920, 1080, "16:9"))
        is None
    )

    # Render episode captures real .ass with LowerThird style + fades + cleans up temp .ass file
    captured_ass: list[str] = []

    def _capture_runner(argv: Sequence[str]) -> None:
        if "-filter_complex" in argv:
            fc = argv[argv.index("-filter_complex") + 1]
            if "ass=filename=" in fc:
                raw_p = fc.split("ass=filename=", 1)[1].split("[", 1)[0]
                unescaped = raw_p.replace("\\:", ":").replace("\\'", "'").replace("\\\\", "\\")
                captured_ass.append(Path(unescaped).read_text(encoding="utf-8"))
        Path(argv[-1]).write_bytes(b"rendered-bytes")

    custom_tpl = BrandTemplate(
        font_family="Space Grotesk, Sans",
        primary_color="#EF4444",
        secondary_color="#111827",
        text_color="#F9FAFB",
        background_color="#1E293B",
        background_opacity=0.85,
    )
    r1 = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(brand_template=custom_tpl),
        probe=_HW_PROBE,
        runner=_capture_runner,
        ffmpeg_bin="ffmpeg",
    )
    assert r1.chunks_rendered == 1 and r1.cache_hits == 0
    assert len(captured_ass) == 1
    assert "Style: LowerThird,Space Grotesk Sans," in captured_ass[0]
    assert (
        "&H00FAFAF9" in captured_ass[0]
        or "&H00F9FAF9" in captured_ass[0]
        or "&H00FBFAF9" in captured_ass[0]
    )
    assert not list((ws_dir / "cache" / "video_chunks").glob(".captions-*.ass"))

    # Second run hits cache, then renaming speaker OR changing BrandTemplate invalidates cache
    assert vcap.chunk_lower_third_cache_key("base123", ()) == "base123"
    r2 = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(brand_template=custom_tpl),
        probe=_HW_PROBE,
        runner=_capture_runner,
        ffmpeg_bin="ffmpeg",
    )
    assert r2.cache_hits == 1 and r2.chunks_rendered == 0

    ws.project.timeline.tracks[1].speaker = "Dr. Priya Patel Renamed"
    save_project(ws.project, ws.path)
    r3 = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(brand_template=custom_tpl),
        probe=_HW_PROBE,
        runner=_capture_runner,
        ffmpeg_bin="ffmpeg",
    )
    assert r3.chunks_rendered == 1 and r3.cache_hits == 0

    alt_tpl = replace(custom_tpl, background_opacity=0.4)
    r4 = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(brand_template=alt_tpl),
        probe=_HW_PROBE,
        runner=_capture_runner,
        ffmpeg_bin="ffmpeg",
    )
    assert r4.chunks_rendered == 1 and r4.cache_hits == 0

    # Social clip with burn_captions=False STILL burns lower thirds cleanly,
    # and burn_captions=True merges [V4+ Styles] LowerThird + [Events] Layer 1 above caption Layer 0
    ws.project.transcript_data.per_track[0].words = [
        TranscriptWord(text="Hello", start=0.5, end=0.9),
        TranscriptWord(text="world", start=0.95, end=1.3),
    ]
    ws.project.timeline.program.captions.enabled = True
    save_project(ws.project, ws.path)

    for burn_flag in (False, True):
        captured_ass.clear()
        clip_res = svc.render_project_social_clip(
            ws,
            clip_id=f"lt_clip_{int(burn_flag)}",
            start_sec=0.4,
            end_sec=1.6,
            options=svc.SocialClipRenderOptions(
                preset_id="social_vertical",
                burn_captions=burn_flag,
                brand_template=custom_tpl,
            ),
            probe=_HW_PROBE,
            runner=_capture_runner,
            ffmpeg_bin="ffmpeg",
        )
        assert clip_res.captions_burned_in is burn_flag
        assert len(captured_ass) == 1
        assert "Style: LowerThird," in captured_ass[0]
        assert "Dr. Priya Patel Renamed" in captured_ass[0]
        if burn_flag:
            assert "Style: Default," in captured_ass[0]
            assert "Dialogue: 0," in captured_ass[0]
            assert "Dialogue: 2," in captured_ass[0] or "Dialogue: 3," in captured_ass[0]
        else:
            assert "Dialogue: 0," not in captured_ass[0]

    bad_tpl: object = "not-a-brand-template"
    with pytest.raises(CodedValueError):
        svc.render_project_video(
            ws,
            options=svc.VideoRenderOptions(brand_template=bad_tpl),  # type: ignore[arg-type]
            probe=_HW_PROBE,
            runner=_capture_runner,
            ffmpeg_bin="ffmpeg",
        )


def test_real_ffmpeg_lower_third_ass_render(tmp_path: Path) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    live_probe = probe_video_encoder_tier(eng)
    if live_probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")
    filters_out = subprocess.check_output(
        [eng.ffmpeg, "-filters"], text=True, stderr=subprocess.STDOUT, timeout=15
    )
    if " ass " not in filters_out:
        pytest.skip("FFmpeg binary lacks libass 'ass' filter in this environment")

    ws_dir = tmp_path / "ep_live_lt"
    ws = _setup_video_ws(ws_dir, duration_sec=1.0, with_video_file=False, with_master_audio=False)
    cam_a = ws_dir / "raw" / "cam_a.mp4"
    master_wav = ws_dir / "artifacts" / "mastered.wav"
    master_wav.parent.mkdir(parents=True, exist_ok=True)
    enc = live_probe.encoder or "libopenh264"
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=navy:s=320x240:r=30:d=1.0",
            "-c:v",
            enc,
            "-pix_fmt",
            "yuv420p",
            "-g",
            "15",
            str(cam_a),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1.1",
            "-ar",
            "48000",
            "-ac",
            "1",
            str(master_wav),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    ws.project.sources[1] = SourceRecording(
        id="src_cam_a",
        label="Cam A",
        path="raw/cam_a.mp4",
        duration_sec=1.0,
        channels=2,
        sample_rate=48_000,
        video=VideoStreamInfo(
            codec="h264", width=320, height=240, fps_num=30, fps_den=1, duration_sec=1.0
        ),
    )
    ws.project.timeline.tracks = [Track(id="t_host", label="Host", speaker="Ada Lovelace")]
    ws.project.timeline.program.overlays = [
        Overlay(id="lt_live", kind="lower_third", start=0.0, end=1.0, ref="t_host", z=1)
    ]
    save_project(ws.project, ws.path)
    res = svc.render_project_video(
        ws, options=svc.VideoRenderOptions(preset_id="youtube_1080p"), ffmpeg_bin=eng.ffmpeg
    )
    assert res.bytes_written > 0 and res.chunks_rendered == 1


def _webp_vp8(
    w: int, h: int, *, keyframe: bool = True, start_code: bytes = b"\x9d\x01\x2a"
) -> bytes:
    tag = (0 if keyframe else 1).to_bytes(3, "little")
    payload = tag + start_code + struct.pack("<HH", w & 0x3FFF, h & 0x3FFF)
    return (
        b"RIFF"
        + struct.pack("<I", 12 + len(payload))
        + b"WEBP"
        + b"VP8 "
        + struct.pack("<I", len(payload))
        + payload
    )


def _webp_vp8l(w: int, h: int, *, sig: int = 0x2F) -> bytes:
    bits = ((w - 1) & 0x3FFF) | (((h - 1) & 0x3FFF) << 14)
    payload = bytes([sig]) + struct.pack("<I", bits)
    return (
        b"RIFF"
        + struct.pack("<I", 12 + len(payload))
        + b"WEBP"
        + b"VP8L"
        + struct.pack("<I", len(payload))
        + payload
    )


def _webp_vp8x(w: int, h: int) -> bytes:
    payload = b"\x10\x00\x00\x00" + (w - 1).to_bytes(3, "little") + (h - 1).to_bytes(3, "little")
    return (
        b"RIFF"
        + struct.pack("<I", 12 + len(payload))
        + b"WEBP"
        + b"VP8X"
        + struct.pack("<I", len(payload))
        + payload
    )


def test_webp_header_probing_and_cross_aspect_still_crop(tmp_path: Path) -> None:
    vp8_p = tmp_path / "lossy.webp"
    vp8l_p = tmp_path / "lossless.webp"
    vp8x_p = tmp_path / "extended.webp"
    vp8_p.write_bytes(_webp_vp8(1920, 1080))
    vp8l_p.write_bytes(_webp_vp8l(1280, 720))
    vp8x_p.write_bytes(_webp_vp8x(3840, 2160))

    assert vov._probe_image_dimensions(vp8_p) == (1920, 1080)
    assert vov._probe_image_dimensions(vp8l_p) == (1280, 720)
    assert vov._probe_image_dimensions(vp8x_p) == (3840, 2160)

    bad_headers = [
        b"RIFF\x10\x00\x00\x00WEBPVP8 ",
        _webp_vp8(1920, 1080)[:24],
        _webp_vp8(1920, 1080, keyframe=False),
        _webp_vp8(1920, 1080, start_code=b"\x00\x01\x2a"),
        _webp_vp8(0, 1080),
        _webp_vp8(1920, 0),
        _webp_vp8l(1280, 720, sig=0x2E),
        b"RIFF"
        + struct.pack("<I", 8)
        + b"WEBP"
        + b"VP8L"
        + struct.pack("<I", 5)
        + b"\x2f\x00\x00\x00\x00",
        b"RIFF" + struct.pack("<I", 12) + b"WEBP" + b"ANIM" + struct.pack("<I", 2) + b"\x00\x00",
    ]
    for i, blob in enumerate(bad_headers):
        bad_p = tmp_path / f"bad_{i}.webp"
        bad_p.write_bytes(blob)
        assert vov._probe_image_dimensions(bad_p) is None, i

    ws_dir = tmp_path / "ep_webp_overlay"
    ws = _setup_video_ws(ws_dir, duration_sec=2.0, with_video_file=False, with_master_audio=False)
    ov_dir = ws_dir / "overlays"
    ov_dir.mkdir(parents=True, exist_ok=True)
    ov_file = ov_dir / "slide.webp"
    ov_file.write_bytes(_webp_vp8(1920, 1080))
    ws.project.sources.append(
        SourceRecording(id="src_webp", label="Slide WebP", path="overlays/slide.webp")
    )
    ws.project.timeline.program.overlays = [
        Overlay(id="ov_w1", kind="still", start=0.0, end=2.0, ref="src_webp", z=1),
        Overlay(
            id="ov_w2",
            kind="still",
            start=0.0,
            end=2.0,
            ref="src_webp",
            z=2,
            framing={"9:16": FrameBox(aspect="9:16", cx=0.5, cy=0.5, zoom=1.5)},
        ),
    ]
    save_project(ws.project, ws.path)
    preset_vert = _vp.VIDEO_EXPORT_PRESETS["social_vertical"]
    avail = _vp.resolve_preset_availability(preset_vert, _HW_PROBE)
    resolved = vov.resolve_project_render_overlays(
        ws, ws_dir, preset=preset_vert, availability=avail, window=(0.0, 2.0)
    )
    assert len(resolved) == 2
    crop_cover = resolved[0].overlay_input.crop
    crop_zoom = resolved[1].overlay_input.crop
    assert crop_cover is not None and crop_cover.width == 608 and crop_cover.height == 1080
    assert crop_zoom is not None and crop_zoom.width == 404 and crop_zoom.height == 720


def test_composite_tile_framing_default_shot_framing_cache_and_rotated_dims(
    tmp_path: Path,
) -> None:
    ws_dir = tmp_path / "ep_comp_framing"
    ws = _setup_video_ws(ws_dir, duration_sec=2.0, with_video_file=False, with_master_audio=False)
    for cname in ("cam_a", "cam_b", "cam_c", "cam_d"):
        (ws_dir / "raw" / f"{cname}.mp4").write_bytes(b"fake")
    ws.project.sources.extend(
        [
            SourceRecording(
                id="src_cam_b",
                path="raw/cam_b.mp4",
                duration_sec=2.0,
                video=VideoStreamInfo(
                    codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=2.0
                ),
            ),
            SourceRecording(
                id="src_cam_c",
                path="raw/cam_c.mp4",
                duration_sec=2.0,
                video=VideoStreamInfo(
                    codec="h264",
                    width=1920,
                    height=1080,
                    rotation=90,
                    fps_num=30,
                    fps_den=1,
                    duration_sec=2.0,
                ),
            ),
            SourceRecording(
                id="src_cam_d",
                path="raw/cam_d.mp4",
                duration_sec=2.0,
                video=VideoStreamInfo(
                    codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=2.0
                ),
            ),
        ]
    )
    ws.project.timeline.tracks.extend(
        [
            Track(id="t_b", label="B"),
            Track(id="t_c", label="C"),
            Track(id="t_d", label="D"),
        ]
    )
    ws.project.timeline.clips.extend(
        [
            Clip(id="c_b", track_id="t_b", source_start=0.0, source_end=2.0, timeline_start=0.0),
        ]
    )
    ws.project.timeline.cameras[0].framing_default = FrameBox(
        aspect="16:9", cx=0.9, cy=0.5, zoom=1.0
    )
    ws.project.timeline.cameras.extend(
        [
            Camera(
                id="cam_b",
                label="B",
                follows_track_id="t1",
                framing_default=FrameBox(aspect="16:9", cx=0.2, cy=0.5, zoom=2.0),
                media=[
                    CameraMedia(
                        id="cm_b",
                        source_id="src_cam_b",
                        sync=[
                            CameraSync(
                                id="sync_b",
                                lead_source_id="audio_host",
                                offset_sec=0.0,
                                method="timecode",
                                confidence=5.0,
                                confirmed=True,
                            )
                        ],
                    )
                ],
            ),
            Camera(
                id="cam_c",
                label="C",
                follows_track_id="t1",
                framing_default=FrameBox(aspect="16:9", cx=0.5, cy=0.2, zoom=1.0),
                media=[
                    CameraMedia(
                        id="cm_c",
                        source_id="src_cam_c",
                        sync=[
                            CameraSync(
                                id="sync_c",
                                lead_source_id="audio_host",
                                offset_sec=0.0,
                                method="timecode",
                                confidence=5.0,
                                confirmed=True,
                            )
                        ],
                    )
                ],
            ),
            Camera(
                id="cam_d",
                label="D",
                follows_track_id="t1",
                media=[
                    CameraMedia(
                        id="cm_d",
                        source_id="src_cam_d",
                        sync=[
                            CameraSync(
                                id="sync_d",
                                lead_source_id="audio_host",
                                offset_sec=0.0,
                                method="timecode",
                                confidence=5.0,
                                confirmed=True,
                            )
                        ],
                    )
                ],
            ),
        ]
    )
    # 2-up landscape: Shot.framing overrides cam_a default; cam_b uses its framing_default
    ws.project.timeline.program.shots = [
        Shot(
            id="s1",
            start=0.0,
            end=1.0,
            cam="cam_a",
            also=["cam_b"],
            framing={"16:9": FrameBox(aspect="16:9", cx=0.1, cy=0.5, zoom=1.0)},
        ),
        Shot(
            id="s2",
            start=1.0,
            end=2.0,
            cam="cam_a",
            also=["cam_b"],
            framing={"16:9": FrameBox(aspect="16:9", cx=0.8, cy=0.5, zoom=1.0)},
        ),
    ]
    save_project(ws.project, ws.path)
    plan = ve.plan_project_video_export(ws, preset_id="youtube_1080p", probe=_HW_PROBE)
    srcs = vsrc.resolve_camera_sources(ws, ws_dir)
    tl = SessionTimeline(ws.project)
    sl_land = vsrc.resolve_chunk_shot_slices(
        ws.project, srcs, tl, plan.chunks[0], plan.render_plan.entries[0]
    )
    assert len(sl_land) == 2
    assert sl_land[0].tiles[0].crop is not None and sl_land[0].tiles[0].crop.x == 0
    assert sl_land[1].tiles[0].crop is not None and sl_land[1].tiles[0].crop.x > 0
    assert sl_land[0].tiles[1].crop is not None and sl_land[0].tiles[1].crop.width == 480

    # Changing co-camera framing_default invalidates chunk_sync_cache_key.
    k_before = vsrc.chunk_sync_cache_key(plan.render_plan.entries[0].chunk_hash, sl_land)
    ws.project.timeline.cameras[1].framing_default = FrameBox(
        aspect="16:9", cx=0.8, cy=0.5, zoom=2.0
    )
    sl_right = vsrc.resolve_chunk_shot_slices(
        ws.project, srcs, tl, plan.chunks[0], plan.render_plan.entries[0]
    )
    k_after = vsrc.chunk_sync_cache_key(plan.render_plan.entries[0].chunk_hash, sl_right)
    assert k_before != k_after
    assert sl_right[0].tiles[1].crop is not None
    assert sl_right[0].tiles[1].crop.x > sl_land[0].tiles[1].crop.x

    # 3-up with unknown co-camera produces slate tile with crop=None.
    ws.project.timeline.program.shots = [
        Shot(id="s3", start=0.0, end=2.0, cam="cam_a", also=["cam_b", "cam_ghost"])
    ]
    save_project(ws.project, ws.path)
    p_3up = ve.plan_project_video_export(ws, preset_id="youtube_1080p", probe=_HW_PROBE)
    sl_3up = vsrc.resolve_chunk_shot_slices(
        ws.project, srcs, tl, p_3up.chunks[0], p_3up.render_plan.entries[0]
    )
    assert len(sl_3up[0].tiles) == 3
    assert sl_3up[0].tiles[2].source_mode == "slate" and sl_3up[0].tiles[2].crop is None

    # 2-up portrait with rotated 90deg cam_c (effective 1080x1920 in 1080x960 tile -> cy=0.2 pans top).
    ws.project.timeline.program.shots = [
        Shot(id="s2p", start=0.0, end=2.0, cam="cam_a", also=["cam_c"])
    ]
    save_project(ws.project, ws.path)
    p_vert2 = ve.plan_project_video_export(ws, preset_id="social_vertical", probe=_HW_PROBE)
    sl_2up_port = vsrc.resolve_chunk_shot_slices(
        ws.project,
        srcs,
        tl,
        p_vert2.chunks[0],
        p_vert2.render_plan.entries[0],
        canvas=(1080, 1920, "9:16"),
    )
    assert sl_2up_port[0].tiles[1].source_dims == (1080, 1920)
    assert sl_2up_port[0].tiles[1].crop == vsrc.PixelCrop(0, 0, 1080, 960)

    # 4-up portrait: 9:16 cam_c (zoom=1.0) matches 540x960 tile (crop=None); cam_b (zoom=2.0) crops.
    ws.project.timeline.program.shots = [
        Shot(id="s4", start=0.0, end=2.0, cam="cam_a", also=["cam_b", "cam_c", "cam_d"])
    ]
    save_project(ws.project, ws.path)
    p_vert = ve.plan_project_video_export(ws, preset_id="social_vertical", probe=_HW_PROBE)
    sl_4up = vsrc.resolve_chunk_shot_slices(
        ws.project,
        srcs,
        tl,
        p_vert.chunks[0],
        p_vert.render_plan.entries[0],
        canvas=(1080, 1920, "9:16"),
    )
    assert len(sl_4up[0].tiles) == 4
    assert sl_4up[0].tiles[1].crop is not None
    assert sl_4up[0].tiles[2].crop is None
    assert sl_4up[0].tiles[3].crop is None

    # Render invocation forwards resolved tile crop into build_composite_chunk_render_args filtergraph.
    calls: list[list[str]] = []
    svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(preset_id="youtube_1080p", require_master_audio=False),
        probe=_HW_PROBE,
        runner=_fake_runner(calls),
        ffmpeg_bin="ffmpeg",
    )
    fc = next(c[c.index("-filter_complex") + 1] for c in calls if "-filter_complex" in c)
    assert "crop=960:540:960:270" in fc


def test_real_ffmpeg_composite_co_camera_framing_shift_pixels(tmp_path: Path) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    live_probe = probe_video_encoder_tier(eng)
    if live_probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")

    ws_dir = tmp_path / "ep_live_comp_framing"
    ws = _setup_video_ws(ws_dir, duration_sec=1.0, with_video_file=False, with_master_audio=False)
    cam_a = ws_dir / "raw" / "cam_a.mp4"
    cam_b = ws_dir / "raw" / "cam_b.mp4"
    master_wav = ws_dir / "artifacts" / "mastered.wav"
    master_wav.parent.mkdir(parents=True, exist_ok=True)
    enc = live_probe.encoder or "libopenh264"

    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=320x240:r=30:d=1.0",
            "-c:v",
            enc,
            "-pix_fmt",
            "yuv420p",
            str(cam_a),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x240:r=30:d=1.0",
            "-vf",
            "geq=r='if(lt(X,W/2),0,255)':g='255':b='0'",
            "-c:v",
            enc,
            "-pix_fmt",
            "yuv420p",
            str(cam_b),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1.1",
            "-ar",
            "48000",
            "-ac",
            "1",
            str(master_wav),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    ws.project.sources[1] = SourceRecording(
        id="src_cam_a",
        label="Cam A",
        path="raw/cam_a.mp4",
        duration_sec=1.0,
        channels=2,
        sample_rate=48_000,
        video=VideoStreamInfo(
            codec="h264", width=320, height=240, fps_num=30, fps_den=1, duration_sec=1.0
        ),
    )
    ws.project.sources.append(
        SourceRecording(
            id="src_cam_b",
            label="Cam B",
            path="raw/cam_b.mp4",
            duration_sec=1.0,
            channels=2,
            sample_rate=48_000,
            video=VideoStreamInfo(
                codec="h264", width=320, height=240, fps_num=30, fps_den=1, duration_sec=1.0
            ),
        )
    )
    ws.project.timeline.tracks.append(Track(id="t_b", label="Guest"))
    ws.project.timeline.clips.append(
        Clip(id="c_b", track_id="t_b", source_start=0.0, source_end=1.0, timeline_start=0.0)
    )
    ws.project.timeline.cameras.append(
        Camera(
            id="cam_b",
            label="Cam B",
            follows_track_id="t1",
            media=[
                CameraMedia(
                    id="cm_b",
                    source_id="src_cam_b",
                    sync=[
                        CameraSync(
                            id="sync_b",
                            lead_source_id="audio_host",
                            offset_sec=0.0,
                            method="timecode",
                            confidence=5.0,
                            confirmed=True,
                        )
                    ],
                )
            ],
        )
    )
    ws.project.timeline.program.shots = [
        Shot(id="s_split", start=0.0, end=1.0, cam="cam_a", also=["cam_b"])
    ]

    def _tile_b_pixel(cx: float) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
        ws.project.timeline.cameras[1].framing_default = FrameBox(
            aspect="16:9", cx=cx, cy=0.5, zoom=2.0
        )
        save_project(ws.project, ws.path)
        out_file = ws_dir / "export" / f"split_{int(cx * 10)}.mp4"
        svc.render_project_video(
            ws,
            options=svc.VideoRenderOptions(preset_id="youtube_1080p", output_path=out_file),
            ffmpeg_bin=eng.ffmpeg,
        )
        raw_rgb = subprocess.check_output(
            [
                eng.ffmpeg,
                "-v",
                "error",
                "-i",
                str(out_file),
                "-vframes",
                "1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "pipe:1",
            ],
            timeout=30,
        )
        w, h = 1920, 1080
        y = h // 2
        xa = w // 4
        xb = (w * 3) // 4
        pa = (y * w + xa) * 3
        pb = (y * w + xb) * 3
        return (raw_rgb[pa], raw_rgb[pa + 1], raw_rgb[pa + 2]), (
            raw_rgb[pb],
            raw_rgb[pb + 1],
            raw_rgb[pb + 2],
        )

    left_a, left_b = _tile_b_pixel(0.2)
    right_a, right_b = _tile_b_pixel(0.8)
    assert left_a[2] > 180 and left_a[0] < 60
    assert right_a[2] > 180 and right_a[0] < 60
    # Left crop (cx=0.2) samples pure green half of cam_b; right crop (cx=0.8) samples yellow half.
    assert left_b[0] < 60 and left_b[1] > 180 and left_b[2] < 60, left_b
    assert right_b[0] > 180 and right_b[1] > 180 and right_b[2] < 60, right_b


def test_single_camera_shot_framing_cover_crop_coalescing_and_cache_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib

    monkeypatch.setattr(ve, "probe_video_encoder_tier", lambda *_a: _HW_PROBE)

    ws_dir = tmp_path / "ep_single_reframe"
    ws = _setup_video_ws(ws_dir, duration_sec=2.0, with_video_file=True, with_master_audio=True)
    ws.project.timeline.program.shots = [Shot(id="s1", start=0.0, end=2.0, cam="cam_a")]
    save_project(ws.project, ws.path)

    srcs = vsrc.resolve_camera_sources(ws, ws_dir)
    tl = SessionTimeline(ws.project)
    plan_16x9 = ve.plan_project_video_export(ws, preset_id="youtube_1080p", probe=_HW_PROBE)
    sl_16x9 = vsrc.resolve_chunk_shot_slices(
        ws.project, srcs, tl, plan_16x9.chunks[0], plan_16x9.render_plan.entries[0]
    )
    assert len(sl_16x9) == 1 and sl_16x9[0].crop is None
    # Exact legacy single-camera hash invariance when sl.crop is None:
    legacy_hash = hashlib.sha256(
        f"{plan_16x9.render_plan.entries[0].chunk_hash}\0play:src_cam_a:0.000000@0.000000-2.000000".encode()
    ).hexdigest()
    assert (
        vsrc.chunk_sync_cache_key(plan_16x9.render_plan.entries[0].chunk_hash, sl_16x9)
        == legacy_hash
    )

    # 16:9 -> 9:16 social vertical computes cover crop even without FrameBox overrides (no stretch).
    clip_plan = ve.plan_project_social_clip(
        ws, clip_id="clip_v", start_sec=0.0, end_sec=2.0, preset_id="social_vertical"
    )
    sl_vert = vsrc.resolve_social_shot_slices(
        ws.project, srcs, tl, clip_plan, _vp.FrameRate(30, 1), canvas=(1080, 1920, "9:16")
    )
    assert sl_vert[0].crop == vsrc.PixelCrop(656, 0, 608, 1080)

    # Mid-chunk Shot.framing change prevents coalescing and invalidates cache key.
    ws.project.timeline.cameras[0].framing_default = FrameBox(
        aspect="16:9", cx=0.9, cy=0.5, zoom=1.5
    )
    ws.project.timeline.program.shots = [
        Shot(
            id="s_left",
            start=0.0,
            end=1.0,
            cam="cam_a",
            framing={"9:16": FrameBox(aspect="9:16", cx=0.1, cy=0.5, zoom=1.0)},
        ),
        Shot(
            id="s_right",
            start=1.0,
            end=2.0,
            cam="cam_a",
            framing={"9:16": FrameBox(aspect="9:16", cx=0.8, cy=0.5, zoom=1.0)},
        ),
    ]
    save_project(ws.project, ws.path)
    tl_split = SessionTimeline(ws.project)
    sl_split = vsrc.resolve_social_shot_slices(
        ws.project, srcs, tl_split, clip_plan, _vp.FrameRate(30, 1), canvas=(1080, 1920, "9:16")
    )
    assert len(sl_split) == 2
    assert sl_split[0].crop is not None and sl_split[0].crop.x == 0
    assert sl_split[1].crop is not None and sl_split[1].crop.x > sl_split[0].crop.x
    assert vsrc.chunk_sync_cache_key("h" * 64, sl_split) != vsrc.chunk_sync_cache_key(
        "h" * 64, [replace(sl_split[0], crop=None), replace(sl_split[1], crop=None)]
    )

    # 4:5 portrait fallback maps Shot.framing["9:16"]; uncovered gaps use camera framing_default.
    ws.project.timeline.program.shots = [
        Shot(
            id="s_mid",
            start=0.0,
            end=1.0,
            cam="cam_a",
            framing={"9:16": FrameBox(aspect="9:16", cx=0.1, cy=0.5, zoom=1.0)},
        )
    ]
    save_project(ws.project, ws.path)
    sl_port = vsrc.resolve_social_shot_slices(
        ws.project,
        srcs,
        SessionTimeline(ws.project),
        clip_plan,
        _vp.FrameRate(30, 1),
        canvas=(1080, 1350, "4:5"),
    )
    assert len(sl_port) == 2
    assert sl_port[0].crop is not None and sl_port[0].crop.x == 0
    # Uncovered gap [1.0, 2.0] falls back to cam_a.framing_default (cx=0.9, zoom=1.5)
    assert sl_port[1].crop is not None and sl_port[1].crop.x > 0 and sl_port[1].crop.height == 720

    # Rotated 90deg source (effective 1080x1920): slate -> None, 9:16 -> None, 16:9 -> vertical crop.
    assert ws.project.sources[1].video is not None
    ws.project.sources[1].video.rotation = 90
    ws.project.timeline.cameras[0].framing_default = None
    ws.project.timeline.program.shots = [Shot(id="s_rot", start=0.0, end=2.0, cam="cam_a")]
    save_project(ws.project, ws.path)
    sl_rot_v = vsrc.resolve_social_shot_slices(
        ws.project,
        srcs,
        SessionTimeline(ws.project),
        clip_plan,
        _vp.FrameRate(30, 1),
        canvas=(1080, 1920, "9:16"),
    )
    assert sl_rot_v[0].crop is None
    sl_rot_h = vsrc.resolve_social_shot_slices(
        ws.project,
        srcs,
        SessionTimeline(ws.project),
        clip_plan,
        _vp.FrameRate(30, 1),
        canvas=(1920, 1080, "16:9"),
    )
    assert sl_rot_h[0].crop == vsrc.PixelCrop(0, 656, 1080, 608)
    assert (
        vsrc._single_slice_crop(ws.project, "cam_a", "missing", (0.0, 1.0), (1080, 1920, "9:16"))
        is None
    )

    # Render invocation forwards crop= into single-cam FFmpeg argv.
    ws.project.sources[1].video.rotation = 0
    ws.project.timeline.cameras[0].framing_default = FrameBox(
        aspect="16:9", cx=0.2, cy=0.5, zoom=1.5
    )
    save_project(ws.project, ws.path)
    calls: list[list[str]] = []
    svc.render_project_social_clip(
        ws,
        clip_id="vert_crop_argv",
        start_sec=0.0,
        end_sec=2.0,
        options=svc.SocialClipRenderOptions(preset_id="social_vertical", write_sidecar=False),
        probe=_HW_PROBE,
        runner=_fake_runner(calls),
        ffmpeg_bin="ffmpeg",
    )
    fc = next(c[c.index("-filter_complex") + 1] for c in calls if "-filter_complex" in c)
    assert "crop=404:720:182:180,scale=1080:1920:" in fc


def test_real_ffmpeg_single_camera_vertical_reframe_shift_pixels(tmp_path: Path) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    live_probe = probe_video_encoder_tier(eng)
    if live_probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")

    ws_dir = tmp_path / "ep_live_single_vert"
    ws = _setup_video_ws(ws_dir, duration_sec=1.0, with_video_file=False, with_master_audio=False)
    cam_a = ws_dir / "raw" / "cam_a.mp4"
    master_wav = ws_dir / "artifacts" / "mastered.wav"
    master_wav.parent.mkdir(parents=True, exist_ok=True)
    enc = live_probe.encoder or "libopenh264"

    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=320x180:r=30:d=1.0",
            "-vf",
            "geq=r='if(lt(X,W/2),0,255)':g='255':b='0'",
            "-c:v",
            enc,
            "-pix_fmt",
            "yuv420p",
            str(cam_a),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1.1",
            "-ar",
            "48000",
            "-ac",
            "1",
            str(master_wav),
        ],
        check=True,
        capture_output=True,
        timeout=60,
    )
    ws.project.sources[1] = SourceRecording(
        id="src_cam_a",
        label="Cam A",
        path="raw/cam_a.mp4",
        duration_sec=1.0,
        channels=2,
        sample_rate=48_000,
        video=VideoStreamInfo(
            codec="h264", width=320, height=180, fps_num=30, fps_den=1, duration_sec=1.0
        ),
    )
    ws.project.timeline.program.shots = [Shot(id="s_v", start=0.0, end=1.0, cam="cam_a")]

    def _render_center_pixel(clip_id: str, cx: float) -> tuple[int, int, int]:
        ws.project.timeline.cameras[0].framing_default = FrameBox(
            aspect="16:9", cx=cx, cy=0.5, zoom=1.5
        )
        save_project(ws.project, ws.path)
        res = svc.render_project_social_clip(
            ws,
            clip_id=clip_id,
            start_sec=0.0,
            end_sec=1.0,
            options=svc.SocialClipRenderOptions(preset_id="social_vertical", write_sidecar=False),
            ffmpeg_bin=eng.ffmpeg,
        )
        clip_path = ws_dir / res.video_relpath
        dims_out = subprocess.check_output(
            [
                eng.ffprobe,
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height",
                "-of",
                "csv=p=0:s=x",
                str(clip_path),
            ],
            text=True,
            timeout=15,
        ).strip()
        assert dims_out == "1080x1920"
        raw_rgb = subprocess.check_output(
            [
                eng.ffmpeg,
                "-v",
                "error",
                "-i",
                str(clip_path),
                "-vframes",
                "1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "pipe:1",
            ],
            timeout=30,
        )
        p = ((1920 // 2) * 1080 + (1080 // 2)) * 3
        return raw_rgb[p], raw_rgb[p + 1], raw_rgb[p + 2]

    px_left = _render_center_pixel("clip_left", 0.2)
    px_right = _render_center_pixel("clip_right", 0.8)
    assert px_left[0] < 60 and px_left[1] > 180 and px_left[2] < 60, px_left
    assert px_right[0] > 180 and px_right[1] > 180 and px_right[2] < 60, px_right


def _assert_no_host_paths(rec: RecordingProgress, ws_root: Path) -> None:
    root_str = str(ws_root)
    for ev in rec.events:
        for text in (ev.label, ev.message or ""):
            assert root_str not in text
            assert "/" not in text and "\\" not in text


def test_render_project_video_progress_cold_and_warm_cache_and_bind_progress(
    tmp_path: Path,
) -> None:
    ws_dir = tmp_path / "ep_prog"
    ws = _setup_video_ws(ws_dir, duration_sec=130.0)
    calls: list[list[str]] = []
    rec_cold = RecordingProgress()

    res_cold = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(preset_id="youtube_1080p"),
        probe=_SW_PROBE,
        runner=_fake_runner(calls),
        ffmpeg_bin="/usr/bin/ffmpeg",
        progress=rec_cold,
    )
    assert res_cold.total_chunks == 3
    assert res_cold.chunks_rendered == 3
    assert res_cold.cache_hits == 0
    assert rec_cold.events[0].kind == "start"
    assert rec_cold.events[0].task_id == "video_render"
    assert rec_cold.events[0].total == 4
    updates = [ev for ev in rec_cold.events if ev.kind == "update"]
    assert [ev.current for ev in updates] == [1, 2, 3, 4]
    assert all(ev.total == 4 for ev in updates)
    assert any("Rendering chunk 1 of 3" in (ev.message or "") for ev in rec_cold.events)
    assert any(ev.phase == "mux" for ev in rec_cold.events)
    assert rec_cold.events[-1].kind == "end"
    _assert_no_host_paths(rec_cold, ws_dir)

    # Warm pass via contextvar bind_progress reports cache hits cleanly
    warm_calls: list[list[str]] = []
    rec_warm = RecordingProgress()
    service = svc.VideoRenderService(
        ffmpeg_bin="/usr/bin/ffmpeg", probe=_SW_PROBE, runner=_fake_runner(warm_calls)
    )
    with bind_progress(rec_warm):
        res_warm = service.render_project_video(
            ws, options=svc.VideoRenderOptions(preset_id="youtube_1080p")
        )
    assert res_warm.cache_hits == 3 and res_warm.chunks_rendered == 0
    assert len(warm_calls) == 1  # only mux ran
    warm_updates = [ev for ev in rec_warm.events if ev.kind == "update"]
    assert [ev.current for ev in warm_updates] == [1, 2, 3, 4]
    assert any("Reused cached chunk 1 of 3" in (ev.message or "") for ev in rec_warm.events)
    assert rec_warm.events[-1].kind == "end"
    _assert_no_host_paths(rec_warm, ws_dir)


def test_render_project_video_mid_render_cancellation_preserves_cache_and_cleans_temps(
    tmp_path: Path,
) -> None:
    ws_dir = tmp_path / "ep_cancel"
    ws = _setup_video_ws(ws_dir, duration_sec=130.0)
    out_dest = ws_dir / "export" / "youtube_1080p.mp4"
    out_dest.parent.mkdir(exist_ok=True)
    out_dest.write_bytes(b"prior-complete-export")

    calls: list[list[str]] = []
    cancel_flag = False

    def _runner(argv: Sequence[str]) -> None:
        nonlocal cancel_flag
        calls.append(list(argv))
        Path(argv[-1]).write_bytes(f"chunk-{len(calls)}".encode())
        cancel_flag = True  # request cancellation once chunk 1 is committed

    rec = RecordingProgress()
    with (
        pytest.raises(CancelledProgress),
        render_cancel_scope(lambda: cancel_flag),
        bind_progress(rec),
    ):
        svc.render_project_video(
            ws,
            options=svc.VideoRenderOptions(preset_id="youtube_1080p"),
            probe=_SW_PROBE,
            runner=_runner,
            ffmpeg_bin="/usr/bin/ffmpeg",
        )

    assert len(calls) == 1  # stopped after chunk 1; chunks 2/3 & mux never executed
    assert out_dest.read_bytes() == b"prior-complete-export"
    cache_dir = ws_dir / "cache" / "video_chunks"
    cached_files = sorted(p.name for p in cache_dir.iterdir())
    assert len(cached_files) == 1 and cached_files[0].endswith(".mp4")
    leftover_temps = [
        p
        for p in ws_dir.rglob("*")
        if p.name.startswith((".part-", ".sub-", ".concat-", ".clipchunk-")) or p.suffix == ".ass"
    ]
    assert leftover_temps == []
    assert rec.events[0].kind == "start" and rec.events[0].task_id == "video_render"
    assert rec.events[-1].kind == "cancel" and rec.events[-1].task_id == "video_render"
    _assert_no_host_paths(rec, ws_dir)


def test_render_project_social_clip_progress_and_pre_mux_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail_probe(*_a: object) -> VideoEncoderProbe:
        raise AssertionError("probe_video_encoder_tier must not be called when probe is passed")

    monkeypatch.setattr(ve, "probe_video_encoder_tier", _fail_probe)
    monkeypatch.setattr(svc, "probe_video_encoder_tier", _fail_probe)
    ws_dir = tmp_path / "ep_social_prog"
    ws = _setup_video_ws(ws_dir, duration_sec=6.0)
    calls: list[list[str]] = []
    rec = RecordingProgress()

    res = svc.render_project_social_clip(
        ws,
        clip_id="clip_ok",
        start_sec=0.0,
        end_sec=2.0,
        probe=_SW_PROBE,
        runner=_fake_runner(calls),
        ffmpeg_bin="/usr/bin/ffmpeg",
        progress=rec,
    )
    assert res.clip_id == "clip_ok"
    assert rec.events[0].kind == "start"
    assert rec.events[0].task_id == "video_social_clip_render"
    assert rec.events[0].total == 2
    updates = [ev for ev in rec.events if ev.kind == "update"]
    assert [ev.current for ev in updates] == [1, 2]
    assert rec.events[-1].kind == "end"
    _assert_no_host_paths(rec, ws_dir)

    # Forwarding HEVC preference and custom master_audio_path reaches both plan and mux.
    alt_wav = ws_dir / "export" / "alt_master.wav"
    alt_bytes = b"RIFF-alt-social-master"
    alt_wav.write_bytes(alt_bytes)
    alt_calls: list[list[str]] = []
    res_alt = svc.VideoRenderService(
        probe=_HW_PROBE,
        runner=_fake_runner(alt_calls),
        ffmpeg_bin="/usr/bin/ffmpeg",
    ).render_project_social_clip(
        ws,
        clip_id="clip_alt",
        start_sec=0.5,
        end_sec=2.5,
        options=svc.SocialClipRenderOptions(
            allow_hevc_hardware=True,
            master_audio_path="export/alt_master.wav",
            write_sidecar=True,
        ),
    )
    assert res_alt.encoder_used == "h264_videotoolbox"
    assert res_alt.sidecar_relpath == "export/clips/clip_alt.json"
    alt_sidecar = json.loads((ws_dir / res_alt.sidecar_relpath).read_text(encoding="utf-8"))
    assert alt_sidecar["encoder"]["encoder_name"] == res_alt.encoder_used
    assert alt_sidecar["master_audio_sha256"] == hashlib.sha256(alt_bytes).hexdigest()
    assert str(alt_wav) in alt_calls[1]

    # Cancel right after video render, before mux
    clips_dir = ws_dir / "export" / "clips"
    clips_dir.mkdir(parents=True, exist_ok=True)
    prior_clip = clips_dir / "clip_cancel.mp4"
    prior_clip.write_bytes(b"existing-social-clip")
    cancel_calls: list[list[str]] = []
    cancel_flag = False

    def _cancel_after_video(argv: Sequence[str]) -> None:
        nonlocal cancel_flag
        cancel_calls.append(list(argv))
        Path(argv[-1]).write_bytes(b"clip-video-bytes")
        cancel_flag = True

    rec_cancel = RecordingProgress()
    with pytest.raises(CancelledProgress):
        svc.render_project_social_clip(
            ws,
            clip_id="clip_cancel",
            start_sec=0.0,
            end_sec=2.0,
            probe=_SW_PROBE,
            runner=_cancel_after_video,
            ffmpeg_bin="/usr/bin/ffmpeg",
            progress=rec_cancel,
            cancel_check=lambda: cancel_flag,
        )

    assert len(cancel_calls) == 1  # mux runner never executed
    assert prior_clip.read_bytes() == b"existing-social-clip"
    assert not (clips_dir / "clip_cancel.json").exists()
    leftover_temps = [
        p
        for p in clips_dir.iterdir()
        if p.name.startswith((".clipchunk-", ".part-", ".sub-", ".concat-")) or p.suffix == ".ass"
    ]
    assert leftover_temps == []
    assert rec_cancel.events[-1].kind == "cancel"
    assert rec_cancel.events[-1].task_id == "video_social_clip_render"
    _assert_no_host_paths(rec_cancel, ws_dir)


def test_real_ffmpeg_social_clip_with_overlays_and_custom_master_audio(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    live_probe = probe_video_encoder_tier(eng)
    if live_probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")

    def _fail_probe(*_a: object) -> VideoEncoderProbe:
        raise AssertionError("probe_video_encoder_tier must not be called when probe is injected")

    monkeypatch.setattr(ve, "probe_video_encoder_tier", _fail_probe)
    monkeypatch.setattr(svc, "probe_video_encoder_tier", _fail_probe)

    ws_dir = tmp_path / "ep_social_e2e"
    ws = _setup_video_ws(ws_dir, duration_sec=2.0, with_video_file=False, with_master_audio=False)
    assert ws.project.sources[1].video is not None
    ws.project.sources[1].video.width = 320
    ws.project.sources[1].video.height = 240

    raw_cam = ws_dir / "raw" / "cam_a.mp4"
    badge_png = ws_dir / "raw" / "badge.png"
    custom_wav = ws_dir / "export" / "custom_master.wav"
    custom_wav.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=navy:s=320x240:r=30:d=2.0",
            "-c:v",
            live_probe.encoder or "libopenh264",
            "-pix_fmt",
            "yuv420p",
            str(raw_cam),
        ],
        check=True,
    )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=gold:s=64x64:d=0.1",
            "-frames:v",
            "1",
            str(badge_png),
        ],
        check=True,
    )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=523:sample_rate=48000:duration=2.0",
            "-c:a",
            "pcm_s16le",
            str(custom_wav),
        ],
        check=True,
    )

    ws.project.sources.append(
        SourceRecording(id="src_still", label="Badge PNG", path="raw/badge.png", duration_sec=0.0)
    )
    filters_out = subprocess.check_output(
        [eng.ffmpeg, "-filters"], text=True, stderr=subprocess.STDOUT, timeout=15
    )
    overlays: list[Overlay] = [
        Overlay(
            id="ov_still",
            kind="still",
            start=0.2,
            end=1.4,
            ref="src_still",
            z=2,
            framing={"9:16": FrameBox(aspect="9:16", cx=0.75, cy=0.25, zoom=1.2)},
        ),
    ]
    if " ass " in filters_out:
        overlays.append(Overlay(id="ov_lt", kind="lower_third", start=0.2, end=1.5, ref="t1", z=5))
    ws.project.timeline.program.overlays = overlays
    save_project(ws.project, ws.path)

    rec = RecordingProgress()
    res = svc.VideoRenderService(probe=live_probe).render_project_social_clip(
        ws,
        clip_id="clip_overlay_e2e",
        start_sec=0.2,
        end_sec=1.7,
        options=svc.SocialClipRenderOptions(
            preset_id="social_vertical",
            burn_captions=False,
            write_sidecar=True,
            master_audio_path="export/custom_master.wav",
        ),
        progress=rec,
    )

    out_mp4 = ws_dir / res.video_relpath
    assert out_mp4.is_file()
    assert res.master_audio_muxed is True
    assert res.sidecar_relpath == "export/clips/clip_overlay_e2e.json"

    probed = subprocess.run(
        [
            eng.ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration:stream=codec_type,width,height",
            "-of",
            "json",
            str(out_mp4),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    parsed = json.loads(probed.stdout)
    streams = parsed["streams"]
    assert {"video", "audio"} <= {s["codec_type"] for s in streams}
    vstream = next(s for s in streams if s["codec_type"] == "video")
    assert (vstream["width"], vstream["height"]) == (1080, 1920)
    assert 1.2 <= float(parsed["format"]["duration"]) <= 1.8

    sidecar = json.loads((ws_dir / res.sidecar_relpath).read_text(encoding="utf-8"))
    assert sidecar["master_audio_sha256"] == hashlib.sha256(custom_wav.read_bytes()).hexdigest()
    assert sidecar["encoder"]["encoder_name"] == res.encoder_used
    assert rec.events[0].kind == "start"
    assert rec.events[-1].kind == "end"
    _assert_no_host_paths(rec, ws_dir)
