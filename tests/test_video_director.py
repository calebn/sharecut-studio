"""Deterministic unit tests for the pure multicam windowed director engine (VID-09 Slice 0)."""

from __future__ import annotations

import pytest

from podcast_mcp.engines.video_director import direct_episode, redirect_window
from podcast_mcp.engines.video_director_types import (
    CUT_LEAD_SEC,
    HOLD_HOLE_MAX_SEC,
    INTERJECTION_MAX_SEC,
    MAX_SHOT_SEC,
    MIN_SHOT_SEC,
    MIN_SYNC_CONFIDENCE,
    WINDOW_HALF_SEC,
    AudioSeam,
    CameraAngle,
    DirectorConfig,
    DirectorPlan,
    DirectorShot,
    SpeechTurn,
    TimeSpan,
)


def _assert_contiguous_plan(plan: DirectorPlan, expected_duration: float) -> None:
    assert plan.duration_sec == pytest.approx(expected_duration)
    if expected_duration == 0.0:
        assert plan.shots == ()
        return
    assert len({s.shot_id for s in plan.shots}) == len(plan.shots)
    assert plan.shots[0].start_sec == 0.0
    assert plan.shots[-1].end_sec == pytest.approx(expected_duration)
    for idx, shot in enumerate(plan.shots):
        assert shot.end_sec > shot.start_sec
        if idx > 0:
            assert shot.start_sec == pytest.approx(plan.shots[idx - 1].end_sec)


def _default_cameras(*, include_wide: bool = True) -> list[CameraAngle]:
    cams = [
        CameraAngle(
            "cam-a",
            role="speaker",
            follows_track_id="trk-a",
            synced=True,
            sync_confidence=8.5,
            priority=0,
        ),
        CameraAngle(
            "cam-b",
            role="speaker",
            follows_track_id="trk-b",
            synced=True,
            sync_confidence=7.2,
            priority=1,
        ),
    ]
    if include_wide:
        cams.append(
            CameraAngle(
                "cam-wide",
                role="wide",
                follows_track_id=None,
                synced=True,
                sync_confidence=6.0,
                priority=2,
            )
        )
    return cams


def test_director_constants_and_validation() -> None:
    assert MIN_SHOT_SEC == 2.0
    assert MAX_SHOT_SEC == 12.0
    assert INTERJECTION_MAX_SEC == 0.8
    assert CUT_LEAD_SEC == 0.120
    assert HOLD_HOLE_MAX_SEC == 0.5
    assert WINDOW_HALF_SEC == 12.0
    assert MIN_SYNC_CONFIDENCE == 3.0

    with pytest.raises(ValueError, match="finite"):
        TimeSpan(float("nan"), 1.0)
    with pytest.raises(ValueError, match="min_shot_sec"):
        DirectorConfig(min_shot_sec=0.0)
    with pytest.raises(ValueError, match="max_shot_sec"):
        DirectorConfig(min_shot_sec=5.0, max_shot_sec=3.0)
    with pytest.raises(ValueError, match="Duplicate camera_id"):
        direct_episode(
            duration_sec=5.0,
            cameras=[CameraAngle("cam-a"), CameraAngle("cam-a")],
            turns=[],
        )
    empty = direct_episode(duration_sec=0.0, cameras=_default_cameras(), turns=[])
    _assert_contiguous_plan(empty, 0.0)
    assert empty.summary() == "Director made 0 switches"


def test_deterministic_switching_with_120ms_cut_lead() -> None:
    cams = _default_cameras()
    turns = [
        SpeechTurn("trk-a", start_sec=0.0, end_sec=5.0, first_word_sec=0.05),
        SpeechTurn("trk-b", start_sec=5.0, end_sec=11.0, first_word_sec=5.0),
    ]
    plan1 = direct_episode(duration_sec=11.0, cameras=cams, turns=turns)
    plan2 = direct_episode(duration_sec=11.0, cameras=cams, turns=turns)
    assert plan1 == plan2
    _assert_contiguous_plan(plan1, 11.0)

    assert len(plan1.shots) == 2
    assert plan1.shots[0].camera_id == "cam-a"
    assert plan1.shots[0].end_sec == pytest.approx(5.0 - CUT_LEAD_SEC)
    assert plan1.shots[1].camera_id == "cam-b"
    assert plan1.shots[1].start_sec == pytest.approx(4.88)
    assert plan1.shots[1].reason == "cut lead 120ms"
    assert plan1.switch_count == 1
    assert plan1.summary() == "Director made 1 switch"


