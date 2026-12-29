from __future__ import annotations

import itertools
import random
from bisect import bisect_right
from fractions import Fraction

import pytest
from tests import video_fixtures
from tests.video_fixtures import (
    CAMERA_ID,
    LEAD_SOURCE,
    lane_clip,
    lane_project,
    make_camera,
    media_file,
    room_tone_source,
    sync_to,
)

from podcast_mcp.engines.camera_frame import (
    CameraFrame,
    CameraSpan,
    Hole,
    HoleSpan,
    Picture,
    PictureSpan,
)
from podcast_mcp.engines.camera_short_pieces import hold_short_pieces, output_frame_time
from podcast_mcp.engines.clips_ops import move_clips
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    EpisodeProject,
    Shot,
    Track,
    TrackRole,
)
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.models.timeline import ClipMuteRegion


def frame_at(project: EpisodeProject, t: float, camera: str = CAMERA_ID) -> CameraFrame | Hole:
    return SessionTimeline(project).camera_frame_at(camera, t)


def the_frame(project: EpisodeProject, t: float, camera: str = CAMERA_ID) -> CameraFrame:
    found = frame_at(project, t, camera)
    assert isinstance(found, CameraFrame), found
    return found


def one_camera(*rows, **media_kwargs):
    return [make_camera(CAMERA_ID, [media_file("cam0-m0", *rows, **media_kwargs)])]


def test_mapped_frame_follows_the_clip_shift() -> None:
    project = lane_project([lane_clip("c1", 10.0, 0.0, 20.0)])
    found = the_frame(project, 15.0)
    assert found.how == "mapped"
    assert found.media_id == "cam0-m0"
    assert found.lead_source_id == LEAD_SOURCE
    assert found.pts_sec == pytest.approx(7.0)
    assert not found.seam


def test_drift_scales_the_camera_clock() -> None:
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 400.0)],
        cameras=one_camera(sync_to("cam0-m0", drift_ppm=500.0)),
    )
    assert the_frame(project, 300.0).pts_sec == pytest.approx(300.0 * 1.0005 + 2.0)


def test_sync_steps_move_the_picture_after_the_step() -> None:
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 200.0)],
        cameras=one_camera(sync_to("cam0-m0", steps=((50.0, 1.5),))),
    )
    assert the_frame(project, 49.0).pts_sec == pytest.approx(51.0)
    assert the_frame(project, 50.0).pts_sec == pytest.approx(53.5)


def test_lip_offset_moves_the_picture_later() -> None:
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 20.0)],
        cameras=one_camera(sync_to("cam0-m0", lip_offset_ms=40.0)),
    )
    assert the_frame(project, 5.0).pts_sec == pytest.approx(7.04)


def test_clip_clock_drift_stretches_the_lead_time() -> None:
    timing = ClipTiming(drift_ppm=1000.0, steps=[])
    project = lane_project([lane_clip("c1", 5.0, 0.0, 100.0, timing=timing)])
    assert the_frame(project, 105.0).pts_sec == pytest.approx(100.0 / 1.001 + 2.0)


def test_chaptered_media_picks_the_file_that_holds_the_time() -> None:
    first = media_file("ch0", sync_to("ch0", offset_sec=0.0), start_pts=0.0, duration=300.0)
    second = media_file("ch1", sync_to("ch1", offset_sec=-300.0), start_pts=0.0, duration=300.0)
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 600.0)],
        cameras=[make_camera(CAMERA_ID, [first, second])],
    )
    assert the_frame(project, 100.0).media_id == "ch0"
    assert the_frame(project, 400.0).media_id == "ch1"
    assert the_frame(project, 400.0).pts_sec == pytest.approx(100.0)
    spans = SessionTimeline(project).camera_spans(CAMERA_ID, 250.0, 350.0)
    assert [(s.timeline_start, s.timeline_end) for s in spans] == [(250.0, 300.0), (300.0, 350.0)]
    assert [s.media_id for s in spans if isinstance(s, CameraSpan)] == ["ch0", "ch1"]


def test_outside_media_is_a_hole() -> None:
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 600.0)],
        cameras=one_camera(sync_to("cam0-m0"), duration=100.0),
    )
    assert the_frame(project, 50.0).pts_sec == pytest.approx(52.0)
    assert frame_at(project, 150.0) == Hole(CAMERA_ID, "outside_media")
    assert frame_at(project, 98.0) == Hole(CAMERA_ID, "outside_media")


def test_no_lead_clip_before_the_first_clip() -> None:
    project = lane_project([lane_clip("c1", 10.0, 0.0, 20.0)])
    assert frame_at(project, 5.0) == Hole(CAMERA_ID, "no_lead_clip")
    empty = lane_project([])
    empty.timeline.tracks[0].timeline_empty = True
    assert frame_at(empty, 1.0) == Hole(CAMERA_ID, "no_lead_clip")


