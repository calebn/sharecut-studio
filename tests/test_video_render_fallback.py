"""Tests for mid-export encoder tier fallback and 1-word-cut chunk cache reuse (VID-11 S19)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest
from tests.video_master_fixtures import trust_planted_master

from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    Shot,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    VideoStreamInfo,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import video_render as svc
from podcast_mcp.services.media._video_ffmpeg_run import (
    LateAfterSleepError,
    SleptDuringRunError,
)
from podcast_mcp.util import process
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress


@pytest.fixture(autouse=True)
def _planted_master(monkeypatch: pytest.MonkeyPatch) -> None:
    trust_planted_master(monkeypatch)


_HW_WITH_SW_PROBE = VideoEncoderProbe(
    tier="hw",
    encoder="h264_videotoolbox",
    hw_status="hw: videotoolbox",
    candidates_listed=("h264_videotoolbox", "libopenh264"),
    failed_candidates=(),
    ffmpeg_sha256="a" * 64,
)

_SW_ONLY_PROBE = VideoEncoderProbe(
    tier="openh264",
    encoder="libopenh264",
    hw_status="hw: none",
    candidates_listed=("libopenh264",),
    failed_candidates=(),
    ffmpeg_sha256="b" * 64,
)


def _setup_timeline_ws(
    workspace: Path,
    *,
    duration_sec: float = 150.0,
    captions_enabled: bool = False,
) -> ProjectWorkspace:
    workspace.mkdir(parents=True, exist_ok=True)
    raw_dir = workspace / "raw"
    raw_dir.mkdir(exist_ok=True)
    (raw_dir / "cam_a.mp4").write_bytes(b"synthetic-camera-bytes")
    artifacts = workspace / "artifacts"
    artifacts.mkdir(exist_ok=True)
    (artifacts / "mastered.wav").write_bytes(b"RIFF-synthetic-wav")

    proj = EpisodeProject.create("Fallback Render Ep", str(workspace))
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
    sync_ref = CameraSync(
        id="sync_1",
        lead_source_id="audio_host",
        offset_sec=0.0,
        method="timecode",
        confidence=5.0,
        confirmed=True,
    )
    proj.timeline.tracks.append(
        Track(id="t1", label="Alice", role=TrackRole.DIALOGUE, speaker="Alice")
    )
    proj.timeline.cameras.append(
        Camera(
            id="cam_a",
            label="Cam A",
            follows_track_id="t1",
            media=[CameraMedia(id="cam_a_m1", source_id="src_cam_a", sync=[sync_ref])],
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
    proj.timeline.program.captions.enabled = captions_enabled
    proj.transcript_data.per_track.append(
        Transcript(
            track_id="t1",
            source_id="audio_host",
            words=[
                TranscriptWord(text="Opening", start=5.0, end=5.4),
                TranscriptWord(text="Filler", start=80.0, end=80.5),
                TranscriptWord(text="Closing", start=130.0, end=130.4),
            ],
        )
    )
    proj_path = workspace / "podcast.json"
    save_project(proj, proj_path)
    return ProjectWorkspace.open(proj_path)


def _encoder_flag(argv: Sequence[str]) -> str:
    if "-c:v" in argv:
        idx = list(argv).index("-c:v")
        return argv[idx + 1]
    return ""


def _concat_chunk_paths(argv: Sequence[str]) -> list[Path]:
    if "-f" not in argv or "-i" not in argv:
        return []
    args = list(argv)
    if args[args.index("-f") + 1] != "concat":
        return []
    concat_file = Path(args[args.index("-i") + 1])
    out: list[Path] = []
    for line in concat_file.read_text(encoding="utf-8").splitlines():
        if m := re.match(r"file '(.+)'", line):
            out.append(Path(m.group(1)))
    return out


def _recording_runner(
    calls: list[list[str]],
    *,
    mux_chunks: list[list[Path]] | None = None,
    should_fail: Callable[[list[str], str, int], bool] | None = None,
    on_call: Callable[[list[str], str, int], None] | None = None,
) -> svc.Runner:
    def _run(argv: Sequence[str]) -> None:
        args = list(argv)
        calls.append(args)
        enc = _encoder_flag(args)
        if on_call is not None:
            on_call(args, enc, len(calls))
        if should_fail is not None and should_fail(args, enc, len(calls)):
            raise process.CalledProcessError(1, args)
        if mux_chunks is not None and "-c:a" in args and (paths := _concat_chunk_paths(args)):
            mux_chunks.append(paths)
        dest = Path(args[-1])
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(f"fake-{enc or 'mux'}".encode())

    return _run


_ENCODER_CHANGED = (
    "The video encoder h264_videotoolbox failed during this export, so libopenh264 made the "
    "whole file."
)


def test_mid_export_hw_failure_falls_back_uniformly_to_openh264(tmp_path: Path) -> None:
    ws = _setup_timeline_ws(tmp_path / "ep_fb", duration_sec=130.0)
    calls: list[list[str]] = []
    mux_chunks: list[list[Path]] = []

    hw_attempts = 0

    def _fail_second_hw(_args: list[str], enc: str, _idx: int) -> bool:
        nonlocal hw_attempts
        if enc == "h264_videotoolbox":
            hw_attempts += 1
            return hw_attempts == 2
        return False

    res = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(preset_id="youtube_1080p"),
        probe=_HW_WITH_SW_PROBE,
        runner=_recording_runner(calls, mux_chunks=mux_chunks, should_fail=_fail_second_hw),
        ffmpeg_bin="/usr/bin/ffmpeg",
    )
    assert res.encoder_tier == "openh264"
    assert res.encoder_used == "libopenh264"
    assert res.warnings == (_ENCODER_CHANGED,)
    assert res.total_chunks == 3
    assert res.cache_hits == 0
    assert res.chunks_rendered == 3

    video_encs = [
        _encoder_flag(c) for c in calls if _encoder_flag(c) in {"h264_videotoolbox", "libopenh264"}
    ]
    assert video_encs == [
        "h264_videotoolbox",
        "h264_videotoolbox",
        "libopenh264",
        "libopenh264",
        "libopenh264",
    ]
    assert len(mux_chunks) == 1
    assert len(mux_chunks[0]) == 3
    assert all(p.read_bytes() == b"fake-libopenh264" for p in mux_chunks[0])


def test_mid_export_fallback_reuses_existing_fallback_tier_cache(tmp_path: Path) -> None:
    ws = _setup_timeline_ws(tmp_path / "ep_fb_cache", duration_sec=130.0)
    sw_calls: list[list[str]] = []
    sw_mux_chunks: list[list[Path]] = []
    svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(preset_id="youtube_1080p"),
        probe=_SW_ONLY_PROBE,
        runner=_recording_runner(sw_calls, mux_chunks=sw_mux_chunks),
        ffmpeg_bin="/usr/bin/ffmpeg",
    )
    # Remove SW chunks 1 and 2, keeping only SW chunk 0 warm in cache.
    for stale in sw_mux_chunks[0][1:]:
        stale.unlink()

    calls: list[list[str]] = []
    hw_attempts = 0

    def _fail_second_hw(_args: list[str], enc: str, _idx: int) -> bool:
        nonlocal hw_attempts
        if enc == "h264_videotoolbox":
            hw_attempts += 1
            return hw_attempts == 2
        return False

    res = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(preset_id="youtube_1080p"),
        probe=_HW_WITH_SW_PROBE,
        runner=_recording_runner(calls, should_fail=_fail_second_hw),
        ffmpeg_bin="/usr/bin/ffmpeg",
    )
    assert res.encoder_tier == "openh264"
    assert res.encoder_used == "libopenh264"
    assert res.total_chunks == 3
    assert res.cache_hits == 1
    assert res.chunks_rendered == 2
    assert [_encoder_flag(c) for c in calls if _encoder_flag(c) == "libopenh264"] == [
        "libopenh264",
        "libopenh264",
    ]


def test_mid_export_4k_hw_failure_fails_closed_without_openh264_fallback(tmp_path: Path) -> None:
    ws = _setup_timeline_ws(tmp_path / "ep_4k", duration_sec=130.0)
    calls: list[list[str]] = []
    hw_attempts = 0

    def _fail_second_hw(_args: list[str], enc: str, _idx: int) -> bool:
        nonlocal hw_attempts
        if enc == "h264_videotoolbox":
            hw_attempts += 1
            return hw_attempts == 2
        return False

    with pytest.raises(CodedValueError) as exc_info:
        svc.render_project_video(
            ws,
            options=svc.VideoRenderOptions(preset_id="youtube_4k"),
            probe=_HW_WITH_SW_PROBE,
            runner=_recording_runner(calls, should_fail=_fail_second_hw),
            ffmpeg_bin="/usr/bin/ffmpeg",
        )
    assert exc_info.value.code == "video_render_failed"
    assert all(_encoder_flag(c) != "libopenh264" for c in calls)


def test_mid_export_cancel_never_falls_back_and_resume_reuses_cache(tmp_path: Path) -> None:
    ws = _setup_timeline_ws(tmp_path / "ep_cancel", duration_sec=130.0)
    calls: list[list[str]] = []
    cancelled = False

    def _cancel_after_first(_args: list[str], enc: str, _idx: int) -> None:
        nonlocal cancelled
        if enc == "h264_videotoolbox":
            cancelled = True

    with pytest.raises(CancelledProgress):
        svc.render_project_video(
            ws,
            options=svc.VideoRenderOptions(preset_id="youtube_1080p"),
            probe=_HW_WITH_SW_PROBE,
            runner=_recording_runner(calls, on_call=_cancel_after_first),
            ffmpeg_bin="/usr/bin/ffmpeg",
            cancel_check=lambda: cancelled,
        )
    assert len(calls) == 1

    # Resume with the same HW probe reuses chunk 0 cleanly.
    resume_calls: list[list[str]] = []
    resumed = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(preset_id="youtube_1080p"),
        probe=_HW_WITH_SW_PROBE,
        runner=_recording_runner(resume_calls),
        ffmpeg_bin="/usr/bin/ffmpeg",
        cancel_check=lambda: False,
    )
    assert resumed.encoder_used == "h264_videotoolbox"
    assert resumed.cache_hits == 1
    assert resumed.chunks_rendered == 2

    # If FFmpeg errors after cancellation is requested mid-run, cancellation wins over fallback.
    ws_race = _setup_timeline_ws(tmp_path / "ep_cancel_race", duration_sec=70.0)
    race_calls: list[list[str]] = []
    race_cancelled = False

    def _cancel_and_fail(_args: list[str], _enc: str, _idx: int) -> bool:
        nonlocal race_cancelled
        race_cancelled = True
        return True

    with pytest.raises(CancelledProgress):
        svc.render_project_video(
            ws_race,
            options=svc.VideoRenderOptions(preset_id="youtube_1080p"),
            probe=_HW_WITH_SW_PROBE,
            runner=_recording_runner(race_calls, should_fail=_cancel_and_fail),
            ffmpeg_bin="/usr/bin/ffmpeg",
            cancel_check=lambda: race_cancelled,
        )
    assert [_encoder_flag(c) for c in race_calls if _encoder_flag(c)] == ["h264_videotoolbox"]


def test_mid_export_mux_failure_never_triggers_encoder_fallback(tmp_path: Path) -> None:
    ws = _setup_timeline_ws(tmp_path / "ep_mux_fail", duration_sec=70.0)
    calls: list[list[str]] = []

    def _fail_mux(args: list[str], _enc: str, _idx: int) -> bool:
        return "-c:a" in args and "aac" in args

    with pytest.raises(CodedValueError) as exc_info:
        svc.render_project_video(
            ws,
            options=svc.VideoRenderOptions(preset_id="youtube_1080p"),
            probe=_HW_WITH_SW_PROBE,
            runner=_recording_runner(calls, should_fail=_fail_mux),
            ffmpeg_bin="/usr/bin/ffmpeg",
        )
    assert exc_info.value.code == "video_render_failed"
    assert all(_encoder_flag(c) != "libopenh264" for c in calls)


def test_social_clip_fallback_syncs_sidecar_and_isolates_cancel_and_mux(tmp_path: Path) -> None:
    ws = _setup_timeline_ws(tmp_path / "ep_social", duration_sec=30.0, captions_enabled=True)
    calls: list[list[str]] = []
    res = svc.render_project_social_clip(
        ws,
        clip_id="clip_fb",
        start_sec=2.0,
        end_sec=12.0,
        options=svc.SocialClipRenderOptions(
            preset_id="social_vertical", burn_captions=True, write_sidecar=True
        ),
        probe=_HW_WITH_SW_PROBE,
        runner=_recording_runner(calls, should_fail=lambda _a, enc, _i: enc == "h264_videotoolbox"),
        ffmpeg_bin="/usr/bin/ffmpeg",
    )
    assert res.encoder_used == "libopenh264"
    assert res.warnings == (_ENCODER_CHANGED,)
    sidecar = json.loads((ws.path.parent / "export/clips/clip_fb.json").read_text(encoding="utf-8"))
    assert sidecar["encoder"]["encoder_name"] == "libopenh264"
    assert sidecar["encoder"]["tier"] == "openh264"
    assert [_encoder_flag(c) for c in calls if _encoder_flag(c)] == [
        "h264_videotoolbox",
        "libopenh264",
        "copy",
    ]

    mux_calls: list[list[str]] = []
    with pytest.raises(CodedValueError) as exc_info:
        svc.render_project_social_clip(
            ws,
            clip_id="clip_mux_err",
            start_sec=2.0,
            end_sec=12.0,
            options=svc.SocialClipRenderOptions(preset_id="social_vertical"),
            probe=_HW_WITH_SW_PROBE,
            runner=_recording_runner(mux_calls, should_fail=lambda a, _e, _i: "-c:a" in a),
            ffmpeg_bin="/usr/bin/ffmpeg",
        )
    assert exc_info.value.code == "video_render_failed"
    assert all(_encoder_flag(c) != "libopenh264" for c in mux_calls)

    cancel_calls: list[list[str]] = []
    with pytest.raises(CancelledProgress):
        svc.render_project_social_clip(
            ws,
            clip_id="clip_cancel",
            start_sec=2.0,
            end_sec=12.0,
            options=svc.SocialClipRenderOptions(preset_id="social_vertical"),
            probe=_HW_WITH_SW_PROBE,
            runner=_recording_runner(cancel_calls),
            ffmpeg_bin="/usr/bin/ffmpeg",
            cancel_check=lambda: True,
        )
    assert cancel_calls == []


def test_one_word_cut_reexport_reuses_untouched_chunks(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ep_word_cut"
    ws = _setup_timeline_ws(ws_dir, duration_sec=150.0, captions_enabled=True)
    cold_calls: list[list[str]] = []
    r1 = svc.render_project_video(
        ws,
        options=svc.VideoRenderOptions(preset_id="youtube_1080p"),
        probe=_SW_ONLY_PROBE,
        runner=_recording_runner(cold_calls),
        ffmpeg_bin="/usr/bin/ffmpeg",
    )
    assert (r1.total_chunks, r1.cache_hits, r1.chunks_rendered) == (3, 0, 3)

    # Remove the single filler word inside chunk 1 [60..120), leaving chunks 0 and 2 untouched.
    ws.project.transcript_data.per_track[0].words = [
        TranscriptWord(text="Opening", start=5.0, end=5.4),
        TranscriptWord(text="Closing", start=130.0, end=130.4),
    ]
    save_project(ws.project, ws.path)
    ws_edit1 = ProjectWorkspace.open(ws.path)
    edit1_calls: list[list[str]] = []
    r2 = svc.render_project_video(
        ws_edit1,
        options=svc.VideoRenderOptions(preset_id="youtube_1080p"),
        probe=_SW_ONLY_PROBE,
        runner=_recording_runner(edit1_calls),
        ffmpeg_bin="/usr/bin/ffmpeg",
    )
    assert (r2.total_chunks, r2.cache_hits, r2.chunks_rendered) == (3, 2, 1)
    assert len([c for c in edit1_calls if _encoder_flag(c) == "libopenh264"]) == 1

    # Trimming tail duration inside chunk 2 reuses chunks 0 and 1 cleanly.
    ws_edit1.project.timeline.duration_sec = 149.5
    ws_edit1.project.timeline.clips[0].source_end = 149.5
    ws_edit1.project.timeline.program.shots[0].end = 149.5
    ws_edit1.project.sources[0].duration_sec = 149.5
    ws_edit1.project.sources[1].duration_sec = 149.5
    assert ws_edit1.project.sources[1].video is not None
    ws_edit1.project.sources[1].video.duration_sec = 149.5
    save_project(ws_edit1.project, ws_edit1.path)
    ws_trim = ProjectWorkspace.open(ws_edit1.path)
    trim_calls: list[list[str]] = []
    r3 = svc.render_project_video(
        ws_trim,
        options=svc.VideoRenderOptions(preset_id="youtube_1080p"),
        probe=_SW_ONLY_PROBE,
        runner=_recording_runner(trim_calls),
        ffmpeg_bin="/usr/bin/ffmpeg",
    )
    assert (r3.total_chunks, r3.cache_hits, r3.chunks_rendered) == (3, 2, 1)


_LATE = LateAfterSleepError(["ffmpeg"], 1800.0)
_HUNG = process.TimeoutExpired(["ffmpeg"], 1800.0)
_SLEPT = SleptDuringRunError(1, ["ffmpeg"])


def _render_with_failures(
    tmp_path: Path, failures: Sequence[Exception], *, clip: bool
) -> tuple[str, list[str]]:
    """The encoder that made the file, and the one of each run, where the first runs fail."""
    ws = _setup_timeline_ws(tmp_path / "ep", duration_sec=130.0)
    calls: list[list[str]] = []
    left = list(failures)

    def fail(args: list[str], _enc: str, _idx: int) -> None:
        assert not Path(args[-1]).exists()  # FFmpeg refuses to write over a file
        if left:
            Path(args[-1]).write_bytes(b"half")
            raise left.pop(0)

    service = svc.VideoRenderService(
        probe=_HW_WITH_SW_PROBE, runner=_recording_runner(calls, on_call=fail), ffmpeg_bin="ffmpeg"
    )
    if clip:
        made = service.render_project_social_clip(ws, clip_id="best", start_sec=1.0, end_sec=9.0)
        return made.encoder_used, [enc for args in calls if (enc := _encoder_flag(args)) != "copy"]
    done = service.render_project_video(ws)
    return done.encoder_used, [enc for args in calls if (enc := _encoder_flag(args)) != "copy"]


@pytest.mark.parametrize("clip", [False, True])
@pytest.mark.parametrize("failure", [_LATE, _SLEPT])
def test_a_piece_that_sleep_may_have_stopped_is_tried_again_first(
    tmp_path: Path, failure: Exception, clip: bool
) -> None:
    used, runs = _render_with_failures(tmp_path, [failure], clip=clip)
    assert used == "h264_videotoolbox"
    assert runs == ["h264_videotoolbox"] * (2 if clip else 4)


@pytest.mark.parametrize("failure", [_LATE, _SLEPT])
def test_a_second_failure_goes_on_to_the_next_encoder(tmp_path: Path, failure: Exception) -> None:
    used, runs = _render_with_failures(tmp_path, [failure, failure], clip=False)
    assert used == "libopenh264"
    assert runs == ["h264_videotoolbox"] * 2 + ["libopenh264"] * 3


def test_an_encoder_that_hangs_without_sleep_is_not_waited_for_twice(tmp_path: Path) -> None:
    used, runs = _render_with_failures(tmp_path, [_HUNG], clip=False)
    assert used == "libopenh264"
    assert runs == ["h264_videotoolbox"] + ["libopenh264"] * 3
