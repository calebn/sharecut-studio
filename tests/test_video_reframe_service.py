"""Tests for the auto framing and caption text services."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_encoder_tier import probe_video_encoder_tier
from podcast_mcp.engines.video_face_yunet import FaceDetection, FaceLandmarks, Point2D
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_reframe import ReframeConfig, SampledFrameDetections
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CaptionSettings,
    Clip,
    EpisodeProject,
    Program,
    Shot,
    SourceRecording,
    Track,
    Transcript,
    TranscriptWord,
    VideoStreamInfo,
    save_project,
)
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.models.video import CameraSync, MediaStorage
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import _video_reframe_sample as sample_mod
from podcast_mcp.services.media.video_reframe import (
    auto_reframe_camera,
    render_project_captions,
)
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.model_missing import ModelMissing


def _face(
    eye_x: float,
    eye_y: float,
    *,
    width: float = 0.16,
    height: float = 0.24,
    score: float = 0.95,
) -> FaceDetection:
    return FaceDetection(
        x=max(0.0, eye_x - 0.5 * width),
        y=max(0.0, eye_y - 0.3 * height),
        width=width,
        height=height,
        score=score,
        landmarks=FaceLandmarks(
            right_eye=Point2D(max(0.0, eye_x - 0.03), eye_y),
            left_eye=Point2D(min(1.0, eye_x + 0.03), eye_y),
            nose_tip=Point2D(eye_x, min(1.0, eye_y + 0.04)),
            right_mouth=Point2D(max(0.0, eye_x - 0.025), min(1.0, eye_y + 0.08)),
            left_mouth=Point2D(min(1.0, eye_x + 0.025), min(1.0, eye_y + 0.08)),
        ),
    )


def _seed_video_project(project: EpisodeProject, *, include_video: bool = True) -> None:
    project.sources.append(
        SourceRecording(
            id="lead",
            path="raw/lead.wav",
            speaker="Host",
            duration_sec=10.0,
            sample_rate=48000,
            channels=1,
        )
    )
    project.timeline.tracks.append(
        Track(
            id="host",
            label="Host",
            speaker="Host",
            media=MediaAsset(path="raw/lead.wav", duration_sec=10.0),
        )
    )
    project.timeline.clips.append(
        Clip(
            id="c1",
            track_id="host",
            source_id="lead",
            source_start=1.0,
            source_end=6.0,
            timeline_start=0.0,
        )
    )
    project.transcripts.append(
        Transcript(
            track_id="host",
            source_id="lead",
            words=[
                TranscriptWord(text="Trimmed", start=0.2, end=0.5),
                TranscriptWord(text="away", start=0.5, end=0.9),
                TranscriptWord(text="hello", start=1.2, end=1.6),
                TranscriptWord(text="RedactedSecret", start=1.62, end=1.68, ignored=True),
                TranscriptWord(text="world", start=1.7, end=2.2),
                TranscriptWord(text="from", start=3.2, end=3.5),
                TranscriptWord(text="ShareCut", start=3.6, end=4.1),
            ],
        )
    )
    if not include_video:
        return
    project.sources.append(
        SourceRecording(
            id="cam1_src",
            path="raw/video/cam1.mov",
            duration_sec=10.0,
            video=VideoStreamInfo(
                codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=10.0
            ),
        )
    )
    project.timeline.cameras.append(
        Camera(
            id="cam1",
            label="Main",
            follows_track_id="host",
            media=[CameraMedia(id="cam1_m1", source_id="cam1_src")],
        )
    )
    project.timeline.cameras.append(Camera(id="cam_nometa", label="Empty", follows_track_id="host"))
    project.timeline.program = Program(shots=[Shot(id="s1", start=0.0, end=5.0, cam="cam1")])


def _workspace(tmp_path: Path, *, include_video: bool = True) -> ProjectWorkspace:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(tmp_path / "ep")
    submit_system_mutation(
        ws,
        "seed",
        lambda p: _seed_video_project(p, include_video=include_video),
        mode="mutate",
        client_id="system:test",
    )
    return ws


def test_audio_only_sovereignty_refuses_all_operations(tmp_path: Path) -> None:
    ws = _workspace(tmp_path, include_video=False)
    calls: list[Any] = [
        lambda: auto_reframe_camera(ws, camera_id="cam1", detections=[]),
        lambda: render_project_captions(ws),
    ]
    for call in calls:
        with pytest.raises(CodedValueError) as exc:
            call()
        assert exc.value.code == "project_has_no_video"
        assert str(exc.value) == "This project has no video."


def test_auto_reframe_headroom_outliers_and_two_face_split(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    # Single-face headroom + 1 extreme false-positive outlier across 5 sampled frames
    frames = [
        SampledFrameDetections(0.0, (_face(0.32, 0.38),)),
        SampledFrameDetections(0.5, (_face(0.33, 0.39),)),
        SampledFrameDetections(1.0, (_face(0.31, 0.37),)),
        SampledFrameDetections(1.5, (_face(0.32, 0.38),)),
        SampledFrameDetections(2.0, (_face(0.95, 0.85),)),  # MAD outlier rejected
    ]
    res = auto_reframe_camera(ws, camera_id="cam1", detections=frames, aspect="9:16")
    assert res.source == "face" and not res.split_recommended
    assert res.outlier_count == 1
    assert res.face_frames == 5 and res.sampled_frames == 5 and res.face_count_median == 1
    assert abs(res.cx - 0.32) < 0.03
    assert res.pixel_crop["width"] % 2 == 0 and res.pixel_crop["height"] % 2 == 0
    assert res.to_dict()["pixel_crop"] == res.pixel_crop
    assert ws.project.timeline.cameras[0].framing is None  # it only computes

    # 3+ unsorted faces: largest two sorted first by (area, score), not input order
    unsorted_three = [
        SampledFrameDetections(
            0.0,
            (
                _face(0.10, 0.35, width=0.08, height=0.10, score=0.70),  # tiny distract
                _face(0.20, 0.35, width=0.20, height=0.28, score=0.95),  # major left
                _face(0.80, 0.35, width=0.19, height=0.27, score=0.93),  # major right
            ),
        ),
        SampledFrameDetections(
            0.5,
            (
                _face(0.10, 0.35, width=0.08, height=0.10, score=0.70),
                _face(0.20, 0.35, width=0.20, height=0.28, score=0.95),
                _face(0.80, 0.35, width=0.19, height=0.27, score=0.93),
            ),
        ),
        SampledFrameDetections(
            1.0,
            (
                _face(0.10, 0.35, width=0.08, height=0.10, score=0.70),
                _face(0.20, 0.35, width=0.20, height=0.28, score=0.95),
                _face(0.80, 0.35, width=0.19, height=0.27, score=0.93),
            ),
        ),
    ]
    multi3 = auto_reframe_camera(ws, camera_id="cam1", detections=unsorted_three, aspect="9:16")
    assert multi3.split_recommended and multi3.outlier_count == 0

    # Rotated 90deg mobile portrait camera (1920x1080 coded -> 1080x1920 display)
    # 2 comparable speakers too wide for 9:16 -> split_recommended=True

    def rotate_cam(project: EpisodeProject) -> None:
        src = project.source_by_id("cam1_src")
        assert src is not None and src.video is not None
        src.video.rotation = 90

    submit_system_mutation(ws, "rotate", rotate_cam, mode="mutate", client_id="t")
    rot_res = auto_reframe_camera(
        ws,
        camera_id="cam1",
        detections=[SampledFrameDetections(0.0, (_face(0.5, 0.35),))],
        aspect="9:16",
    )
    assert rot_res.pixel_crop["width"] == 1080 and rot_res.pixel_crop["height"] == 1920
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    two_speaker = [
        SampledFrameDetections(0.0, (_face(0.15, 0.35), _face(0.85, 0.36))),
        SampledFrameDetections(0.5, ()),  # zero faces frame skipped cleanly
    ]
    dry = auto_reframe_camera(
        ws,
        camera_id="cam1",
        detections=two_speaker,
        aspect="9:16",
        config=ReframeConfig(eye_line_ratio=0.35),
    )
    assert dry.split_recommended and dry.face_frames == 1

    # 2 close speakers that DO fit in 4:5
    close_two = [SampledFrameDetections(0.0, (_face(0.42, 0.35), _face(0.58, 0.35)))]
    fit = auto_reframe_camera(ws, camera_id="cam1", detections=close_two, aspect="4:5")
    assert fit.aspect == "4:5" and not fit.split_recommended


def _caption_words(srt: str) -> int:
    """How many words *srt* shows: every line after a cue's number and times."""
    return sum(len(" ".join(cue.splitlines()[2:]).split()) for cue in srt.split("\n\n"))