def test_short_interjection_under_0_8s_does_not_steal_camera() -> None:
    cams = _default_cameras()
    turns = [
        SpeechTurn("trk-a", start_sec=0.0, end_sec=4.0),
        SpeechTurn("trk-b", start_sec=4.0, end_sec=4.79),
        SpeechTurn("trk-a", start_sec=4.8, end_sec=10.0),
    ]
    plan = direct_episode(duration_sec=10.0, cameras=cams, turns=turns)
    _assert_contiguous_plan(plan, 10.0)
    assert len(plan.shots) == 1
    assert plan.shots[0].camera_id == "cam-a"
    assert plan.switch_count == 0


def test_min_shot_sec_prevents_sub_2s_rapid_strobe() -> None:
    cams = _default_cameras()
    turns = [
        SpeechTurn("trk-a", start_sec=0.0, end_sec=1.0),
        SpeechTurn("trk-b", start_sec=1.0, end_sec=2.5),
        SpeechTurn("trk-a", start_sec=2.5, end_sec=6.0),
    ]
    plan = direct_episode(duration_sec=6.0, cameras=cams, turns=turns)
    _assert_contiguous_plan(plan, 6.0)
    for shot in plan.shots:
        assert shot.duration_sec >= MIN_SHOT_SEC - 1e-6


def test_delayed_switch_waits_for_min_shot_sec() -> None:
    cams = _default_cameras()
    turns = [
        SpeechTurn("trk-a", start_sec=0.0, end_sec=1.0),
        SpeechTurn("trk-b", start_sec=1.0, end_sec=7.0),
    ]
    plan = direct_episode(duration_sec=7.0, cameras=cams, turns=turns)
    _assert_contiguous_plan(plan, 7.0)
    assert [(s.start_sec, s.end_sec, s.camera_id) for s in plan.shots] == [
        (0.0, 2.0, "cam-a"),
        (2.0, 7.0, "cam-b"),
    ]


def test_max_shot_sec_breaks_long_monologue_with_wide_and_respects_single_cam() -> None:
    cams = _default_cameras(include_wide=True)
    plan = direct_episode(
        duration_sec=30.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", start_sec=0.0, end_sec=30.0)],
    )
    _assert_contiguous_plan(plan, 30.0)
    assert all(s.duration_sec <= MAX_SHOT_SEC + 1e-6 for s in plan.shots)
    assert all(s.duration_sec >= MIN_SHOT_SEC - 1e-6 for s in plan.shots)
    assert any(s.camera_id == "cam-wide" and s.reason == "long shot cutaway" for s in plan.shots)
    assert plan.summary() == f"Director made {plan.switch_count} switches"

    # Tail just over 12s (13s) splits at 11s + 2s rather than 12s + 1s.
    edge_plan = direct_episode(
        duration_sec=13.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", start_sec=0.0, end_sec=13.0)],
    )
    _assert_contiguous_plan(edge_plan, 13.0)
    assert [(s.duration_sec, s.camera_id) for s in edge_plan.shots] == [
        (11.0, "cam-a"),
        (2.0, "cam-wide"),
    ]

    # Only one synced camera: stays on it rather than inventing switches.
    single_plan = direct_episode(
        duration_sec=20.0,
        cameras=[
            CameraAngle(
                "cam-a", role="speaker", follows_track_id="trk-a", synced=True, sync_confidence=5.0
            )
        ],
        turns=[SpeechTurn("trk-a", start_sec=0.0, end_sec=20.0)],
    )
    _assert_contiguous_plan(single_plan, 20.0)
    assert len(single_plan.shots) == 1
    assert single_plan.shots[0].camera_id == "cam-a"


