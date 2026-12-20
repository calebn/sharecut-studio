from __future__ import annotations

from tests.video_fixtures import (
    lane_clip,
    lane_project,
    make_camera,
    media_file,
    sync_to,
    talk_project,
)

from podcast_mcp.models import Shot
from podcast_mcp.services.document.video_probe import (
    ProgramCameraView,
    ProgramShotView,
    ProgramView,
    program_view,
)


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
            id="camA", label="camA", follows_track_id="track-0", wide=True, synced=True
        ),
        ProgramCameraView(
            id="camB", label="camB", follows_track_id="track-1", wide=False, synced=False
        ),
    ]


def test_program_view_dump_keeps_default_valued_fields() -> None:
    shot = program_view(talk_project(enabled=False)).model_dump()["shots"][0]

    assert shot["reviewed"] is False
    assert shot["also"] == []
    assert shot["locked_by"] is None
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
