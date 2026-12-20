"""Tests for chunked video render, cache reuse, social clip render, and master mux service."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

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
from podcast_mcp.models.episode import TrackRole
from podcast_mcp.models.video import ProgramOutput
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import _video_render_captions as vcap
from podcast_mcp.services.media import _video_render_sources as vsrc
from podcast_mcp.services.media import video_export as ve
from podcast_mcp.services.media import video_render as svc
from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError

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
        export_dir = workspace / "export"
        export_dir.mkdir(exist_ok=True)
        (export_dir / "mastered.wav").write_bytes(b"RIFF-synthetic-wav")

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
    raw_cam = ws_dir / "raw" / "cam_a.mp4"
    master_wav = ws_dir / "export" / "mastered.wav"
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
    save_project(ws_mid.project, ws_mid.path)
    mid_cam = ws_mid_dir / "raw" / "cam_a.mp4"
    mid_wav = ws_mid_dir / "export" / "mastered.wav"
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
    gap_src, gap_pts = vsrc.resolve_social_clip_slice(
        ws.project,
        {"src_cam_a": Path("/a"), "src_cam_b": Path("/b")},
        SessionTimeline(ws.project),
        95.0,
    )
    assert gap_src == Path("/a") and gap_pts is None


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
    assert len(vid_calls) == 3
    # Chunk 0 (t=0.0): hits cam_a_m1 (src_cam_a) at source PTS 5.0, H.264 level 4.2 for 60 fps
    assert any("cam_a.mp4" in tok for tok in vid_calls[0])
    assert vid_calls[0][vid_calls[0].index("-level:v") + 1] == "4.2"
    assert (
        "trim=start=1.000000:duration=60.000000,setpts=PTS-STARTPTS"
        in (vid_calls[0][vid_calls[0].index("-filter_complex") + 1])
    )
    # Chunk 1 (t=60.0): switches to cam_a_m2 (src_cam_b) at source PTS 60.0 - 25.0 = 35.0
    assert any("cam_b.mp4" in tok for tok in vid_calls[1])
    assert "34.000000" in vid_calls[1]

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

    # Fallback branches in _resolve_camera_slice / _resolve_social_clip_slice without sync or cameras
    fb_path, fb_pts = vsrc.resolve_camera_slice(
        ws.project,
        {"src_cam_a": Path("/a")},
        SessionTimeline(ws.project),
        "unknown_cam",
        0.0,
        fallback_source_id="src_cam_a",
    )
    assert fb_path == Path("/a") and fb_pts is None
    fb_any_path, fb_any_pts = vsrc.resolve_camera_slice(
        ws.project,
        {"src_cam_x": Path("/x")},
        SessionTimeline(ws.project),
        "unknown_cam",
        0.0,
    )
    assert fb_any_path == Path("/x") and fb_any_pts is None

    ws_missing_disk = _setup_video_ws(tmp_path / "ep_nodisk")
    (tmp_path / "ep_nodisk" / "raw" / "cam_a.mp4").unlink()
    with pytest.raises(CodedValueError) as md_exc:
        vsrc.resolve_camera_sources(ws_missing_disk, ws_missing_disk.path.parent)
    assert md_exc.value.code == "missing_media"

    ws_unsynced = _setup_video_ws(tmp_path / "ep_unsync", duration_sec=5.0, synced=False)
    un_path, un_pts = vsrc.resolve_social_clip_slice(
        ws_unsynced.project,
        {"src_cam_a": Path("/u")},
        SessionTimeline(ws_unsynced.project),
        1.0,
    )
    assert un_path == Path("/u") and un_pts is None

    un_fb, un_fb_pts = vsrc.resolve_camera_slice(
        ws_unsynced.project,
        {"src_cam_a": Path("/fb")},
        SessionTimeline(ws_unsynced.project),
        "cam_a",
        1.0,
        fallback_source_id="src_cam_a",
    )
    assert un_fb == Path("/fb") and un_fb_pts is None

    ws_unsynced.project.timeline.cameras[0].media.clear()
    un_empty, un_empty_pts = vsrc.resolve_camera_slice(
        ws_unsynced.project,
        {"src_cam_a": Path("/em")},
        SessionTimeline(ws_unsynced.project),
        "cam_a",
        1.0,
    )
    assert un_empty == Path("/em") and un_empty_pts is None

    ws_unsynced.project.timeline.program.shots.clear()
    ws_unsynced.project.timeline.cameras.clear()
    no_cam_path, no_cam_pts = vsrc.resolve_social_clip_slice(
        ws_unsynced.project,
        {"src_cam_a": Path("/nc")},
        SessionTimeline(ws_unsynced.project),
        1.0,
    )
    assert no_cam_path == Path("/nc") and no_cam_pts is None