def test_a_lane_without_clips_plays_its_recording_from_the_start() -> None:
    whole = lane_project([lane_clip("c1", 0.0, 0.0, 20.0)])
    bare = lane_project([])
    bare.timeline.tracks[0].media = whole.timeline.tracks[0].media
    assert frame_at(bare, 5.0) == frame_at(whole, 5.0)
    bare.timeline.tracks[0].media = None
    assert frame_at(bare, 5.0) == Hole(CAMERA_ID, "no_lead_clip")


def test_a_camera_goes_with_the_only_clip_of_its_lane() -> None:
    project = lane_project([lane_clip("a", 0.0, 0.0, 100.0)])
    lane = project.tracks[0].id
    before = the_frame(project, 15.0)
    project.tracks.append(Track(id="other", label="Other", role=TrackRole.DIALOGUE))
    move_clips(project, [{"clip_id": "a", "track_id": "other", "timeline_start": 0.0}])
    assert project.track_by_id(lane).timeline_empty
    assert the_frame(project, 15.0) == before
    # Older projects didn't mark the lane empty, and it still plays its whole recording.
    move_clips(project, [{"clip_id": "a", "track_id": "other", "timeline_start": 50.0}])
    project.track_by_id(lane).timeline_empty = False
    assert the_frame(project, 15.0) == before


def test_no_lead_source_when_the_clip_names_no_recording() -> None:
    project = lane_project([lane_clip("c1", 0.0, 0.0, 20.0)])
    project.timeline.tracks[0].media = None
    assert frame_at(project, 5.0) == Hole(CAMERA_ID, "no_lead_source")


def test_no_lead_source_also_covers_a_short_gap_after_such_a_clip() -> None:
    project = lane_project(split_lane(0.3))
    project.timeline.tracks[0].media = None
    assert frame_at(project, 10.15) == Hole(CAMERA_ID, "no_lead_source")


def test_a_camera_with_no_media_is_outside_media() -> None:
    project = lane_project([lane_clip("c1", 0.0, 0.0, 20.0)], cameras=[make_camera(CAMERA_ID, [])])
    assert frame_at(project, 5.0) == Hole(CAMERA_ID, "outside_media")


def test_a_clip_split_by_an_earlier_clips_end_keeps_one_mapping() -> None:
    project = lane_project(
        [lane_clip("b", 0.0, 0.0, 5.0), lane_clip("a", 2.0, 20.0, 28.0)],
    )
    assert the_frame(project, 3.0).pts_sec == pytest.approx(23.0)
    after = the_frame(project, 5.0)
    assert after.pts_sec == pytest.approx(25.0)
    assert not after.seam
    spans = SessionTimeline(project).camera_spans(CAMERA_ID, 0.0, 10.0)
    assert [(s.timeline_start, s.timeline_end) for s in spans] == [(0.0, 2.0), (2.0, 10.0)]


def test_a_zero_length_clip_piece_is_ignored() -> None:
    plain = lane_project(split_lane(0.0))
    sliver = lane_project([*split_lane(0.0), lane_clip("z", 5.0, 3.0, 3.0 + 1e-10)])
    timeline = SessionTimeline(sliver)
    assert timeline.camera_spans(CAMERA_ID, 0.0, 40.0) == SessionTimeline(plain).camera_spans(
        CAMERA_ID, 0.0, 40.0
    )


def test_abutting_clips_with_one_shift_form_a_single_span() -> None:
    project = lane_project(split_lane(0.0))
    spans = SessionTimeline(project).camera_spans(CAMERA_ID, 0.0, 40.0)
    assert len(spans) == 1
    assert isinstance(spans[0], CameraSpan)
    assert (spans[0].timeline_start, spans[0].timeline_end) == (0.0, 40.0)


def test_sync_steps_split_the_spans_where_the_camera_clock_jumps() -> None:
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 200.0)],
        cameras=one_camera(sync_to("cam0-m0", steps=((50.0, 1.5),))),
    )
    timeline = SessionTimeline(project)
    spans = timeline.camera_spans(CAMERA_ID, 0.0, 100.0)
    assert [(s.timeline_start, s.timeline_end) for s in spans] == [(0.0, 50.0), (50.0, 100.0)]
    assert isinstance(spans[0], CameraSpan) and isinstance(spans[1], CameraSpan)
    assert spans[0].pts_at(49.0) == pytest.approx(51.0)
    assert spans[1].pts_at(50.0) == pytest.approx(53.5)
    later = timeline.camera_spans(CAMERA_ID, 60.0, 100.0)
    assert [(s.timeline_start, s.timeline_end) for s in later] == [(60.0, 100.0)]


