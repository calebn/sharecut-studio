from __future__ import annotations

import pytest
from tests.video_fixtures import (
    CAMERA_ID,
    lane_clip,
    lane_project,
    make_camera,
    media_file,
    sync_to,
)

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import MediaStorage, Shot
from podcast_mcp.services.media import camera_places, camera_timelines, picture_rows


def _name_files(project: EpisodeProject) -> EpisodeProject:
    for source in project.sources:
        if source.video is not None:
            source.storage = MediaStorage(mode="reference", quick_fp=f"file-{source.id}")
    return project


def test_a_cut_moves_the_camera_file_past_the_removed_part() -> None:
    # 4 to 10 s of the recording were cut; the camera started 2 s before the microphone.
    project = _name_files(
        lane_project([lane_clip("a", 0.0, 0.0, 4.0), lane_clip("b", 4.0, 10.0, 20.0)])
    )
    (row,) = camera_timelines(project)
    assert (row.camera_id, row.synced, len(row.files)) == (CAMERA_ID, True, 1)
    assert [span[:3] for span in row.spans] == [(0.0, 4.0, 0), (4.0, 14.0, 0)]
    assert [span[3:] for span in row.spans] == [
        pytest.approx((2.0, 1.0)),
        pytest.approx((12.0, 1.0)),
    ]
    places = [camera_places(project, sec)[row.files[0]] for sec in (3.0, 5.0, 99.0)]
    assert [(place.sec, place.away_sec) for place in places] == [
        pytest.approx((5.0, 0.0)),
        pytest.approx((13.0, 0.0)),
        pytest.approx((22.0, 85.0)),
    ]


def test_the_file_second_starts_at_the_first_picture() -> None:
    camera = make_camera(CAMERA_ID, [media_file("m", sync_to("m"), start_pts=1.5, duration=60.0)])
    project = _name_files(lane_project([lane_clip("a", 0.0, 0.0, 10.0)], cameras=[camera]))
    (row,) = camera_timelines(project)
    assert row.spans[0][3] == pytest.approx(0.5)
    assert camera_places(project, 1.0)[row.files[0]].sec == pytest.approx(1.5)


def test_chapters_name_their_own_file_and_an_unsynced_camera_has_no_spans() -> None:
    chapters = make_camera(
        CAMERA_ID,
        [
            media_file("ch0", sync_to("ch0", offset_sec=0.0), duration=300.0),
            media_file("ch1", sync_to("ch1", offset_sec=-300.0), duration=300.0),
        ],
    )
    loose = make_camera("cam1", [media_file("late")])
    project = _name_files(
        lane_project([lane_clip("a", 0.0, 0.0, 600.0)], cameras=[chapters, loose])
    )
    first, second = camera_timelines(project)
    assert [(s[0], s[1], first.files[s[2]]) for s in first.spans] == [
        (0.0, 300.0, first.files[0]),
        (300.0, 600.0, first.files[1]),
    ]
    assert (second.synced, second.spans) == (False, ())
    # The other chapter is as far away as the show is from it; nothing says where a loose file is.
    places = camera_places(project, 200.0)
    assert [(places[fp].sec, places[fp].away_sec) for fp in first.files] == [
        pytest.approx((200.0, 0.0)),
        pytest.approx((0.0, 100.0)),
    ]
    assert set(places) == set(first.files)


def test_the_picture_follows_shots_grids_and_a_fallback_angle() -> None:
    short = make_camera("cam1", [media_file("m1", sync_to("m1"), duration=30.0)])
    project = lane_project(
        [lane_clip("a", 0.0, 0.0, 40.0)],
        cameras=[make_camera(CAMERA_ID, [media_file("m0", sync_to("m0"))]), short],
        shots=[
            Shot(id="a", start=0.0, end=5.0, cam=CAMERA_ID),
            Shot(id="b", start=5.0, end=10.0, cam=CAMERA_ID),
            Shot(id="c", start=10.0, end=20.0, cam=CAMERA_ID, also=["cam1"]),
            Shot(id="d", start=20.0, end=40.0, cam="cam1", also=[CAMERA_ID]),
        ],
    )
    # The second camera's file ends at 28 s of the show, so the first one takes over.
    assert picture_rows(project) == (
        (0.0, 10.0, CAMERA_ID, ()),
        (10.0, 20.0, CAMERA_ID, ("cam1",)),
        (20.0, 28.0, "cam1", (CAMERA_ID,)),
        (28.0, 40.0, CAMERA_ID, ()),
    )


def test_a_frame_held_between_two_clips_stays_in_the_same_row() -> None:
    project = lane_project([lane_clip("a", 0.0, 0.0, 4.0), lane_clip("b", 4.5, 10.0, 14.0)])
    kinds = [s.kind for s in SessionTimeline(project).picture_spans(0.0, 8.5)]
    assert kinds == ["frame", "hold", "frame"]
    assert picture_rows(project) == ((0.0, 8.5, CAMERA_ID, ()),)


def test_no_camera_is_a_row_without_a_picture() -> None:
    late = make_camera(CAMERA_ID, [media_file("m", sync_to("m", offset_sec=-6.0))])
    project = lane_project([lane_clip("a", 0.0, 0.0, 10.0)], cameras=[late])
    assert picture_rows(project) == ((0.0, 6.0, None, ()), (6.0, 10.0, CAMERA_ID, ()))
    loose = lane_project([lane_clip("a", 0.0, 0.0, 10.0)], cameras=[make_camera("c", [])])
    assert picture_rows(loose) == ((0.0, 10.0, None, ()),)
