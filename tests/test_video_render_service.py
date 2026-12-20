"""Tests for chunked video render, cache reuse, social clip render, and master mux service."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from podcast_mcp.engines.ffmpeg import FFmpegEngine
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
from podcast_mcp.services.app import ProjectWorkspace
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

    # Social clip render with real FFmpeg (burn_captions=True if libass compiled in, else False)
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
    assert "'\\''" in svc._concat_line(tmp_path / "chunk'name.mp4")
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

    # Top-level render_project_social_clip convenience wrapper (default probe + custom runner)
    calls_top: list[list[str]] = []
    top_res = svc.render_project_social_clip(
        ws,
        clip_id="clip_top_1",
        start_sec=0.0,
        end_sec=1.0,
        options=svc.SocialClipRenderOptions(write_sidecar=False),
        runner=_fake_runner(calls_top),
    )
    assert top_res.clip_id == "clip_top_1"
    assert len(calls_top) == 2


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

    # Missing explicit camera media / unknown source_id in _resolve_camera_sources
    ws_empty_cam = _setup_video_ws(tmp_path / "ep_nocammedia")
    ws_empty_cam.project.timeline.cameras[0].media.clear()
    with pytest.raises(CodedValueError) as ec_exc:
        svc._resolve_camera_sources(ws_empty_cam, ws_empty_cam.path.parent)
    assert ec_exc.value.code == "missing_media"

    ws_bad_src = _setup_video_ws(tmp_path / "ep_badsrc")
    ws_bad_src.project.sources.clear()
    with pytest.raises(CodedValueError) as bs_exc:
        svc._resolve_camera_sources(ws_bad_src, ws_bad_src.path.parent)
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
    resolved_dups = svc._resolve_camera_sources(ws_dup, ws_dup.path.parent)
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