def test_a_paused_camera_has_no_picture_until_it_goes_on() -> None:
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 200.0)],
        cameras=one_camera(sync_to("cam0-m0", steps=((60.0, -20.0), (100.0, -0.3)))),
    )
    timeline = SessionTimeline(project)
    spans = timeline.camera_spans(CAMERA_ID, 0.0, 120.0)
    assert [(s.timeline_start, s.timeline_end) for s in spans] == [
        (0.0, 40.0),
        (40.0, 60.0),
        (60.0, 100.0),
        (100.0, 120.0),
    ]
    assert [isinstance(s, CameraSpan) for s in spans] == [True, False, True, True]
    assert the_frame(project, 39.9).pts_sec == pytest.approx(41.9)
    assert isinstance(frame_at(project, 50.0), Hole)
    assert the_frame(project, 60.0).pts_sec == pytest.approx(42.0)


def test_spans_starting_inside_a_gap_skip_the_clip_before_it() -> None:
    project = lane_project(split_lane(0.8))
    spans = SessionTimeline(project).camera_spans(CAMERA_ID, 10.2, 12.0)
    assert [(s.timeline_start, s.timeline_end) for s in spans] == [(10.2, 10.8), (10.8, 12.0)]
    assert [s.how for s in spans if isinstance(s, CameraSpan)] == ["continuity", "mapped"]


def test_media_whose_source_has_no_video_is_outside_media() -> None:
    media = media_file("cam0-m0", sync_to("cam0-m0"))
    media[1].video = None
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 20.0)], cameras=[make_camera(CAMERA_ID, [media])]
    )
    assert frame_at(project, 5.0) == Hole(CAMERA_ID, "outside_media")


def test_mute_keeps_the_real_picture() -> None:
    clips = [lane_clip("c1", 0.0, 0.0, 60.0)]
    plain = the_frame(lane_project(clips), 20.0)
    muted_clip = lane_clip(
        "c1", 0.0, 0.0, 60.0, mute_regions=[ClipMuteRegion(start_s=15.0, end_s=25.0)]
    )
    region = lane_project([muted_clip])
    track = lane_project(clips)
    track.timeline.tracks[0].muted = True
    assert the_frame(region, 20.0) == plain
    assert the_frame(track, 20.0) == plain
    assert plain.how == "mapped"


def split_lane(gap: float, skip: float = 0.0):
    return [
        lane_clip("a", 0.0, 0.0, 10.0),
        lane_clip("b", 10.0 + gap, 10.0 + gap + skip, 40.0),
    ]


@pytest.mark.parametrize("gap", [0.3, 0.5, 0.8, 4.0])
def test_gap_punch_keeps_rolling_when_both_sides_share_a_shift(gap: float) -> None:
    project = lane_project(split_lane(gap))
    probe = 10.0 + gap / 2
    found = the_frame(project, probe)
    assert found.how == "continuity"
    assert found.pts_sec == pytest.approx(probe + 2.0)
    assert not found.seam
    assert the_frame(project, 10.0 + gap + 1.0).how == "mapped"


def test_gap_punch_continuity_survives_a_sub_microsecond_offset_error() -> None:
    project = lane_project(split_lane(0.8, skip=5e-7))
    assert the_frame(project, 10.4).how == "continuity"
    far = lane_project(split_lane(0.8, skip=5e-6))
    assert frame_at(far, 10.4) == Hole(CAMERA_ID, "long_gap")


@pytest.mark.parametrize("gap", [0.3, 0.5])
def test_hole_up_to_half_a_second_holds_the_last_frame(gap: float) -> None:
    project = lane_project(split_lane(gap, skip=1.0))
    found = the_frame(project, 10.0 + gap / 2)
    assert found.how == "hold"
    assert found.pts_sec == pytest.approx(12.0, abs=1e-6)
    assert the_frame(project, 10.0).how == "hold"
    assert the_frame(project, 10.0 + gap).how == "mapped"


def test_hole_past_half_a_second_is_a_long_gap() -> None:
    project = lane_project(split_lane(0.8, skip=1.0))
    assert frame_at(project, 10.4) == Hole(CAMERA_ID, "long_gap")
    assert the_frame(project, 11.8).how == "mapped"


def test_hole_after_the_last_clip_is_a_long_gap() -> None:
    project = lane_project([lane_clip("a", 0.0, 0.0, 10.0)])
    assert frame_at(project, 10.1) == Hole(CAMERA_ID, "long_gap")


def pad_lane(pad: float, removed: float = 2.0):
    return [
        lane_clip("a", 0.0, 0.0, 10.0),
        lane_clip("pad", 10.0, 0.0, pad, source_id="room-tone-track-0"),
        lane_clip("b", 10.0 + pad, 10.0 + removed, 40.0),
    ]


def test_pad_equal_to_the_removed_span_keeps_the_picture_rolling() -> None:
    project = lane_project(pad_lane(2.0), extra_sources=[room_tone_source()])
    found = the_frame(project, 11.0)
    assert found.how == "continuity"
    assert found.pts_sec == pytest.approx(13.0)
    assert the_frame(project, 11.99).how == "continuity"
    assert the_frame(project, 12.0).how == "mapped"
    assert not the_frame(project, 12.0).seam