def test_unsynced_or_low_confidence_camera_is_never_selected() -> None:
    cams = [
        CameraAngle(
            "cam-a",
            role="speaker",
            follows_track_id="trk-a",
            synced=True,
            sync_confidence=3.0,
            priority=0,
        ),
        CameraAngle(
            "cam-b-flag",
            role="speaker",
            follows_track_id="trk-b",
            synced=False,
            sync_confidence=9.0,
            priority=1,
        ),
        CameraAngle(
            "cam-c-low",
            role="speaker",
            follows_track_id="trk-c",
            synced=True,
            sync_confidence=2.99,
            priority=2,
        ),
        CameraAngle(
            "cam-wide",
            role="wide",
            follows_track_id=None,
            synced=True,
            sync_confidence=None,
            priority=3,
        ),
    ]
    turns = [
        SpeechTurn("trk-a", start_sec=0.0, end_sec=4.0),
        SpeechTurn("trk-b", start_sec=4.0, end_sec=8.0),
        SpeechTurn("trk-c", start_sec=8.0, end_sec=12.0),
    ]
    plan = direct_episode(duration_sec=12.0, cameras=cams, turns=turns)
    _assert_contiguous_plan(plan, 12.0)
    assert plan.skipped_unsynced_camera_ids == ("cam-b-flag", "cam-c-low")
    chosen_ids = {s.camera_id for s in plan.shots}
    assert "cam-b-flag" not in chosen_ids
    assert "cam-c-low" not in chosen_ids
    assert "cam-a" in chosen_ids

    all_unsynced = direct_episode(
        duration_sec=4.0,
        cameras=[
            CameraAngle("cam-x", synced=False),
            CameraAngle("cam-y", synced=True, sync_confidence=1.5),
        ],
        turns=[],
    )
    _assert_contiguous_plan(all_unsynced, 4.0)
    assert len(all_unsynced.shots) == 1
    assert all_unsynced.shots[0].kind == "no_camera"
    assert all_unsynced.shots[0].camera_id is None
    assert all_unsynced.no_camera_spans == (TimeSpan(0.0, 4.0),)


def test_seam_cover_covers_cut_but_pad_and_mute_keep_rolling() -> None:
    cams = _default_cameras()
    turns = [SpeechTurn("trk-a", start_sec=0.0, end_sec=12.0)]

    cut_plan = direct_episode(
        duration_sec=12.0,
        cameras=cams,
        turns=turns,
        seams=[AudioSeam(time_sec=6.0, track_id="trk-a", kind="cut")],
    )
    _assert_contiguous_plan(cut_plan, 12.0)
    seam_shot = next(s for s in cut_plan.shots if s.start_sec <= 6.0 < s.end_sec)
    assert seam_shot.camera_id == "cam-wide"
    assert seam_shot.reason == "seam cover"
    assert seam_shot.duration_sec >= MIN_SHOT_SEC - 1e-6

    # A cut soon after a change of camera stays on the speaker: a cover can't start on it.
    early_cut_plan = direct_episode(
        duration_sec=10.0,
        cameras=cams,
        turns=[
            SpeechTurn("trk-b", start_sec=0.0, end_sec=4.0),
            SpeechTurn("trk-a", start_sec=4.0, end_sec=10.0),
        ],
        seams=[AudioSeam(time_sec=4.8, track_id="trk-a", kind="cut")],
    )
    _assert_contiguous_plan(early_cut_plan, 10.0)
    early_seam_shot = next(s for s in early_cut_plan.shots if s.start_sec <= 4.8 < s.end_sec)
    assert early_seam_shot.camera_id == "cam-a"
    assert all(s.duration_sec >= MIN_SHOT_SEC - 1e-6 for s in early_cut_plan.shots)

    # D-video-picture-rule #1: pad and mute keep the active camera rolling.
    roll_plan = direct_episode(
        duration_sec=10.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", start_sec=0.0, end_sec=10.0)],
        seams=[
            AudioSeam(time_sec=4.0, track_id="trk-a", kind="pad"),
            AudioSeam(time_sec=7.0, track_id="trk-a", kind="mute"),
        ],
    )
    _assert_contiguous_plan(roll_plan, 10.0)
    assert len(roll_plan.shots) == 1
    assert roll_plan.shots[0].camera_id == "cam-a"