def test_captions_render_ass_srt_and_vtt(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    default_ass = render_project_captions(ws, fmt="ass", aspect="16:9")
    assert "Style: Default," in default_ass.text and "RedactedSecret" not in default_ass.text

    def style_captions(project: EpisodeProject) -> None:
        project.timeline.program.captions = CaptionSettings(enabled=True, style_id="PodcastBold")

    submit_system_mutation(ws, "style", style_captions, mode="mutate", client_id="t")

    ass_plain = render_project_captions(ws, fmt="ass", aspect="16:9")
    ass_kar = render_project_captions(
        ws, fmt="ass", aspect="9:16", width=1080, height=1920, highlight_active_word=True
    )
    srt = render_project_captions(ws, fmt="srt")
    vtt = render_project_captions(ws, fmt="vtt")

    # Source clip kept [1.0, 6.0) -> "Trimmed" & "away" (0.2..0.9) and ignored word dropped!
    assert _caption_words(srt.text) == 4 and srt.cue_count >= 1
    assert "hello" in ass_plain.text and "Trimmed" not in ass_plain.text
    assert "RedactedSecret" not in ass_plain.text
    assert "RedactedSecret" not in srt.text and "RedactedSecret" not in vtt.text
    assert "Style: Default," in ass_plain.text
    assert r"{\1c&H" in ass_kar.text
    assert "-->" in srt.text and "world" in srt.text
    assert vtt.text.startswith("WEBVTT\n") and "ShareCut" in vtt.text

    # Also cover transcript run mapped via track timeline clips fallback (source_id=None)
    def add_untagged_transcript(project: EpisodeProject) -> None:
        project.timeline.clips = [c for c in project.timeline.clips if c.id != "c1"]
        project.transcripts[0].source_id = None

    submit_system_mutation(ws, "untag", add_untagged_transcript, mode="mutate", client_id="t")
    assert _caption_words(render_project_captions(ws, fmt="srt").text) == 6


def test_reframe_and_captions_hostile_inputs_fail_cleanly(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    bad_obj: Any = 123
    bad_fmt: Any = "ttml"
    bad_int: Any = 1
    hostile: list[Any] = [
        lambda: auto_reframe_camera(ws, camera_id="", detections=[]),
        lambda: auto_reframe_camera(ws, camera_id="missing_cam", detections=[]),
        lambda: auto_reframe_camera(ws, camera_id="cam1", detections=[], aspect=bad_int),
        lambda: auto_reframe_camera(ws, camera_id="cam1", detections=[], config=bad_obj),
        lambda: auto_reframe_camera(ws, camera_id="cam_nometa", detections=[]),
        lambda: render_project_captions(ws, fmt=bad_fmt),
        lambda: render_project_captions(ws, aspect=bad_int),
        lambda: render_project_captions(ws, highlight_active_word=bad_int),
    ]
    for fn in hostile:
        with pytest.raises(CodedValueError):
            fn()


def _render_synthetic_mp4(
    eng: FFmpegEngine,
    encoder: str,
    dest: Path,
    *,
    width: int,
    height: int,
    duration_sec: float = 1.0,
    rotate: int | None = None,
) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    input_opts = (
        ["-noautorotate", "-display_rotation:v:0", str(rotate)] if rotate is not None else []
    )
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            *input_opts,
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={width}x{height}:r=15:d={duration_sec}",
            "-c:v",
            encoder,
            "-pix_fmt",
            "yuv420p",
            str(dest),
        ],
        check=True,
        timeout=30,
    )