def test_pad_unequal_to_the_removed_span_cuts_at_the_seam() -> None:
    project = lane_project(pad_lane(0.4, removed=2.0), extra_sources=[room_tone_source()])
    found = the_frame(project, 10.2)
    assert found.how == "hold"
    assert found.pts_sec == pytest.approx(12.0, abs=1e-6)
    after = the_frame(project, 10.4)
    assert after.how == "mapped"
    assert after.seam
    assert after.pts_sec == pytest.approx(14.0)


def test_pad_longer_than_half_a_second_and_unequal_is_a_long_gap() -> None:
    project = lane_project(pad_lane(3.0, removed=1.0), extra_sources=[room_tone_source()])
    assert frame_at(project, 11.0) == Hole(CAMERA_ID, "long_gap")


def test_seam_between_adjacent_pieces_is_marked_on_its_instant() -> None:
    clips = [lane_clip("a", 0.0, 0.0, 10.0), lane_clip("b", 10.0, 14.0, 30.0)]
    timeline = SessionTimeline(lane_project(clips))
    before = timeline.camera_frame_at(CAMERA_ID, 9.99)
    at = timeline.camera_frame_at(CAMERA_ID, 10.0)
    assert isinstance(before, CameraFrame) and not before.seam
    assert isinstance(at, CameraFrame) and at.seam
    assert at.pts_sec == pytest.approx(16.0)


def test_unsynced_media_never_answers_with_a_frame() -> None:
    low = lane_project(
        [lane_clip("c1", 0.0, 0.0, 20.0)], cameras=one_camera(sync_to("cam0-m0", confidence=2.9))
    )
    assert frame_at(low, 5.0) == Hole(CAMERA_ID, "unsynced")
    assert low.timeline.cameras[0].unsynced_for(LEAD_SOURCE)
    none = lane_project(
        [lane_clip("c1", 0.0, 0.0, 20.0)], cameras=one_camera(sync_to("cam0-m0", "other"))
    )
    assert frame_at(none, 5.0) == Hole(CAMERA_ID, "unsynced")


def test_a_synced_media_answers_when_an_earlier_one_is_unsynced() -> None:
    weak = media_file("m0", sync_to("m0", confidence=1.0))
    strong = media_file("m1", sync_to("m1"))
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 20.0)], cameras=[make_camera(CAMERA_ID, [weak, strong])]
    )
    assert the_frame(project, 5.0).media_id == "m1"


def test_unsynced_becomes_usable_once_confirmed_or_set_by_hand() -> None:
    confirmed = lane_project(
        [lane_clip("c1", 0.0, 0.0, 20.0)],
        cameras=one_camera(sync_to("cam0-m0", confidence=1.0, confirmed=True)),
    )
    manual = lane_project(
        [lane_clip("c1", 0.0, 0.0, 20.0)],
        cameras=one_camera(sync_to("cam0-m0", confidence=0.0, method="manual")),
    )
    assert isinstance(frame_at(confirmed, 5.0), CameraFrame)
    assert isinstance(frame_at(manual, 5.0), CameraFrame)
    assert not confirmed.timeline.cameras[0].unsynced_for(LEAD_SOURCE)
    assert not manual.timeline.cameras[0].unsynced_for(LEAD_SOURCE)


def test_unsynced_camera_is_never_eligible() -> None:
    synced, sources = make_camera("good", [media_file("g0", sync_to("g0"))])
    bad, bad_sources = make_camera("bad", [media_file("b0", sync_to("b0", confidence=2.0))])
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 20.0)], cameras=[(synced, sources), (bad, bad_sources)]
    )
    assert SessionTimeline(project).eligible_cameras(5.0) == ["good"]


def other_lane_project(shots: list[Shot]) -> EpisodeProject:
    wide, wide_sources = make_camera("wide", [media_file("w0", sync_to("w0"))], wide=True)
    left, left_sources = make_camera(
        "left", [media_file("l0", sync_to("l0", "lead-1"))], track_id="track-1"
    )
    right, right_sources = make_camera(
        "right", [media_file("r0", sync_to("r0", "lead-1"))], track_id="track-1"
    )
    clips = [
        lane_clip("a", 0.0, 0.0, 10.0),
        lane_clip("b", 14.0, 20.0, 40.0),
        lane_clip("x", 0.0, 0.0, 60.0, track_id="track-1"),
    ]
    return lane_project(
        clips,
        leads=2,
        cameras=[
            (left, left_sources),
            (wide, wide_sources),
            (right, right_sources),
        ],
        shots=shots,
    )


def test_picture_uses_the_shots_camera_when_it_has_a_frame() -> None:
    shots = [Shot(id="s1", start=0.0, end=30.0, cam="wide")]
    picture = SessionTimeline(other_lane_project(shots)).picture_at(5.0)
    assert picture.kind == "frame"
    assert picture.camera_id == "wide"
    assert picture.frame is not None