def test_picture_rule_holes_hold_fallback_and_no_camera_slate() -> None:
    # Hole <= 0.5s holds last frame; hole > 0.5s falls back; all missing -> no_camera.
    cams = [
        CameraAngle(
            "cam-a",
            role="speaker",
            follows_track_id="trk-a",
            synced=True,
            available_spans=(
                TimeSpan(0.0, 3.0),
                # [3.0, 3.5) = 0.5s hole -> hold!
                TimeSpan(3.5, 6.0),
                # [6.0, 8.0) = 2.0s hole -> > 0.5s fallback to cam-wide on [6.0, 7.0), then no_camera on [7.0, 8.0)
                TimeSpan(8.0, 10.0),
            ),
        ),
        CameraAngle(
            "cam-wide",
            role="wide",
            synced=True,
            available_spans=(TimeSpan(0.0, 7.0), TimeSpan(8.0, 10.0)),
        ),
    ]
    plan = direct_episode(
        duration_sec=10.0,
        cameras=cams,
        turns=[SpeechTurn("trk-a", start_sec=0.0, end_sec=10.0)],
    )
    _assert_contiguous_plan(plan, 10.0)

    by_interval = [(s.start_sec, s.end_sec, s.kind, s.camera_id) for s in plan.shots]
    assert (3.0, 3.5, "hold", "cam-a") in by_interval
    hold_shot = next(s for s in plan.shots if s.kind == "hold")
    assert hold_shot.held_from_sec == pytest.approx(3.0)
    assert (6.0, 7.0, "camera", "cam-wide") in by_interval
    assert (7.0, 8.0, "no_camera", None) in by_interval
    assert plan.no_camera_spans == (TimeSpan(7.0, 8.0),)

    # Leading hole at t=0 has no prior frame so it falls back instead of holding empty air.
    lead_hole_plan = direct_episode(
        duration_sec=6.0,
        cameras=[
            CameraAngle(
                "cam-a",
                role="speaker",
                follows_track_id="trk-a",
                available_spans=(TimeSpan(0.4, 6.0),),
            ),
            CameraAngle("cam-wide", role="wide"),
        ],
        turns=[SpeechTurn("trk-a", start_sec=0.0, end_sec=6.0)],
    )
    _assert_contiguous_plan(lead_hole_plan, 6.0)
    assert lead_hole_plan.shots[0].kind == "camera"
    assert lead_hole_plan.shots[0].camera_id == "cam-wide"
    assert lead_hole_plan.shots[0].reason == "hole fallback"