def test_auto_reframe_camera_real_ffmpeg_frame_sampling(
    tmp_path: Path,
) -> None:
    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    live_probe = probe_video_encoder_tier(eng)
    if live_probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")
    encoder = live_probe.encoder or "libopenh264"

    ws = _workspace(tmp_path / "ep_live")
    raw_cam = ws.path.parent / "raw/video/cam1.mp4"
    _render_synthetic_mp4(eng, encoder, raw_cam, width=320, height=240, duration_sec=1.0)
    cam_src = ws.project.source_by_id("cam1_src")
    assert cam_src is not None and cam_src.video is not None
    cam_src.path = "raw/video/cam1.mp4"
    cam_src.duration_sec = 1.0
    cam_src.video.width = 320
    cam_src.video.height = 240
    cam_src.video.rotation = 0
    cam_src.video.duration_sec = 1.0
    save_project(ws.project, ws.path)

    seen_shapes: list[tuple[int, ...]] = []

    def _detect_offcenter(frame_bgr: np.ndarray) -> tuple[FaceDetection, ...]:
        assert isinstance(frame_bgr, np.ndarray)
        assert frame_bgr.dtype == np.uint8
        assert frame_bgr.ndim == 3 and frame_bgr.shape[2] == 3
        assert float(frame_bgr.std()) > 1.0
        seen_shapes.append(frame_bgr.shape)
        return (_face(0.25, 0.36),)

    res = auto_reframe_camera(
        ws,
        camera_id="cam1",
        detections=(),
        aspect="9:16",
        face_detector=_detect_offcenter,
    )
    assert seen_shapes == [(240, 320, 3)] * 9
    assert res.source == "yunet"
    assert res.sampled_frames == 9
    assert res.face_frames == 9
    assert abs(res.cx - 0.25) < 0.04

    # Real 90-degree displaymatrix-rotated MP4 yields portrait display-oriented BGR frames (H > W).
    from podcast_mcp.engines.video_probe_parser import parse_video_probe_payload

    ws_rot = _workspace(tmp_path / "ep_rot")
    rot_cam = ws_rot.path.parent / "raw/video/cam1.mp4"
    _render_synthetic_mp4(eng, encoder, rot_cam, width=320, height=180, duration_sec=1.0, rotate=90)
    probe_meta = parse_video_probe_payload(eng.probe_video_json(rot_cam))
    assert probe_meta.rotation_deg == 90
    assert (probe_meta.coded_width, probe_meta.coded_height) == (320, 180)
    assert (probe_meta.display_width, probe_meta.display_height) == (180, 320)
    rot_src = ws_rot.project.source_by_id("cam1_src")
    assert rot_src is not None
    rot_src.path = "raw/video/cam1.mp4"
    rot_src.duration_sec = 1.0
    rot_src.video = VideoStreamInfo(
        codec="h264",
        width=probe_meta.coded_width,
        height=probe_meta.coded_height,
        fps_num=15,
        fps_den=1,
        duration_sec=1.0,
        rotation=probe_meta.rotation_deg,
    )
    save_project(ws_rot.project, ws_rot.path)
    rot_shapes: list[tuple[int, ...]] = []

    def _detect_portrait(frame_bgr: np.ndarray) -> tuple[FaceDetection, ...]:
        rot_shapes.append(frame_bgr.shape)
        return (_face(0.68, 0.34),)

    rot_res = auto_reframe_camera(
        ws_rot,
        camera_id="cam1",
        detections=(),
        aspect="1:1",
        face_detector=_detect_portrait,
    )
    assert rot_shapes == [(probe_meta.display_height, probe_meta.display_width, 3)] * 9
    assert rot_res.source == "yunet"
    assert rot_res.cx == 0.5
    assert rot_res.cy < 0.45

    # Caller-supplied detections bypass frame sampling & YuNet completely.
    def _never_called(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("sampler/detector must not run when detections are supplied")

    explicit = auto_reframe_camera(
        ws,
        camera_id="cam1",
        detections=[SampledFrameDetections(0.0, (_face(0.75, 0.38),))],
        aspect="9:16",
        frame_sampler=_never_called,
        face_detector=_never_called,
    )
    assert explicit.source == "face"
    assert abs(explicit.cx - 0.75) < 0.04


def test_auto_reframe_camera_needs_the_face_model_and_falls_back_on_unreadable_video(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PODCAST_MCP_YUNET_MODEL", raising=False)
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path / "cache"))

    ws = _workspace(tmp_path / "ep_fallback")
    raw_cam = ws.path.parent / "raw/video/cam1.mp4"
    raw_cam.parent.mkdir(parents=True, exist_ok=True)
    raw_cam.write_bytes(b"not a valid mp4 container")
    fb_src = ws.project.source_by_id("cam1_src")
    assert fb_src is not None
    fb_src.path = "raw/video/cam1.mp4"
    save_project(ws.project, ws.path)

    # Without the model there is no guess: the caller offers the download.
    with pytest.raises(ModelMissing) as missing:
        auto_reframe_camera(ws, camera_id="cam1", aspect="9:16")
    assert missing.value.id == "video-faces"

    # A model that does not load says so.
    broken = tmp_path / "broken.onnx"
    broken.write_bytes(b"not onnx")
    monkeypatch.setenv("PODCAST_MCP_YUNET_MODEL", str(broken))
    with pytest.raises(CodedValueError) as invalid:
        auto_reframe_camera(
            ws,
            camera_id="cam1",
            aspect="9:16",
            frame_sampler=lambda _p, _t, _s: ((0.0, np.zeros((16, 16, 3), dtype=np.uint8)),),
        )
    assert invalid.value.code == "face_model_invalid"

    # Corrupt video bytes fail closed even when a detector callable is present.
    bad_media = auto_reframe_camera(
        ws,
        camera_id="cam1",
        detections=(),
        aspect="9:16",
        face_detector=lambda _frame: (_face(0.2, 0.3),),
    )
    assert bad_media.source == "fallback"

    # Uncontained traversal media path refuses read and falls back cleanly.
    outside = tmp_path / "outside/secret.mp4"
    outside.parent.mkdir(parents=True, exist_ok=True)
    outside.write_bytes(b"outside")
    fb_src = ws.project.source_by_id("cam1_src")
    assert fb_src is not None
    fb_src.path = "../outside/secret.mp4"
    save_project(ws.project, ws.path)
    traversed = auto_reframe_camera(
        ws,
        camera_id="cam1",
        detections=(),
        aspect="9:16",
        face_detector=lambda _frame: (_face(0.2, 0.3),),
    )
    assert traversed.source == "fallback"

    # Sampler helpers & hook validation fail with CodedValueError.
    assert sample_mod.sample_timestamps(0.0, 5) == (0.0,)
    assert sample_mod.bounded_sample_dimensions(1920, 1080) == (640, 360)
    assert sample_mod.bounded_sample_dimensions(1080, 1920) == (360, 640)
    bad_sampler: Any = "not-callable"
    bad_detector: Any = 123
    bad_path: Any = True
    for bad_call in (
        lambda: sample_mod.sample_timestamps(10.0, sample_count=bad_path),
        lambda: sample_mod.bounded_sample_dimensions(0, 100),
        lambda: auto_reframe_camera(ws, camera_id="cam1", frame_sampler=bad_sampler),
        lambda: auto_reframe_camera(ws, camera_id="cam1", face_detector=bad_detector),
    ):
        with pytest.raises(CodedValueError):
            bad_call()