def test_picture_in_a_long_gap_takes_the_next_shots_camera() -> None:
    shots = [
        Shot(id="s1", start=0.0, end=20.0, cam="wide"),
        Shot(id="s2", start=20.0, end=25.0, cam="right"),
        Shot(id="s3", start=25.0, end=30.0, cam="left"),
    ]
    picture = SessionTimeline(other_lane_project(shots)).picture_at(12.0)
    assert picture.kind == "angle"
    assert picture.camera_id == "right"


def test_a_shot_that_someone_chose_does_not_go_by_the_shots_after_it() -> None:
    """A live switch replaces them as it goes on, so it couldn't show the same as its shot."""
    shots = [
        Shot(id="s1", start=0.0, end=20.0, cam="wide", source="pinned"),
        Shot(id="s2", start=20.0, end=25.0, cam="right"),
    ]
    assert SessionTimeline(other_lane_project(shots)).picture_at(12.0).camera_id == "left"


def test_picture_in_a_long_gap_falls_back_to_the_wide_then_any_camera() -> None:
    shots = [Shot(id="s1", start=0.0, end=20.0, cam="wide")]
    timeline = SessionTimeline(other_lane_project(shots))
    picture = timeline.picture_at(12.0)
    assert picture.kind == "angle"
    assert picture.camera_id == "left"
    project = other_lane_project(shots)
    project.timeline.cameras = [c for c in project.timeline.cameras if c.id != "left"]
    assert SessionTimeline(project).picture_at(12.0).camera_id == "right"


def test_picture_holds_the_last_frame_for_a_short_hole() -> None:
    project = lane_project(split_lane(0.3, skip=1.0))
    project.timeline.program.shots = [Shot(id="s1", start=0.0, end=30.0, cam=CAMERA_ID)]
    picture = SessionTimeline(project).picture_at(10.1)
    assert picture.kind == "hold"
    assert picture.frame is not None
    assert picture.frame.how == "hold"


def test_picture_without_a_shot_still_holds_a_short_hole() -> None:
    project = lane_project(split_lane(0.3, skip=1.0))
    assert SessionTimeline(project).picture_at(10.1).kind == "hold"


def test_picture_without_any_usable_camera_is_no_camera() -> None:
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 20.0)], cameras=one_camera(sync_to("cam0-m0", confidence=1.0))
    )
    assert SessionTimeline(project).picture_at(5.0) == Picture("no_camera", None, None)
    assert SessionTimeline(project).no_camera_spans(0.0, 30.0) == [(0.0, 30.0)]
    project.timeline.program.shots = [Shot(id="s1", start=5.0, end=15.0, cam=CAMERA_ID)]
    assert SessionTimeline(project).no_camera_spans(0.0, 30.0) == [(0.0, 30.0)]
    bare = lane_project([lane_clip("c1", 0.0, 0.0, 20.0)], cameras=[])
    assert SessionTimeline(bare).picture_at(5.0).kind == "no_camera"


def test_no_camera_spans_cover_only_the_uncovered_stretches() -> None:
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 20.0)],
        cameras=one_camera(sync_to("cam0-m0"), duration=100.0),
    )
    assert SessionTimeline(project).no_camera_spans(0.0, 150.0) == [(20.0, 150.0)]


def test_camera_spans_agree_with_point_queries() -> None:
    clips = [
        lane_clip("a", 0.0, 0.0, 10.0),
        lane_clip("b", 10.4, 10.0, 25.0),
        lane_clip("c", 27.0, 30.0, 50.0),
    ]
    project = lane_project(clips, cameras=one_camera(sync_to("cam0-m0", drift_ppm=300.0)))
    timeline = SessionTimeline(project)
    spans = timeline.camera_spans(CAMERA_ID, 0.0, 40.0)
    assert spans[0].timeline_start == 0.0 and spans[-1].timeline_end == 40.0
    for before, after in itertools.pairwise(spans):
        assert before.timeline_end == after.timeline_start
    for probe in (0.5, 9.9, 10.1, 10.6, 24.0, 25.2, 26.9, 27.0, 33.3, 39.0):
        span = next(s for s in spans if s.timeline_start <= probe < s.timeline_end)
        found = timeline.camera_frame_at(CAMERA_ID, probe)
        if isinstance(span, HoleSpan):
            assert found == span.hole
        else:
            assert isinstance(found, CameraFrame)
            assert found.how == span.how
            assert found.media_id == span.media_id
            assert found.pts_sec == pytest.approx(span.pts_at(probe), abs=1e-9)


def test_hold_span_stands_still() -> None:
    project = lane_project(split_lane(0.4, skip=1.0))
    spans = SessionTimeline(project).camera_spans(CAMERA_ID, 9.0, 12.0)
    hold = next(s for s in spans if isinstance(s, CameraSpan) and s.how == "hold")
    assert hold.scale == 0.0
    assert (hold.timeline_start, hold.timeline_end) == (10.0, 10.4)


