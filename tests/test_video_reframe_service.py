"""Tests for the Format 2.22 video reframe, auto-reframe, and captions service."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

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
)
from podcast_mcp.models.episode import MediaAsset
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media.video_reframe import (
    auto_reframe_camera,
    configure_program_captions,
    render_project_captions,
    set_camera_reframe,
    set_shot_reframe,
)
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