def _two_file_camera(tmp_path: Path) -> ProjectWorkspace:
    """A camera whose first file plays in shot s1 and whose second plays in s2, from outside."""
    ws = _workspace(tmp_path)
    project = ws.project
    camera = project.timeline.cameras[0]
    clip = project.timeline.clips[0]
    clip.source_start, clip.source_end = 0.0, 10.0
    camera.media.clear()
    # The clock of the second file starts at 20 s; FFmpeg seeks from the start of the file.
    for name, clock in (("one", 0.0), ("two", 20.0)):
        original = tmp_path / "card" / f"{name}.mp4"
        original.parent.mkdir(exist_ok=True)
        original.write_bytes(name.encode())
        project.sources.append(
            SourceRecording(
                id=name,
                path=str(original),
                duration_sec=5.0,
                video=VideoStreamInfo(
                    codec="h264",
                    width=1920,
                    height=1080,
                    fps_num=30,
                    fps_den=1,
                    duration_sec=5.0,
                    start_pts_sec=clock,
                ),
                storage=MediaStorage(
                    mode="reference", quick_fp=compute_quick_fp(original).digest, size_bytes=3
                ),
            )
        )
        camera.media.append(
            CameraMedia(
                id=f"m_{name}",
                source_id=name,
                sync=[
                    CameraSync(
                        id=f"sync_{name}",
                        lead_source_id="lead",
                        offset_sec=clock and clock - 5.0,
                        method="manual",
                        confidence=1.0,
                    )
                ],
            )
        )
    project.timeline.program = Program(
        shots=[
            Shot(id="s1", start=0.0, end=5.0, cam="cam1"),
            Shot(id="s2", start=6.0, end=8.0, cam="cam1"),
        ]
    )
    save_project(project, ws.path)
    return ws