def test_frozen_timeline_answers_the_same_as_a_fresh_one() -> None:
    project = lane_project(split_lane(0.8))
    frozen = SessionTimeline(project, frozen=True)
    for probe in (3.0, 10.4, 20.0):
        assert frozen.camera_frame_at(CAMERA_ID, probe) == frame_at(project, probe)
        assert frozen.camera_frame_at(CAMERA_ID, probe) == frozen.camera_frame_at(CAMERA_ID, probe)


def test_unknown_camera_is_a_coded_error() -> None:
    with pytest.raises(KeyError) as caught:
        frame_at(lane_project([]), 1.0, "nope")
    assert getattr(caught.value, "code", None) == "camera_not_found"


def test_rational_frame_times_are_exact_for_ntsc_rates() -> None:
    assert output_frame_time(24000, 1001, 24000) == Fraction(1001)
    assert [output_frame_time(30000, 1001, n) for n in range(4)] == [
        Fraction(n * 1001, 30000) for n in range(4)
    ]


def test_a_piece_shorter_than_two_frames_holds_the_previous_frame() -> None:
    spans = [
        CameraSpan(0.0, 1.0, "m", 2.0, 1.0, "mapped", None, CAMERA_ID, LEAD_SOURCE),
        CameraSpan(1.0, 1.04, "m", 9.0, 1.0, "mapped", 1.0, CAMERA_ID, LEAD_SOURCE),
        CameraSpan(1.04, 2.0, "m", 9.04, 1.0, "mapped", None, CAMERA_ID, LEAD_SOURCE),
    ]
    held = hold_short_pieces(spans, 30)
    assert held[0] == spans[0]
    middle = held[1]
    assert isinstance(middle, CameraSpan)
    assert middle.how == "hold" and middle.scale == 0.0
    assert middle.pts_start == pytest.approx(3.0)
    assert held[2] == spans[2]
    assert hold_short_pieces(spans, 30000, 1001)[1].timeline_end == 1.04
    exact = hold_short_pieces(spans[:2], 25)
    assert isinstance(exact[1], CameraSpan) and exact[1].how == "hold"


@pytest.mark.parametrize("fps", [24000 / 1001, 25.0, 60.0])
def test_a_beep_lands_within_a_frame_of_its_flash_on_a_vfr_or_cfr_camera(fps: float) -> None:
    drift, offset, error = 60e-6, 3.1, 0.004
    step = 1.0 / fps
    pts = [n * step + ((n * 7919) % 11) * step * 0.01 for n in range(int(40 * fps))]
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 30.0)],
        cameras=one_camera(
            sync_to("cam0-m0", offset_sec=offset + error, drift_ppm=drift * 1e6), duration=40.0
        ),
    )
    timeline = SessionTimeline(project)
    for beep in (1.5, 7.25, 12.5, 29.5):
        true_pts = beep * (1.0 + drift) + offset
        flash = bisect_right(pts, true_pts)
        found = timeline.camera_frame_at(CAMERA_ID, beep)
        assert isinstance(found, CameraFrame)
        assert abs(bisect_right(pts, found.pts_sec) - flash) <= 1


def two_camera_project(shots: list[Shot]) -> EpisodeProject:
    return lane_project(
        [lane_clip("c1", 0.0, 0.0, 60.0)],
        cameras=[
            make_camera(CAMERA_ID, [media_file("cam0-m0", sync_to("cam0-m0"))]),
            make_camera("cam1", [media_file("cam1-m0", sync_to("cam1-m0"), duration=30.0)]),
        ],
        shots=shots,
    )


def test_picture_spans_merge_equal_shots_and_carry_the_also_cameras() -> None:
    shots = [
        Shot(id="a", start=0.0, end=10.0, cam=CAMERA_ID),
        Shot(id="b", start=10.0, end=20.0, cam=CAMERA_ID),
        Shot(id="c", start=20.0, end=40.0, cam=CAMERA_ID, also=["cam1"]),
    ]
    spans = SessionTimeline(two_camera_project(shots)).picture_spans(0.0, 40.0)
    assert spans == [
        PictureSpan(0.0, 20.0, "frame", CAMERA_ID),
        PictureSpan(20.0, 28.0, "frame", CAMERA_ID, ("cam1",)),
        PictureSpan(28.0, 40.0, "frame", CAMERA_ID),
    ]


def grid_project(
    away: dict[str, list[tuple[float, float]]],
    shots: list[Shot] | None = None,
    cameras: str = "abcd",
) -> EpisodeProject:
    """A minute with *cameras*, each without a picture for its seconds *away*."""

    def camera(name: str) -> Camera:
        edges = [0.0, *itertools.chain.from_iterable(away.get(name, [])), 60.0]
        files = [
            media_file(
                f"{name}{n}",
                sync_to(f"{name}{n}", offset_sec=100.0 - lo),
                start_pts=100.0,
                duration=hi - lo,
            )
            for n, (lo, hi) in enumerate(zip(edges[::2], edges[1::2], strict=True))
            if hi > lo
        ]
        return make_camera(name, files)

    return lane_project(
        [lane_clip("c1", 0.0, 0.0, 60.0)],
        cameras=[camera(name) for name in cameras],
        shots=shots or [Shot(id="s", start=0.0, end=60.0, cam="a", also=["b", "c"])],
    )


