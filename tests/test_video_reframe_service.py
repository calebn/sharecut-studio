"""Tests for the Format 2.22 video reframe, auto-reframe, and captions service."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_encoder_tier import probe_video_encoder_tier
from podcast_mcp.engines.video_face_yunet import FaceDetection, FaceLandmarks, Point2D
from podcast_mcp.engines.video_reframe import ReframeConfig, SampledFrameDetections
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    Clip,
    EpisodeProject,
    FrameBox,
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
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import _video_reframe_sample as sample_mod
from podcast_mcp.services.media.video_reframe import (
    auto_reframe_camera,
    configure_program_captions,
    render_project_captions,
    set_camera_reframe,
    set_shot_reframe,
)
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError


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
        lambda: set_camera_reframe(
            ws, camera_id="cam1", framing=FrameBox(aspect="9:16", cx=0.5, cy=0.5, zoom=1.0)
        ),
        lambda: set_shot_reframe(
            ws, shot_id="s1", framing=FrameBox(aspect="9:16", cx=0.5, cy=0.5, zoom=1.0)
        ),
        lambda: auto_reframe_camera(ws, camera_id="cam1", detections=[]),
        lambda: configure_program_captions(ws, enabled=True),
        lambda: render_project_captions(ws),
    ]
    for call in calls:
        with pytest.raises(CodedValueError) as exc:
            call()
        assert exc.value.code == "no_video"
        assert str(exc.value) == "This project has no video."


def test_set_camera_and_shot_reframe_save_clear_and_undo(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    cam_res = set_camera_reframe(
        ws, camera_id="cam1", framing={"aspect": "9:16", "cx": 0.42, "cy": 0.36, "zoom": 1.25}
    )
    assert cam_res.to_dict()["cx"] == 0.42 and not cam_res.cleared
    assert ws.project.timeline.cameras[0].framing_default == FrameBox(
        aspect="9:16", cx=0.42, cy=0.36, zoom=1.25
    )

    cleared = set_camera_reframe(ws, camera_id="cam1", framing=None)
    assert cleared.cleared and ws.project.timeline.cameras[0].framing_default is None
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert ws.project.timeline.cameras[0].framing_default is not None
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.redo()
    assert ws.project.timeline.cameras[0].framing_default is None

    # Shot framing via FrameBox, dict of aspects, partial clear, and full clear
    s1 = set_shot_reframe(
        ws, shot_id="s1", framing=FrameBox(aspect="1:1", cx=0.55, cy=0.4, zoom=1.1)
    )
    assert s1.aspect == "1:1"
    s2 = set_shot_reframe(
        ws,
        shot_id="s1",
        framing={
            "9:16": {"aspect": "9:16", "cx": 0.3, "cy": 0.35, "zoom": 1.0},
            "1:1": FrameBox(aspect="1:1", cx=0.5, cy=0.5, zoom=1.0),
            "16:9": FrameBox(aspect="16:9", cx=0.5, cy=0.5, zoom=1.0),
        },
    )
    assert s2.aspect == "16:9"
    assert set((ws.project.timeline.program.shots[0].framing or {}).keys()) == {
        "9:16",
        "1:1",
        "16:9",
    }

    partial = set_shot_reframe(ws, shot_id="s1", framing=None, aspect="9:16")
    assert partial.cleared
    assert list((ws.project.timeline.program.shots[0].framing or {}).keys()) == ["1:1", "16:9"]
    full_clear = set_shot_reframe(ws, shot_id="s1", framing=None)
    assert full_clear.cleared and ws.project.timeline.program.shots[0].framing is None
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert "16:9" in (ws.project.timeline.program.shots[0].framing or {})
    assert project_invariant_violations(ProjectWorkspace.open(ws.path).project) == []


def test_auto_reframe_headroom_outliers_two_face_split_and_dry_run(tmp_path: Path) -> None:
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
    assert res.source == "face" and res.applied and not res.split_recommended
    assert res.outlier_count == 1
    assert res.face_frames == 5 and res.sampled_frames == 5 and res.face_count_median == 1
    assert abs(res.cx - 0.32) < 0.03
    assert res.pixel_crop["width"] % 2 == 0 and res.pixel_crop["height"] % 2 == 0
    assert res.to_dict()["pixel_crop"] == res.pixel_crop
    assert ws.project.timeline.cameras[0].framing_default is not None
    assert project_invariant_violations(ws.project) == []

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
    multi3 = auto_reframe_camera(
        ws, camera_id="cam1", detections=unsorted_three, aspect="9:16", apply_to_camera=False
    )
    assert multi3.split_recommended and multi3.outlier_count == 0

    # Rotated 90deg mobile portrait camera (1920x1080 coded -> 1080x1920 display)
    # 2 comparable speakers too wide for 9:16 -> split_recommended=True, dry-run apply_to_camera=False
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert ws.project.timeline.cameras[0].framing_default is None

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
        apply_to_camera=False,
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
        apply_to_camera=False,
    )
    assert dry.split_recommended and not dry.applied and dry.face_frames == 1
    assert ws.project.timeline.cameras[0].framing_default is None

    # 2 close speakers that DO fit in 16:9 + 4:5 dry-run
    close_two = [SampledFrameDetections(0.0, (_face(0.42, 0.35), _face(0.58, 0.35)))]
    fit = auto_reframe_camera(
        ws, camera_id="cam1", detections=close_two, aspect="4:5", apply_to_camera=False
    )
    assert fit.aspect == "4:5" and not fit.split_recommended


def test_captions_configure_render_ass_srt_vtt_and_digest(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    default_ass = render_project_captions(ws, fmt="ass", aspect="16:9")
    assert "Style: Default," in default_ass.text and "RedactedSecret" not in default_ass.text

    cfg_res = configure_program_captions(ws, enabled=True, style_id="PodcastBold", max_lines=2)
    assert cfg_res.to_dict() == {"enabled": True, "style_id": "PodcastBold", "max_lines": 2}
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert ws.project.timeline.program.captions.enabled is False
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.redo()

    ass_plain = render_project_captions(ws, fmt="ass", aspect="16:9")
    ass_kar = render_project_captions(
        ws, fmt="ass", aspect="9:16", width=1080, height=1920, highlight_active_word=True
    )
    srt = render_project_captions(ws, fmt="srt")
    vtt = render_project_captions(ws, fmt="vtt")

    # Source clip kept [1.0, 6.0) -> "Trimmed" & "away" (0.2..0.9) and ignored word dropped!
    assert ass_plain.word_count == 4 and ass_plain.cue_count >= 1
    assert "hello" in ass_plain.text and "Trimmed" not in ass_plain.text
    assert "RedactedSecret" not in ass_plain.text
    assert "RedactedSecret" not in srt.text and "RedactedSecret" not in vtt.text
    assert "Style: PodcastBold," in ass_plain.text
    assert r"{\k" in ass_kar.text
    assert "-->" in srt.text and "world" in srt.text
    assert vtt.text.startswith("WEBVTT\n") and "ShareCut" in vtt.text
    assert len(ass_plain.captions_digest) == 64
    assert ass_plain.to_dict()["fmt"] == "ass"

    # Also cover transcript run mapped via track timeline clips fallback (source_id=None)
    def add_untagged_transcript(project: EpisodeProject) -> None:
        project.timeline.clips = [c for c in project.timeline.clips if c.id != "c1"]
        project.transcripts[0].source_id = None

    submit_system_mutation(ws, "untag", add_untagged_transcript, mode="mutate", client_id="t")
    res_fallback = render_project_captions(ws, fmt="vtt")
    assert res_fallback.word_count == 6


def test_reframe_and_captions_hostile_inputs_fail_cleanly(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    bad_obj: Any = 123
    bad_aspect: Any = "4:5"
    bad_bool: Any = "yes"
    bad_fmt: Any = "ttml"
    bad_int: Any = 1
    hostile: list[Any] = [
        lambda: set_camera_reframe(ws, camera_id="", framing=None),
        lambda: set_camera_reframe(ws, camera_id="missing_cam", framing=None),
        lambda: set_camera_reframe(ws, camera_id="cam1", framing=bad_obj),
        lambda: set_camera_reframe(ws, camera_id="cam1", framing={"aspect": "9:16", "extra": 1}),
        lambda: set_camera_reframe(ws, camera_id="cam1", framing={"aspect": "9:16", "cx": True}),
        lambda: set_camera_reframe(ws, camera_id="cam1", framing={"aspect": "9:16", "cx": 2.0}),
        lambda: set_shot_reframe(ws, shot_id="missing_shot", framing=None),
        lambda: set_shot_reframe(ws, shot_id="s1", framing={}),
        lambda: set_shot_reframe(ws, shot_id="s1", framing=None, aspect=bad_aspect),
        lambda: set_shot_reframe(
            ws,
            shot_id="s1",
            framing=FrameBox(aspect="9:16", cx=0.5, cy=0.5, zoom=1.0),
            aspect="16:9",
        ),
        lambda: set_shot_reframe(
            ws,
            shot_id="s1",
            framing={"9:16": FrameBox(aspect="9:16", cx=0.5, cy=0.5, zoom=1.0)},
            aspect="9:16",
        ),
        lambda: set_shot_reframe(
            ws,
            shot_id="s1",
            framing={"9:16": {"aspect": "1:1", "cx": 0.5, "cy": 0.5, "zoom": 1.0}},
        ),
        lambda: auto_reframe_camera(ws, camera_id="cam1", detections=[], apply_to_camera=bad_bool),
        lambda: auto_reframe_camera(ws, camera_id="cam1", detections=[], aspect=bad_int),
        lambda: auto_reframe_camera(ws, camera_id="cam1", detections=[], config=bad_obj),
        lambda: auto_reframe_camera(ws, camera_id="cam_nometa", detections=[]),
        lambda: auto_reframe_camera(
            ws, camera_id="cam1", detections=[], aspect="4:5", apply_to_camera=True
        ),
        lambda: configure_program_captions(ws, enabled=bad_bool),
        lambda: configure_program_captions(ws, enabled=True, style_id=""),
        lambda: configure_program_captions(ws, enabled=True, style_id="Bad,Style"),
        lambda: configure_program_captions(ws, enabled=True, max_lines=True),
        lambda: configure_program_captions(ws, enabled=True, max_lines=0),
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


def test_auto_reframe_camera_real_ffmpeg_frame_sampling_and_persistence(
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
        apply_to_camera=True,
        face_detector=_detect_offcenter,
    )
    assert seen_shapes == [(240, 320, 3)] * 5
    assert res.source == "yunet"
    assert res.applied is True
    assert res.sampled_frames == 5
    assert res.face_frames == 5
    assert abs(res.cx - 0.25) < 0.04
    persisted = ProjectWorkspace.open(ws.path).project.timeline.cameras[0].framing_default
    assert persisted is not None
    assert persisted.cx == res.cx and persisted.cy == res.cy and persisted.zoom == res.zoom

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
        apply_to_camera=False,
        face_detector=_detect_portrait,
    )
    assert rot_shapes == [(probe_meta.display_height, probe_meta.display_width, 3)] * 5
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
        apply_to_camera=False,
        frame_sampler=_never_called,
        face_detector=_never_called,
    )
    assert explicit.source == "face"
    assert abs(explicit.cx - 0.75) < 0.04


def test_auto_reframe_camera_graceful_fallbacks_and_read_only_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_cache = tmp_path / "nonexistent_cache"
    monkeypatch.delenv("PODCAST_MCP_YUNET_MODEL", raising=False)
    monkeypatch.setattr(sample_mod, "_cache_root", lambda: empty_cache)

    ws = _workspace(tmp_path / "ep_fallback")
    raw_cam = ws.path.parent / "raw/video/cam1.mp4"
    raw_cam.parent.mkdir(parents=True, exist_ok=True)
    raw_cam.write_bytes(b"not a valid mp4 container")
    fb_src = ws.project.source_by_id("cam1_src")
    assert fb_src is not None
    fb_src.path = "raw/video/cam1.mp4"
    save_project(ws.project, ws.path)

    # Missing model fails closed to center fallback and NEVER creates cache directories.
    no_model = auto_reframe_camera(
        ws, camera_id="cam1", detections=(), aspect="9:16", apply_to_camera=False
    )
    assert no_model.source == "fallback"
    assert no_model.cx == 0.5
    assert not empty_cache.exists()

    # Explicit missing model path fails closed cleanly.
    missing_explicit = auto_reframe_camera(
        ws,
        camera_id="cam1",
        detections=(),
        aspect="9:16",
        apply_to_camera=False,
        model_path=tmp_path / "missing_yunet.onnx",
    )
    assert missing_explicit.source == "fallback"

    # Corrupt ONNX weights file fails closed cleanly.
    corrupt_onnx = tmp_path / "corrupt_yunet.onnx"
    corrupt_onnx.write_bytes(b"corrupt onnx bytes")
    bad_model = auto_reframe_camera(
        ws,
        camera_id="cam1",
        detections=(),
        aspect="9:16",
        apply_to_camera=False,
        model_path=corrupt_onnx,
        frame_sampler=lambda _p, _t, _s: ((0.0, np.zeros((16, 16, 3), dtype=np.uint8)),),
    )
    assert bad_model.source == "fallback"

    # Corrupt video bytes fail closed even when a detector callable is present.
    bad_media = auto_reframe_camera(
        ws,
        camera_id="cam1",
        detections=(),
        aspect="9:16",
        apply_to_camera=False,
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
        apply_to_camera=False,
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
        lambda: auto_reframe_camera(ws, camera_id="cam1", model_path=bad_path),
    ):
        with pytest.raises(CodedValueError):
            bad_call()


def test_auto_reframe_camera_fails_closed_on_yunet_inference_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.engines import video_face_yunet as yunet

    class _FakeOrtFail(Exception):
        pass

    class _FakeInput:
        name = "input"

    class _BadRunModel:
        def __init__(self, path: Path, **_kwargs: Any) -> None:
            self.path = path

        def get_inputs(self) -> list[_FakeInput]:
            return [_FakeInput()]

        def run(self, _out: Any, _feed: dict[str, np.ndarray]) -> Any:
            raise _FakeOrtFail("simulated ORT C++ inference failure")

    fake_onnx = tmp_path / "incompatible_yunet.onnx"
    fake_onnx.write_bytes(b"fake-onnx-bytes")
    monkeypatch.setattr(yunet, "OnnxModel", _BadRunModel)

    ws = _workspace(tmp_path / "ep_ort_fail")
    cam_src = ws.project.source_by_id("cam1_src")
    assert cam_src is not None
    cam_src.path = "raw/video/cam1.mp4"
    raw_cam = ws.path.parent / "raw/video/cam1.mp4"
    raw_cam.parent.mkdir(parents=True, exist_ok=True)
    raw_cam.write_bytes(b"placeholder")
    save_project(ws.project, ws.path)

    res = auto_reframe_camera(
        ws,
        camera_id="cam1",
        detections=(),
        aspect="9:16",
        apply_to_camera=False,
        model_path=fake_onnx,
        frame_sampler=lambda _p, _t, _s: ((0.0, np.zeros((16, 16, 3), dtype=np.uint8)),),
    )
    assert res.source == "fallback"
    assert res.cx == 0.5
    assert res.face_frames == 0