@pytest.mark.parametrize(("shot_id", "files"), [("s2", {"two"}), (None, {"one", "two"})])
def test_auto_reframe_looks_where_the_shot_or_the_show_shows_the_camera(
    shot_id: str | None, files: set[str], tmp_path: Path
) -> None:
    ws = _two_file_camera(tmp_path)
    seen: list[tuple[str, float]] = []

    def sampler(path: Path, seconds: Any, size: tuple[int, int]) -> Any:
        assert size == (640, 360)
        seen.extend((path.stem, at) for at in seconds)
        return [(at, np.zeros((360, 640, 3), dtype=np.uint8)) for at in seconds]

    found = auto_reframe_camera(
        ws,
        camera_id="cam1",
        shot_id=shot_id,
        frame_sampler=sampler,
        face_detector=lambda _frame: (_face(0.3, 0.4),),
    )
    assert {name for name, _at in seen} == files
    assert found.source == "yunet" and found.sampled_frames == len(seen)
    if shot_id:
        assert all(1.0 < at < 3.0 for _name, at in seen)  # 6 to 8 s of the show


def test_auto_reframe_refuses_a_shot_of_another_camera(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    with pytest.raises(CodedValueError) as refused:
        auto_reframe_camera(ws, camera_id="cam1", shot_id="nope", detections=[])
    assert refused.value.code == "shot_not_found"