def test_redirect_window_preserves_outside_and_pinned_reviewed_commented_shots() -> None:
    cams = _default_cameras()
    initial_turns = [
        SpeechTurn("trk-a", start_sec=0.0, end_sec=10.0),
        SpeechTurn("trk-b", start_sec=10.0, end_sec=25.0),
        SpeechTurn("trk-a", start_sec=25.0, end_sec=35.0),
        SpeechTurn("trk-b", start_sec=35.0, end_sec=50.0),
    ]
    base = direct_episode(duration_sec=50.0, cameras=cams, turns=initial_turns)
    _assert_contiguous_plan(base, 50.0)

    # Lock three shots inside the target [18.0, 42.0] window: pinned, reviewed, and commented.
    locked_shots = list(base.shots)
    edited: list[DirectorShot] = []
    for sh in locked_shots:
        if abs(sh.start_sec - 24.88) < 0.2:
            edited.append(
                DirectorShot(
                    shot_id="pinned-mid",
                    start_sec=sh.start_sec,
                    end_sec=28.0,
                    kind="camera",
                    camera_id="cam-wide",
                    origin="pinned",
                    reason="pinned",
                )
            )
            edited.append(
                DirectorShot(
                    shot_id="reviewed-mid",
                    start_sec=28.0,
                    end_sec=31.0,
                    kind="camera",
                    camera_id="cam-b",
                    origin="auto",
                    reviewed=True,
                    reason="reviewed",
                )
            )
            edited.append(
                DirectorShot(
                    shot_id="commented-mid",
                    start_sec=31.0,
                    end_sec=sh.end_sec,
                    kind="camera",
                    camera_id="cam-a",
                    origin="auto",
                    commented=True,
                    reason="commented",
                )
            )
        else:
            edited.append(sh)

    # Apply a 1-word Script cut edit at seam_sec=30.0 (window [18.0, 42.0]) changing unlocked speech inside window.
    updated_turns = [
        SpeechTurn("trk-a", start_sec=0.0, end_sec=10.0),
        SpeechTurn("trk-b", start_sec=10.0, end_sec=20.0),
        SpeechTurn("trk-a", start_sec=20.0, end_sec=40.0),
        SpeechTurn("trk-b", start_sec=40.0, end_sec=50.0),
    ]
    re_plan = redirect_window(
        edited,
        seam_sec=30.0,
        duration_sec=50.0,
        cameras=cams,
        turns=updated_turns,
        seams=[AudioSeam(time_sec=30.0, track_id="trk-a", kind="cut")],
    )
    _assert_contiguous_plan(re_plan, 50.0)

    # 1) Timeline strictly outside [18.0, 42.0] matches pre-edit verbatim (including outside halves of straddling shots).
    for sample_t in (0.5, 5.0, 9.8, 9.9, 14.0, 17.99, 42.01, 45.0, 48.0, 49.9):
        before_sh = next(s for s in edited if s.start_sec <= sample_t < s.end_sec)
        after_sh = next(s for s in re_plan.shots if s.start_sec <= sample_t < s.end_sec)
        assert (after_sh.camera_id, after_sh.kind, after_sh.origin) == (
            before_sh.camera_id,
            before_sh.kind,
            before_sh.origin,
        )
    strictly_outside_before = [s for s in edited if s.end_sec <= 18.0 or s.start_sec >= 42.0]
    for sh in strictly_outside_before:
        assert any(
            (s.start_sec, s.end_sec, s.camera_id, s.kind, s.origin)
            == (sh.start_sec, sh.end_sec, sh.camera_id, sh.kind, sh.origin)
            for s in re_plan.shots
        )

    # 2) Pinned, reviewed, and commented shots inside [18.0, 42.0] never changed.
    by_id = {s.shot_id: s for s in re_plan.shots}
    assert by_id["pinned-mid"].camera_id == "cam-wide"
    assert by_id["pinned-mid"].origin == "pinned"
    assert by_id["reviewed-mid"].camera_id == "cam-b"
    assert by_id["reviewed-mid"].reviewed is True
    assert by_id["commented-mid"].camera_id == "cam-a"
    assert by_id["commented-mid"].commented is True

    # 3) Unlocked region inside [18.0, 24.88) actually adapted to the updated turn (cam-a at 20s).
    unlocked_win = [
        s for s in re_plan.shots if s.start_sec >= 18.0 and s.end_sec <= 24.9 and not s.is_locked
    ]
    assert any(s.camera_id == "cam-a" for s in unlocked_win)


