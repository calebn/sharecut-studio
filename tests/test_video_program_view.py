from __future__ import annotations

import pytest
from tests.video_fixtures import (
    lane_clip,
    lane_project,
    make_camera,
    media_file,
    sync_to,
    talk_project,
)

from podcast_mcp.models import EpisodeProject, Shot, SourceRecording, TimelineComment
from podcast_mcp.models.video import Overlay
from podcast_mcp.services.document.video_probe import (
    ProgramCameraView,
    ProgramOverlayView,
    ProgramShotView,
    ProgramView,
    program_view,
)
from podcast_mcp.services.media.video_program import _check_cameras
from podcast_mcp.util.coded_error import CodedValueError


def _with_unsynced_camera():
    cams = [
        make_camera("camA", [media_file("camA-m0", sync_to("camA-m0"))], wide=True),
        make_camera(
            "camB",
            [media_file("camB-m0", sync_to("camB-m0", confidence=2.0))],
            track_id="track-1",
        ),
    ]
    clips = [lane_clip(f"c{i}", 0.0, 0.0, 30.0, track_id=f"track-{i}") for i in range(2)]
    shots = [Shot(id="s1", start=0.0, end=10.0, cam="camA")]
    return lane_project(clips, cameras=cams, leads=2, shots=shots)


def test_program_view_lists_cameras_in_order_with_synced_flag() -> None:
    view = program_view(_with_unsynced_camera())

    assert isinstance(view, ProgramView)
    assert view.cameras == [
        ProgramCameraView(
            id="camA",
            label="camA",
            follows_track_id="track-0",
            wide=True,
            synced=True,
            media_ids=["camA-m0"],
            synced_media_ids=["camA-m0"],
            proposed_starts={},
            framing=[],
        ),
        ProgramCameraView(
            id="camB",
            label="camB",
            follows_track_id="track-1",
            wide=False,
            synced=False,
            media_ids=["camB-m0"],
            synced_media_ids=[],
            proposed_starts={},
            framing=[],
        ),
    ]


def test_program_view_dump_keeps_default_valued_fields() -> None:
    shot = program_view(talk_project(enabled=False)).model_dump()["shots"][0]

    assert shot["reviewed"] is False
    assert shot["also"] == []
    assert shot["locked_by"] is None
    assert shot["held_by_comment"] is None
    assert shot["reason"] is None or isinstance(shot["reason"], str)


def test_program_view_is_frozen() -> None:
    shot = program_view(talk_project()).shots[0]
    assert isinstance(shot, ProgramShotView)
    try:
        shot.cam = "x"
    except Exception as exc:
        assert type(exc).__name__ == "ValidationError"
    else:
        raise AssertionError("ProgramShotView must be frozen")


def test_program_view_names_overlays_as_the_timeline_draws_them() -> None:
    project = talk_project()
    project.sources.append(SourceRecording(id="desk", path="raw/overlays/desk.mp4"))
    project.timeline.tracks[0].speaker = "Ada"
    project.timeline.program.overlays = [
        Overlay(id="o3", kind="still", start=9, end=12, ref="gone"),
        Overlay(
            id="o2", kind="lower_third", start=4, end=7, ref=project.timeline.tracks[0].id, z=1
        ),
        Overlay(id="o1", kind="broll", start=4, end=8, ref="desk", source_start=2.5),
    ]

    assert program_view(project).overlays == [
        ProgramOverlayView(
            id="o1", kind="broll", label="desk.mp4", start=4, end=8, row=0, source_start=2.5
        ),
        ProgramOverlayView(
            id="o2", kind="lower_third", label="Ada", start=4, end=7, row=1, source_start=0
        ),
        ProgramOverlayView(
            id="o3", kind="still", label="gone", start=9, end=12, row=0, source_start=0
        ),
    ]


def _no_media():
    cams = [make_camera("camA", [], wide=True)]
    return lane_project([lane_clip("c0", 0.0, 0.0, 30.0)], cameras=cams)


def _only_low_confidence():
    return _with_unsynced_camera()


def _usable_source_plus_unsynced_lead():
    media = media_file("camA-m0", sync_to("camA-m0"), sync_to("camA-m0", "lead-1", confidence=2.0))
    clips = [
        lane_clip("c0", 0.0, 0.0, 30.0),
        lane_clip("c1", 40.0, 40.0, 70.0, source_id="lead-1"),
    ]
    return lane_project(clips, cameras=[make_camera("camA", [media])], leads=2)


def _no_clips_no_usable_rows():
    media = media_file("camA-m0", sync_to("camA-m0", confidence=2.0))
    return lane_project([], cameras=[make_camera("camA", [media])])


def _pin_refused_as_unsynced(project: EpisodeProject, camera_id: str) -> bool:
    try:
        _check_cameras(project, [camera_id], [(1.0, 4.0)])
    except CodedValueError as exc:
        return exc.code == "camera_unsynced"
    return False


@pytest.mark.parametrize(
    ("build", "expected"),
    [
        (_no_media, {"camA": False}),
        (_only_low_confidence, {"camA": True, "camB": False}),
        (_usable_source_plus_unsynced_lead, {"camA": True}),
        (_no_clips_no_usable_rows, {"camA": False}),
    ],
)
def test_synced_is_the_servers_pin_gate(build, expected) -> None:
    project = build()
    view = {cam.id: cam.synced for cam in program_view(project).cameras}

    assert view == expected
    for camera_id, synced in view.items():
        assert _pin_refused_as_unsynced(project, camera_id) is (not synced)


def _commented(*, resolved: bool) -> EpisodeProject:
    project = talk_project()
    shot = project.timeline.program.shots[0]
    comment = TimelineComment(
        id="c-1",
        body="Fix the intro",
        author="host",
        created_at="2026-12-01T00:00:00Z",
        timeline_start=shot.start,
        timeline_end=shot.end,
        resolved=resolved,
    )
    project.review.comments = [comment]
    return project


def test_an_open_comment_over_a_shot_names_its_id() -> None:
    view = program_view(_commented(resolved=False))

    assert view.shots[0].locked_by == "comment"
    assert view.shots[0].held_by_comment == "c-1"
    assert all(s.held_by_comment is None for s in view.shots[1:])


def test_a_resolved_comment_holds_nothing() -> None:
    view = program_view(_commented(resolved=True))

    assert view.shots[0].locked_by is None
    assert view.shots[0].held_by_comment is None
