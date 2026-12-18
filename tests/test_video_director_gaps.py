"""Edge-case coverage for the multicam windowed director: holes, seams, splits, redirects."""

from __future__ import annotations

import pytest

from podcast_mcp.engines.video_director import (
    AudioSeam,
    CameraAngle,
    DirectorConfig,
    DirectorShot,
    SpeechTurn,
    TimeSpan,
    direct_episode,
    redirect_window,
)


def _speaker(camera_id: str, track: str, **kwargs: object) -> CameraAngle:
    return CameraAngle(camera_id, role="speaker", follows_track_id=track, **kwargs)  # type: ignore[arg-type]


def _wide(camera_id: str = "cam-wide", **kwargs: object) -> CameraAngle:
    return CameraAngle(camera_id, role="wide", **kwargs)  # type: ignore[arg-type]


def _spans(plan_shots: tuple[DirectorShot, ...]) -> list[tuple[float, float, str | None, str]]:
    return [(s.start_sec, s.end_sec, s.camera_id, s.reason) for s in plan_shots]


def test_time_span_reports_duration() -> None:
    assert TimeSpan(1.25, 4.0).duration_sec == 2.75


def test_overlapping_available_spans_are_merged_into_continuous_media() -> None:
    cam = _speaker(
        "cam-a",
        "trk-a",
        available_spans=(TimeSpan(0.0, 4.0), TimeSpan(3.0, 8.0), TimeSpan(8.0, 10.0)),
    )
    plan = direct_episode(
        duration_sec=10.0,
        cameras=[cam],
        turns=[SpeechTurn("trk-a", 0.0, 10.0)],
    )
    assert _spans(plan.shots) == [(0.0, 10.0, "cam-a", "primary speaker")]
    assert plan.no_camera_spans == ()


def test_trailing_media_hole_longer_than_hold_falls_back_to_other_camera() -> None:
    cams = [
        _speaker("cam-a", "trk-a", available_spans=(TimeSpan(0.0, 5.0),)),
        _wide(),
    ]
    plan = direct_episode(
        duration_sec=10.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", 0.0, 10.0)],
    )
    assert _spans(plan.shots) == [
        (0.0, 5.0, "cam-a", "primary speaker"),
        (5.0, 10.0, "cam-wide", "hole fallback"),
    ]
    assert plan.switch_count == 1


def test_short_trailing_media_hole_holds_last_frame() -> None:
    cam = _speaker("cam-a", "trk-a", available_spans=(TimeSpan(0.0, 9.7),))
    plan = direct_episode(
        duration_sec=10.0,
        cameras=[cam],
        turns=[SpeechTurn("trk-a", 0.0, 10.0)],
    )
    assert [(s.kind, s.camera_id, s.held_from_sec) for s in plan.shots] == [
        ("camera", "cam-a", None),
        ("hold", "cam-a", 9.7),
    ]


def test_hole_with_no_other_camera_becomes_no_camera_span() -> None:
    cam = _speaker("cam-a", "trk-a", available_spans=(TimeSpan(0.0, 4.0),))
    plan = direct_episode(
        duration_sec=10.0,
        cameras=[cam],
        turns=[SpeechTurn("trk-a", 0.0, 10.0)],
    )
    assert plan.shots[-1].kind == "no_camera"
    assert plan.shots[-1].camera_id is None
    assert plan.no_camera_spans == (TimeSpan(4.0, 10.0),)


def test_zero_length_turn_with_zero_interjection_floor_is_ignored() -> None:
    cams = [_speaker("cam-a", "trk-a"), _speaker("cam-b", "trk-b")]
    plan = direct_episode(
        duration_sec=8.0,
        cameras=cams,
        turns=[SpeechTurn("trk-b", 3.0, 3.0), SpeechTurn("trk-a", 0.0, 8.0)],
        config=DirectorConfig(interjection_max_sec=0.0, cut_lead_sec=0.0),
    )
    assert _spans(plan.shots) == [(0.0, 8.0, "cam-a", "primary speaker")]


@pytest.mark.parametrize(
    ("cameras", "reason"),
    [
        ([_wide()], "default wide"),
        ([_speaker("cam-a", "trk-a")], "hold primary angle"),
    ],
)
def test_silence_before_first_turn_holds_initial_camera(
    cameras: list[CameraAngle], reason: str
) -> None:
    plan = direct_episode(
        duration_sec=10.0,
        cameras=cameras,
        turns=[SpeechTurn("trk-a", 6.0, 10.0)],
    )
    assert plan.shots[0].start_sec == 0.0
    assert plan.shots[0].reason == reason


def test_no_turns_holds_primary_angle_for_the_whole_episode() -> None:
    plan = direct_episode(duration_sec=5.0, cameras=[_speaker("cam-a", "trk-a")], turns=[])
    assert _spans(plan.shots) == [(0.0, 5.0, "cam-a", "hold primary angle")]


def test_seam_cover_cuts_to_wide_around_audio_cut() -> None:
    cams = [_speaker("cam-a", "trk-a"), _wide()]
    plan = direct_episode(
        duration_sec=20.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", 0.0, 20.0)],
        seams=[AudioSeam(10.0, track_id="trk-a")],
    )
    covers = [s for s in plan.shots if s.reason == "seam cover"]
    assert [(s.camera_id, s.start_sec, s.end_sec) for s in covers] == [("cam-wide", 9.5, 11.5)]


def test_seam_near_end_shifts_cover_window_back_to_full_length() -> None:
    cams = [_speaker("cam-a", "trk-a"), _wide()]
    plan = direct_episode(
        duration_sec=10.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", 0.0, 10.0)],
        seams=[AudioSeam(9.8, track_id="trk-a")],
    )
    covers = [s for s in plan.shots if s.reason == "seam cover"]
    assert [(s.camera_id, s.start_sec, s.end_sec) for s in covers] == [("cam-wide", 8.0, 10.0)]


