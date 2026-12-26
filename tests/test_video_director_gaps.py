"""Edge-case coverage for the multicam windowed director: holes, seams, splits, redirects."""

from __future__ import annotations

import pytest

from podcast_mcp.engines.video_director import direct_episode, redirect_window
from podcast_mcp.engines.video_director_types import (
    AudioSeam,
    CameraAngle,
    DirectorConfig,
    DirectorShot,
    SpeechTurn,
    TimeSpan,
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


def test_seam_cover_cuts_to_wide_on_the_audio_cut() -> None:
    cams = [_speaker("cam-a", "trk-a"), _wide()]
    plan = direct_episode(
        duration_sec=20.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", 0.0, 20.0)],
        seams=[AudioSeam(10.0, track_id="trk-a")],
    )
    covers = [s for s in plan.shots if s.reason == "seam cover"]
    assert [(s.camera_id, s.start_sec, s.end_sec) for s in covers] == [("cam-wide", 10.0, 12.0)]


def test_a_cut_too_near_the_end_for_a_cover_gets_none() -> None:
    cams = [_speaker("cam-a", "trk-a"), _wide()]
    plan = direct_episode(
        duration_sec=10.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", 0.0, 10.0)],
        seams=[AudioSeam(9.8, track_id="trk-a")],
    )
    assert _spans(plan.shots) == [(0.0, 10.0, "cam-a", "primary speaker")]


def test_many_small_cuts_leave_the_speaker_on_screen_for_most_of_the_time() -> None:
    plan = direct_episode(
        duration_sec=90.0,
        cameras=[_speaker("cam-a", "trk-a"), _speaker("cam-b", "trk-b")],
        turns=[SpeechTurn("trk-a", 0.0, 90.0)],
        seams=[AudioSeam(float(t)) for t in range(3, 88, 3)],
    )
    listener = [s for s in plan.shots if s.camera_id == "cam-b"]
    assert sum(s.duration_sec for s in listener) <= 0.25 * 90.0
    # Each hides a cut: it starts on one.
    assert listener and all(s.start_sec % 3 == 0 for s in listener)


def test_silence_after_a_cover_stays_on_the_last_speaker() -> None:
    plan = direct_episode(
        duration_sec=42.0,
        cameras=[_speaker("cam-a", "trk-a"), _speaker("cam-b", "trk-b")],
        turns=[SpeechTurn("trk-a", 0.0, 20.0), SpeechTurn("trk-b", 20.3, 30.0)],
        seams=[AudioSeam(19.5)],
        config=DirectorConfig(max_shot_sec=30.0),
    )
    assert {s.camera_id for s in plan.shots if s.start_sec >= 19.5} == {"cam-b"}


def test_silence_after_a_cover_shows_someone_who_only_talked_during_it() -> None:
    plan = direct_episode(
        duration_sec=30.0,
        cameras=[_speaker("cam-a", "trk-a"), _speaker("cam-b", "trk-b"), _wide()],
        turns=[SpeechTurn("trk-a", 0.0, 19.8), SpeechTurn("trk-b", 20.3, 21.3)],
        seams=[AudioSeam(19.5)],
        config=DirectorConfig(max_shot_sec=30.0),
    )
    assert [s.camera_id for s in plan.shots] == ["cam-a", "cam-wide", "cam-b"]


@pytest.mark.parametrize("window", [(20.0, 44.0), (15.0, 28.0)])
def test_directing_a_part_again_keeps_the_covers_around_its_ends(
    window: tuple[float, float],
) -> None:
    start, end = window
    show = {
        "duration_sec": 60.0,
        "cameras": [_speaker("cam-a", "trk-a"), _speaker("cam-b", "trk-b")],
        "turns": [SpeechTurn("trk-a", 0.0, 60.0)],
        "seams": [AudioSeam(20.0), AudioSeam(25.0), AudioSeam(28.0)],
        "config": DirectorConfig(max_shot_sec=30.0),
    }
    plan = direct_episode(**show)
    assert [s.start_sec for s in plan.shots if s.reason == "seam cover"] == [20.0, 28.0]
    again = redirect_window(plan, seam_sec=(start + end) / 2, window_sec=(end - start) / 2, **show)
    assert [(s.start_sec, s.camera_id) for s in again.shots] == [
        (s.start_sec, s.camera_id) for s in plan.shots
    ]


def test_directing_a_part_again_puts_no_cutaway_before_a_cover_that_stays() -> None:
    show = {
        "duration_sec": 60.0,
        "cameras": [_speaker("cam-a", "trk-a"), _speaker("cam-b", "trk-b")],
        "turns": [SpeechTurn("trk-a", 0.0, 60.0)],
        "seams": [AudioSeam(30.0)],
    }
    again = redirect_window(direct_episode(**show), seam_sec=22.5, window_sec=7.5, **show)
    assert next(s.camera_id for s in again.shots if s.end_sec == 30.0) == "cam-a"


def test_a_locked_shot_is_not_covered_by_its_own_camera() -> None:
    kept = [
        DirectorShot("shot-0001", 0.0, 15.0, camera_id="cam-a"),
        DirectorShot("shot-0002", 15.0, 20.0, camera_id="cam-b", origin="pinned"),
        DirectorShot("shot-0003", 20.0, 40.0, camera_id="cam-a"),
    ]
    plan = redirect_window(
        kept,
        seam_sec=20.0,
        duration_sec=40.0,
        cameras=[_speaker("cam-a", "trk-a"), _speaker("cam-b", "trk-b")],
        turns=[SpeechTurn("trk-a", 0.0, 40.0)],
        seams=[AudioSeam(20.0)],
        config=DirectorConfig(max_shot_sec=30.0),
    )
    assert next(s.camera_id for s in plan.shots if s.start_sec == 20.0) == "cam-a"


def test_a_cover_is_not_the_camera_that_stands_in_for_the_speaker() -> None:
    plan = direct_episode(
        duration_sec=60.0,
        cameras=[
            _speaker("cam-a", "trk-a", available_spans=(TimeSpan(0.0, 5.0),)),
            _speaker("cam-b", "trk-b"),
            _wide(),
        ],
        turns=[SpeechTurn("trk-a", 0.0, 60.0)],
        seams=[AudioSeam(20.0), AudioSeam(30.0)],
    )
    shown = {t: next(s for s in plan.shots if s.start_sec <= t < s.end_sec) for t in (19, 20, 30)}
    assert [s.camera_id for s in shown.values()] == ["cam-wide", "cam-b", "cam-b"]


def test_a_cut_that_can_not_be_covered_leaves_the_next_one_its_cover() -> None:
    plan = direct_episode(
        duration_sec=40.0,
        cameras=[_speaker("cam-a", "trk-a"), _speaker("cam-b", "trk-b")],
        turns=[SpeechTurn("trk-a", 0.0, 20.0), SpeechTurn("trk-b", 20.0, 40.0)],
        seams=[AudioSeam(21.0), AudioSeam(25.0)],
    )
    assert [s.start_sec for s in plan.shots if s.reason == "seam cover"] == [25.0]


@pytest.mark.parametrize("length", [13.0, 16.0, 20.0, 24.0])
def test_a_long_turn_ends_on_the_person_who_talks(length: float) -> None:
    plan = direct_episode(
        duration_sec=length + 10.0,
        cameras=[_speaker("cam-a", "trk-a"), _speaker("cam-b", "trk-b")],
        turns=[SpeechTurn("trk-a", 0.0, length), SpeechTurn("trk-b", length, length + 10.0)],
    )
    away = [s for s in plan.shots if s.start_sec < length - 0.5 and s.camera_id == "cam-b"]
    # Less than two shots after the split are one.
    assert sum(min(s.end_sec, length) - s.start_sec for s in away) < 4.0


def test_a_missing_moment_of_the_other_camera_does_not_end_the_cutaways() -> None:
    plan = direct_episode(
        duration_sec=120.0,
        cameras=[
            _speaker("cam-a", "trk-a"),
            _speaker(
                "cam-b", "trk-b", available_spans=(TimeSpan(0.0, 10.0), TimeSpan(20.0, 120.0))
            ),
        ],
        turns=[SpeechTurn("trk-a", 0.0, 120.0)],
    )
    assert max(s.duration_sec for s in plan.shots) <= 24.0


def test_the_wide_shows_someone_without_a_camera_of_their_own() -> None:
    plan = direct_episode(
        duration_sec=30.0,
        cameras=[
            _speaker("cam-a", "trk-a"),
            _speaker("cam-c", "trk-c", available_spans=(TimeSpan(0.0, 15.0),)),
            CameraAngle("cam-wide", role="wide", follows_track_id="trk-a", priority=5),
        ],
        turns=[
            SpeechTurn("trk-a", 0.0, 10.0),
            SpeechTurn("trk-b", 10.0, 20.0),
            SpeechTurn("trk-c", 20.0, 30.0),
        ],
    )
    shown = {t: next(s for s in plan.shots if s.start_sec <= t < s.end_sec) for t in (5, 15, 25)}
    assert [s.camera_id for s in shown.values()] == ["cam-a", "cam-wide", "cam-wide"]


def test_a_show_whose_first_camera_starts_a_moment_late_opens_on_it() -> None:
    late = _speaker("cam-a", "trk-a", available_spans=(TimeSpan(0.0004, 10.0),))
    plan = direct_episode(
        duration_sec=10.0,
        cameras=[late, _speaker("cam-b", "trk-b")],
        turns=[SpeechTurn("trk-a", 0.0, 10.0)],
    )
    assert _spans(plan.shots) == [(0.0, 10.0, "cam-a", "primary speaker")]


@pytest.mark.parametrize(
    ("spans", "expected"),
    [
        # Stops just after it would come on.
        ((TimeSpan(0.0, 10.0),), [(0.0, 10.0, "cam-a"), (10.0, 20.0, "cam-a")]),
        # Starts a moment after the show.
        ((TimeSpan(0.0004, 20.0),), [(0.0, 9.88, "cam-a"), (9.88, 20.0, "cam-b")]),
    ],
)
def test_no_flash_where_a_camera_starts_or_stops(
    spans: tuple[TimeSpan, ...], expected: list[tuple[float, float, str]]
) -> None:
    plan = direct_episode(
        duration_sec=20.0,
        cameras=[_speaker("cam-a", "trk-a"), _speaker("cam-b", "trk-b", available_spans=spans)],
        turns=[SpeechTurn("trk-a", 0.0, 10.0), SpeechTurn("trk-b", 10.0, 20.0)],
    )
    assert [(s.start_sec, s.end_sec, s.camera_id) for s in plan.shots] == expected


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
    assert [(s.camera_id, s.start_sec, s.end_sec) for s in covers] == [("cam-cut", 5.0, 7.0)]


def test_cuts_near_the_end_of_a_short_episode_add_no_cover() -> None:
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
    assert all(s.reason != "seam cover" for s in plan.shots)