def seen(project: EpisodeProject) -> list[tuple[float, float, str]]:
    """The cameras on screen, the lead first, checked against the picture at a moment."""
    timeline = SessionTimeline(project, frozen=True)
    out = []
    for span in timeline.picture_spans(0.0, 60.0):
        if span.end - span.start < 1e-9:  # rounding, too short for a frame
            continue
        cameras = "".join((span.camera_id or "-", *span.also))
        for at in (span.start, (span.start + span.end) / 2, span.end - 1e-4):
            picture = timeline.picture_at(at)
            assert "".join((picture.camera_id or "-", *picture.also)) == cameras, at
            assert picture.kind == span.kind
        out.append((round(span.start, 6), round(span.end, 6), cameras))
    return out


@pytest.mark.parametrize(
    ("away", "left"),
    [("a", "bc"), ("b", "ac"), ("c", "ab"), ("ab", "c"), ("ac", "b"), ("bc", "a")],
)
def test_a_grid_closes_up_to_the_cameras_with_a_picture_and_opens_again(
    away: str, left: str
) -> None:
    project = grid_project({name: [(20.0, 30.0)] for name in away})
    assert seen(project) == [(0.0, 20.0, "abc"), (20.0, 30.0, left), (30.0, 60.0, "abc")]


def test_a_grid_without_any_picture_shows_another_angle_as_a_single_camera_does() -> None:
    gone = {name: [(20.0, 30.0)] for name in "abc"}
    assert seen(grid_project(gone))[1] == (20.0, 30.0, "d")
    assert seen(grid_project({**gone, "d": [(20.0, 30.0)]}))[1] == (20.0, 30.0, "-")


def test_cameras_that_leave_a_grid_one_after_the_other_close_it_twice() -> None:
    project = grid_project({"a": [(20.0, 40.0)], "c": [(30.0, 50.0)]})
    assert seen(project) == [
        (0.0, 20.0, "abc"),
        (20.0, 30.0, "bc"),
        (30.0, 40.0, "b"),
        (40.0, 50.0, "ab"),
        (50.0, 60.0, "abc"),
    ]


def test_a_camera_away_over_the_edge_of_a_shot_is_away_in_both() -> None:
    shots = [
        Shot(id="s", start=0.0, end=25.0, cam="a", also=["b"]),
        Shot(id="t", start=25.0, end=60.0, cam="b", also=["c", "d"]),
    ]
    assert seen(grid_project({"b": [(20.0, 30.0)]}, shots)) == [
        (0.0, 20.0, "ab"),
        (20.0, 25.0, "a"),
        (25.0, 30.0, "cd"),
        (30.0, 60.0, "bcd"),
    ]


def test_a_camera_that_stops_for_good_leaves_the_grid_for_good() -> None:
    assert seen(grid_project({"b": [(20.0, 60.0)]})) == [(0.0, 20.0, "abc"), (20.0, 60.0, "ac")]
    assert seen(grid_project({"a": [(0.0, 20.0)]})) == [(0.0, 20.0, "bc"), (20.0, 60.0, "abc")]


@pytest.mark.parametrize("name", "abc")
def test_a_camera_that_is_away_for_a_moment_keeps_its_place_on_its_last_frame(name: str) -> None:
    project = grid_project({name: [(20.0, 20.5), (40.0, 40.501)]})
    timeline = SessionTimeline(project, frozen=True)
    left = "abc".replace(name, "")
    assert [(lo, hi, cams) for lo, hi, cams in seen(project) if cams != "abc"] == [
        (40.0, 40.501, left)
    ]
    held = timeline.camera_frame_at(name, 20.2)
    assert isinstance(held, CameraFrame)
    # The last frame of the file that ends there, not the first one of the next.
    assert (held.how, held.media_id) == ("hold", f"{name}0")
    assert held.pts_sec == pytest.approx(120.0, abs=1e-6)
    assert held.pts_sec < 120.0
    (hold,) = timeline.camera_spans(name, 20.1, 20.3)
    assert isinstance(hold, CameraSpan)
    assert (hold.timeline_start, hold.timeline_end, hold.how) == (20.1, 20.3, "hold")
    assert hold.pts_at(20.25) == held.pts_sec
    assert timeline.camera_frame_at(name, 40.2) == Hole(name, "outside_media")
    assert timeline.camera_spans(name, 40.1, 40.3) == [
        HoleSpan(40.1, 40.3, Hole(name, "outside_media"))
    ]


