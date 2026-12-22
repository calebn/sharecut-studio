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

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import MediaStorage
from podcast_mcp.services.media import camera_file_seconds, camera_timelines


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
    assert dict(camera_file_seconds(project, 3.0)) == {row.files[0]: pytest.approx(5.0)}
    assert dict(camera_file_seconds(project, 5.0)) == {row.files[0]: pytest.approx(13.0)}
    assert dict(camera_file_seconds(project, 99.0)) == {}


def test_the_file_second_starts_at_the_first_picture() -> None:
    camera = make_camera(CAMERA_ID, [media_file("m", sync_to("m"), start_pts=1.5, duration=60.0)])
    project = _name_files(lane_project([lane_clip("a", 0.0, 0.0, 10.0)], cameras=[camera]))
    (row,) = camera_timelines(project)
    assert row.spans[0][3] == pytest.approx(0.5)
    assert dict(camera_file_seconds(project, 1.0)) == {row.files[0]: pytest.approx(1.5)}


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