def test_unique_shot_ids_tail_min_shot_and_bool_guard() -> None:
    cams = _default_cameras()
    # Tail turn starting 1.0s before end must NOT trigger a <2.0s tail flash shot.
    tail_plan = direct_episode(
        duration_sec=10.0,
        cameras=cams,
        turns=[
            SpeechTurn("trk-a", start_sec=0.0, end_sec=9.0),
            SpeechTurn("trk-b", start_sec=9.0, end_sec=10.0),
        ],
    )
    _assert_contiguous_plan(tail_plan, 10.0)
    assert all(s.duration_sec >= MIN_SHOT_SEC - 1e-6 for s in tail_plan.shots)
    assert tail_plan.shots[-1].camera_id == "cam-a"

    # Preserved higher shot-000N IDs must never collide with recomputed shots inside the window.
    base_shots = [
        DirectorShot("shot-0001", 0.0, 10.0, camera_id="cam-a", reason="primary speaker"),
        DirectorShot("shot-0005", 10.0, 20.0, camera_id="cam-b", reason="cut lead 120ms"),
        DirectorShot(
            "shot-0003", 20.0, 23.0, camera_id="cam-wide", origin="pinned", reason="pinned"
        ),
        DirectorShot("shot-0002", 23.0, 35.0, camera_id="cam-a", reason="primary speaker"),
        DirectorShot("shot-0004", 35.0, 45.0, camera_id="cam-b", reason="cut lead 120ms"),
    ]
    updated = redirect_window(
        base_shots,
        seam_sec=18.0,
        duration_sec=45.0,
        cameras=cams,
        turns=[
            SpeechTurn("trk-a", start_sec=0.0, end_sec=8.0),
            SpeechTurn("trk-b", start_sec=8.0, end_sec=16.0),
            SpeechTurn("trk-a", start_sec=16.0, end_sec=35.0),
            SpeechTurn("trk-b", start_sec=35.0, end_sec=45.0),
        ],
    )
    _assert_contiguous_plan(updated, 45.0)
    unlocked_mid = [s for s in updated.shots if not s.is_locked and 6.0 <= s.start_sec < 30.0]
    assert all(s.duration_sec >= MIN_SHOT_SEC - 1e-6 for s in unlocked_mid)

    with pytest.raises(ValueError, match="finite"):
        direct_episode(duration_sec=True, cameras=cams, turns=[])


def test_pause_seam_cover_uses_active_speaker_and_full_span_media() -> None:
    cams = [
        CameraAngle("cam-a", role="speaker", follows_track_id="trk-a", priority=0),
        CameraAngle("cam-b", role="speaker", follows_track_id="trk-b", priority=1),
        CameraAngle(
            "cam-wide",
            role="wide",
            priority=2,
            # Partial hole inside [4.5, 6.5) so cam-wide cannot cover a seam at 5.0 cleanly.
            available_spans=(TimeSpan(0.0, 5.2), TimeSpan(5.6, 12.0)),
        ),
    ]
    turns = [
        SpeechTurn("trk-a", start_sec=0.0, end_sec=4.5),
        SpeechTurn("trk-a", start_sec=5.5, end_sec=12.0),
    ]
    # Seam at 5.0 sits in the inter-turn pause; cam-wide lacks full span so cam-b covers instead.
    plan = direct_episode(
        duration_sec=12.0,
        cameras=cams,
        turns=turns,
        seams=[AudioSeam(time_sec=5.0, track_id="trk-a", kind="cut")],
    )
    _assert_contiguous_plan(plan, 12.0)
    cover = next(s for s in plan.shots if s.start_sec <= 5.0 < s.end_sec)
    assert cover.camera_id == "cam-b"
    assert cover.reason == "seam cover"

    # Without the hole in cam-wide, pause seam at 5.0 picks cam-wide (NOT cam-a).
    full_wide = [cams[0], cams[1], CameraAngle("cam-wide", role="wide", priority=2)]
    wide_plan = direct_episode(
        duration_sec=12.0,
        cameras=full_wide,
        turns=turns,
        seams=[AudioSeam(time_sec=5.0, track_id="trk-a", kind="cut")],
    )
    _assert_contiguous_plan(wide_plan, 12.0)
    wide_cover = next(s for s in wide_plan.shots if s.start_sec <= 5.0 < s.end_sec)
    assert wide_cover.camera_id == "cam-wide"
    assert wide_cover.reason == "seam cover"