def test_one_camera_alone_also_holds_its_last_frame_between_two_files() -> None:
    shots = [Shot(id="s", start=0.0, end=60.0, cam="a")]
    assert seen(grid_project({"a": [(20.0, 20.4)]}, shots)) == [
        (0.0, 20.0, "a"),
        (20.0, 20.4, "a"),
        (20.4, 60.0, "a"),
    ]


@pytest.mark.parametrize(
    ("gap", "late", "held"), [(0.2, 0.3, 0.5), (0.3, 0.3, 0.3), (0.5, 0.5, 0.5)]
)
def test_a_hole_in_the_sound_and_one_between_two_files_hold_no_longer_than_one(
    gap: float, late: float, held: float
) -> None:
    """The sound has a hole of *gap*, and after it the camera's next file begins *late*."""
    back = 10.0 + gap
    project = lane_project(
        [lane_clip("c1", 0.0, 0.0, 10.0), lane_clip("c2", back, 20.0, 30.0)],
        cameras=[
            make_camera(
                "a",
                [
                    media_file("m0", sync_to("m0", offset_sec=0.0), start_pts=0.0, duration=12.0),
                    media_file(
                        "m1", sync_to("m1", offset_sec=-20.0 - late), start_pts=0.0, duration=9.0
                    ),
                ],
            )
        ],
    )
    timeline = SessionTimeline(project, frozen=True)
    holds = [
        span
        for span in timeline.camera_spans("a", 9.0, 12.0)
        if isinstance(span, CameraSpan) and span.how == "hold"
    ]
    assert [(hold.timeline_start, hold.timeline_end) for hold in holds] == [
        (10.0, pytest.approx(10.0 + held))
    ]
    for at in (10.0 + held - 0.01, 10.0 + held + 0.01):
        frame = timeline.camera_frame_at("a", at)
        still = isinstance(frame, CameraFrame) and frame.how == "hold"
        assert still == (at < 10.0 + held)


def test_no_mix_of_cuts_and_files_holds_a_frame_past_half_a_second() -> None:
    rng = random.Random(1)
    for _ in range(300):
        clips, files, at, heard = [], [], 0.0, 0.0
        for n in range(6):
            length = rng.choice([0.1, 0.3, 1.0, 2.0])
            clips.append(lane_clip(f"c{n}", at, heard, heard + length))
            at += length + rng.choice([0.0, 0.2, 0.3, 0.5, 0.6])
            heard += length + rng.choice([0.0, 0.2, 0.4, 3.0])
        begins = 0.0
        while begins < heard:
            length, name = rng.choice([0.2, 0.4, 1.0, 3.0]), f"m{len(files)}"
            row = sync_to(name, offset_sec=-begins)
            files.append(media_file(name, row, start_pts=0.0, duration=length))
            begins += length + rng.choice([0.0, 0.1, 0.3, 0.5, 0.7])
        project = lane_project(clips, cameras=[make_camera("a", files)])
        timeline = SessionTimeline(project, frozen=True)
        still = 0.0
        for span in timeline.camera_spans("a", 0.0, at):
            length = span.timeline_end - span.timeline_start
            if length <= 1e-9:
                continue
            held = isinstance(span, CameraSpan) and span.how == "hold"
            still = still + length if held else 0.0
            assert still <= 0.5 + 1e-6
            frame = timeline.camera_frame_at("a", span.timeline_start + length / 2)
            assert isinstance(frame, CameraFrame) == isinstance(span, CameraSpan)
            assert (isinstance(frame, CameraFrame) and frame.how == "hold") == held


def test_nothing_is_held_before_the_first_picture_or_after_the_last() -> None:
    away = {"a": [(0.0, 0.3), (59.7, 60.0)]}
    timeline = SessionTimeline(grid_project(away), frozen=True)
    assert timeline.camera_frame_at("a", 0.1) == Hole("a", "outside_media")
    assert timeline.camera_frame_at("a", 59.8) == Hole("a", "outside_media")


def test_a_camera_with_many_files_is_lined_up_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A two hour recording can be 24 files, and every look at the picture went through them."""
    monkeypatch.setattr(video_fixtures, "CHAPTER_SEC", 60.0)
    project = video_fixtures.video_project("many", hours=0.5, cams=2)
    files = sum(len(camera.media) for camera in project.timeline.cameras)
    assert files >= 60
    asked: list[str] = []
    real = CameraMedia.sync_for

    def sync_for(self: CameraMedia, lead: str) -> CameraSync | None:
        asked.append(lead)
        return real(self, lead)

    monkeypatch.setattr(CameraMedia, "sync_for", sync_for)
    timeline = SessionTimeline(project, frozen=True)
    assert timeline.picture_spans(0.0, 1800.0)[0].camera_id == "cam0"
    assert timeline.camera_frame_at("cam1", 1000.0) == timeline.camera_frame_at("cam1", 1000.0)
    assert len(asked) == files