def test_seam_without_alternative_camera_adds_no_cover() -> None:
    plan = direct_episode(
        duration_sec=10.0,
        cameras=[_speaker("cam-a", "trk-a")],
        turns=[SpeechTurn("trk-a", 0.0, 10.0)],
        seams=[AudioSeam(5.0, track_id="trk-a")],
    )
    assert _spans(plan.shots) == [(0.0, 10.0, "cam-a", "primary speaker")]


def test_seam_for_track_not_on_screen_is_ignored() -> None:
    cams = [_speaker("cam-a", "trk-a"), _speaker("cam-b", "trk-b"), _wide()]
    plan = direct_episode(
        duration_sec=10.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", 0.0, 10.0)],
        seams=[AudioSeam(5.0, track_id="trk-b")],
    )
    assert _spans(plan.shots) == [(0.0, 10.0, "cam-a", "primary speaker")]


def test_tiny_min_shot_disables_seam_covers() -> None:
    cams = [_speaker("cam-a", "trk-a"), _wide()]
    plan = direct_episode(
        duration_sec=10.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", 0.0, 10.0)],
        seams=[AudioSeam(5.0, track_id="trk-a")],
        config=DirectorConfig(min_shot_sec=1e-7, max_shot_sec=12.0),
    )
    assert all(s.reason != "seam cover" for s in plan.shots)


def test_long_shot_shorter_than_two_min_shots_is_not_split() -> None:
    cams = [_speaker("cam-a", "trk-a"), _wide()]
    plan = direct_episode(
        duration_sec=3.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", 0.0, 3.0)],
        config=DirectorConfig(min_shot_sec=2.0, max_shot_sec=2.0),
    )
    assert _spans(plan.shots) == [(0.0, 3.0, "cam-a", "primary speaker")]


def test_long_shot_with_no_alternative_camera_is_not_split() -> None:
    plan = direct_episode(
        duration_sec=30.0,
        cameras=[_speaker("cam-a", "trk-a")],
        turns=[SpeechTurn("trk-a", 0.0, 30.0)],
    )
    assert _spans(plan.shots) == [(0.0, 30.0, "cam-a", "primary speaker")]


def test_redirect_window_zero_duration_returns_empty_plan() -> None:
    plan = redirect_window(
        (),
        seam_sec=0.0,
        duration_sec=0.0,
        cameras=[_speaker("cam-a", "trk-a"), _speaker("cam-b", "trk-b", synced=False)],
        turns=[],
    )
    assert plan.shots == ()
    assert plan.duration_sec == 0.0
    assert plan.skipped_unsynced_camera_ids == ("cam-b",)


def test_redirect_window_drops_existing_shots_past_new_duration() -> None:
    cams = [_speaker("cam-a", "trk-a")]
    existing = [
        DirectorShot("shot-0001", 0.0, 6.0, camera_id="cam-a", reason="primary speaker"),
        DirectorShot("shot-0002", 6.0, 12.0, camera_id="cam-a", reason="primary speaker"),
    ]
    plan = redirect_window(
        existing,
        seam_sec=2.0,
        duration_sec=6.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", 0.0, 6.0)],
        window_sec=1.0,
    )
    assert plan.duration_sec == 6.0
    assert plan.shots[-1].end_sec == 6.0
    assert all(s.start_sec < 6.0 for s in plan.shots)


def test_redirect_after_other_camera_started_late_ignores_its_prior_footage() -> None:
    cams = [
        _speaker("cam-a", "trk-a"),
        _speaker("cam-b", "trk-b", available_spans=(TimeSpan(30.0, 60.0),)),
    ]
    existing = [
        DirectorShot("shot-0001", 0.0, 60.0, camera_id="cam-a", reason="primary speaker"),
    ]
    plan = redirect_window(
        existing,
        seam_sec=20.0,
        duration_sec=60.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", 0.0, 60.0)],
        window_sec=5.0,
    )
    assert plan.shots[0].start_sec == 0.0
    assert plan.shots[-1].end_sec == 60.0
    assert all(s.camera_id == "cam-a" for s in plan.shots)


def test_seam_for_track_followed_by_fallback_camera_still_gets_cover() -> None:
    cams = [
        _speaker("cam-a", "trk-a"),
        CameraAngle("cam-cut", role="cutaway", priority=1),
    ]
    plan = direct_episode(
        duration_sec=10.0,
        cameras=cams,
        turns=[SpeechTurn("trk-z", 0.0, 10.0)],
        seams=[AudioSeam(5.0, track_id="trk-a")],
    )
    covers = [s for s in plan.shots if s.reason == "seam cover"]
    assert [(s.camera_id, s.start_sec, s.end_sec) for s in covers] == [("cam-cut", 4.5, 10.0)]


def test_seam_cover_on_a_short_episode_takes_over_the_whole_program() -> None:
    cams = [_speaker("cam-a", "trk-a"), _speaker("cam-b", "trk-b")]
    plan = direct_episode(
        duration_sec=4.0,
        cameras=cams,
        turns=[
            SpeechTurn("trk-b", 0.4, 3.8),
            SpeechTurn("trk-b", 1.7, 4.0),
            SpeechTurn("trk-a", 2.4, 4.0),
            SpeechTurn("trk-a", 2.8, 4.0),
        ],
        seams=[AudioSeam(3.5, track_id="trk-a"), AudioSeam(3.1)],
    )
    assert _spans(plan.shots) == [(0.0, 4.0, "cam-b", "seam cover")]
