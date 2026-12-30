"""The whole-stem fade merged into a track's envelope (pure)."""

from __future__ import annotations

import math
import uuid

import pytest

from podcast_mcp.edits.envelope_ripple import level_before
from podcast_mcp.engines.ducking import (
    BASE_PREFIX,
    MIX_DUCK_BASE_PREFIX,
    MIX_DUCK_GENERATED_PREFIX,
    DuckingParams,
    EnvPoint,
    generated_point_id,
    plan_envelope,
    restore_base,
)
from podcast_mcp.engines.envelope_fades import (
    FADE_PREFIX,
    SLOTS,
    fade_point_id,
    fade_targets,
    merge_fades,
)
from podcast_mcp.engines.envelope_ids import DIP_SEAM_PREFIX, content_hash
from podcast_mcp.engines.play_audit import envelope_audio_payload
from podcast_mcp.models import AutomationEnvelope, AutomationPoint


def legacy(dur: float, fade_in: float, fade_out: float) -> list[tuple[float, float]]:
    """What the step wrote before the merge: four points, uuid ids."""
    return [(0.0, 0.0), (fade_in, 1.0), (max(fade_in, dur - fade_out), 1.0), (dur, 0.0)]


def tv(points) -> list[tuple[float, float]]:
    return [(p.time, p.value) for p in points]


def fades(points) -> list[EnvPoint]:
    return [p for p in points if p.id.startswith(FADE_PREFIX)]


def merged(points, dur=10.0, fade_in=2.0, fade_out=3.0) -> list[EnvPoint]:
    return merge_fades(points, dur, fade_in, fade_out).points


def lowered(slot: str, time: float, nominal: float, low: float) -> EnvPoint:
    fade_id = fade_point_id(slot, time, nominal)
    return EnvPoint(f"{BASE_PREFIX}{fade_id}:{nominal!r}:{low!r}", time, low)


EXTRAS = {
    "none": [],
    "user": [EnvPoint(str(uuid.uuid4()), 1.0, 0.5), EnvPoint("mine", 6.0, 1.4)],
    "duck_g": [EnvPoint(generated_point_id(0.5, 0.25), 0.5, 0.25)],
    "duck_u": [EnvPoint("duck:u:abc", 4.0, 0.3)],
    "duck_b_other": [EnvPoint(f"{BASE_PREFIX}mine:1.0:0.2", 5.0, 0.2)],
    "duck_b_fade": [lowered("in1", 2.0, 1.0, 0.2)],
}


@pytest.mark.parametrize(
    "dur,fade_in,fade_out",
    [
        (dur, fade_in, fade_out)
        for dur in (1.0, 2.0, 3.5, 10.0, 90.25)
        for fade_in, fade_out in ((2.0, 3.0), (0.5, 0.5), (4.0, 4.0))
        if fade_in + fade_out <= dur
    ],
)
def test_an_empty_envelope_gets_the_legacy_shape_and_hash(dur, fade_in, fade_out) -> None:
    result = merge_fades([], dur, fade_in, fade_out).points
    assert tv(result) == legacy(dur, fade_in, fade_out)
    new = AutomationEnvelope(
        track_id="t", points=[AutomationPoint(id=p.id, time=p.time, value=p.value) for p in result]
    )
    old = AutomationEnvelope(
        track_id="t",
        points=[
            AutomationPoint(id=str(uuid.uuid4()), time=t, value=v)
            for t, v in legacy(dur, fade_in, fade_out)
        ],
    )
    assert envelope_audio_payload(new) == envelope_audio_payload(old)


@pytest.mark.parametrize("name", EXTRAS)
def test_a_second_run_changes_nothing(name) -> None:
    once = merged(EXTRAS[name])
    assert merged(once) == once
    assert merged(merged(once)) == once


@pytest.mark.parametrize("name", EXTRAS)
def test_extras_stay_verbatim_and_fade_slots_stay_four(name) -> None:
    result = merged(EXTRAS[name])
    for extra in EXTRAS[name]:
        assert extra in result
    assert len(result) == 4 + len(EXTRAS[name]) - (1 if name == "duck_b_fade" else 0)
    assert len({p.id for p in result}) == len(result)
    assert [p.time for p in result] == sorted(p.time for p in result)


def test_a_lowered_fade_point_is_kept_while_the_stem_is_unchanged() -> None:
    result = merged(EXTRAS["duck_b_fade"])
    assert EXTRAS["duck_b_fade"][0] in result
    assert sum(1 for p in result if "mix:fade:in1" in p.id) == 1
    assert merge_fades(EXTRAS["duck_b_fade"], 10.0, 2.0, 3.0).replaced_under_duck == 0


@pytest.mark.parametrize("name", EXTRAS)
def test_a_new_duration_moves_the_fade_and_leaves_the_rest(name) -> None:
    first = merged(EXTRAS[name])
    result = merge_fades(first, 20.0, 2.0, 3.0).points
    got = [p.time for p in result if "mix:fade:" in p.id]
    assert got == [t for t, _ in legacy(20.0, 2.0, 3.0)]
    assert not any(
        p.id.startswith(BASE_PREFIX) and "mix:fade" in p.id and p.time == 7.0 for p in result
    )
    for extra in EXTRAS[name]:
        assert extra in result
    assert len({p.id for p in result}) == len(result)


def _dip(start: float, end: float, dur: float) -> list[EnvPoint]:
    return plan_envelope([(start, end)], [], DEPTH, dur, 1000).points


def test_replacing_a_fade_point_next_to_a_dip_is_reported() -> None:
    first = merged(_dip(5.0, 6.0, 20.0), dur=20.0)
    assert merge_fades(first, 20.0, 2.0, 3.0).replaced_under_duck == 0
    assert merge_fades(merged([]), 20.0, 2.0, 3.0).replaced_under_duck == 0
    assert merge_fades(merged(EXTRAS["duck_b_fade"]), 20.0, 2.0, 3.0).replaced_under_duck == 0


def test_a_stem_shorter_than_fade_in_scales_fades_proportionally() -> None:
    result = merged([], dur=1.0, fade_in=2.0, fade_out=3.0)
    assert tv(result) == [(0.0, 0.0), (0.4, 1.0), (0.4, 1.0), (1.0, 0.0)]
    assert [p.time for p in result] == sorted(p.time for p in result)
    short = merged([], dur=3.0, fade_in=2.0, fade_out=3.0)
    assert [t for t, _ in tv(short)] == pytest.approx([0.0, 1.2, 1.2, 3.0])
    assert [v for _, v in tv(short)] == [0.0, 1.0, 1.0, 0.0]
    sym = merged([], dur=1.0, fade_in=2.0, fade_out=2.0)
    assert tv(sym) == [(0.0, 0.0), (0.5, 1.0), (0.5, 1.0), (1.0, 0.0)]
    assert tv(merged([], dur=1.0, fade_in=2.0, fade_out=0.0)) == [
        (0.0, 0.0),
        (1.0, 1.0),
        (1.0, 1.0),
        (1.0, 0.0),
    ]
    assert tv(merged([], dur=1.0, fade_in=0.0, fade_out=2.0)) == [
        (0.0, 0.0),
        (0.0, 1.0),
        (0.0, 1.0),
        (1.0, 0.0),
    ]
    assert tv(merged([], dur=10.0, fade_in=0.0, fade_out=0.0)) == [
        (0.0, 0.0),
        (0.0, 1.0),
        (10.0, 1.0),
        (10.0, 0.0),
    ]
    assert tv(merged([], dur=10.0, fade_in=-1.0, fade_out=-2.0)) == [
        (0.0, 0.0),
        (0.0, 1.0),
        (10.0, 1.0),
        (10.0, 0.0),
    ]


@pytest.mark.parametrize("dur", [0.0, -1.0, math.nan, math.inf])
def test_no_usable_duration_writes_no_fade(dur) -> None:
    assert fade_targets(dur, 2.0, 3.0) == []
    extras = EXTRAS["user"]
    assert merge_fades(extras, dur, 2.0, 3.0).points == extras
    assert merge_fades([], dur, 2.0, 3.0).points == []


def test_a_moved_fade_point_is_the_users_and_its_slot_is_not_regenerated() -> None:
    moved = EnvPoint(fade_point_id("in1", 2.0, 1.0), 1.0, 1.0)
    result = merged([moved])
    assert moved in result
    assert not any(
        p.id.startswith("mix:fade:in1:") and p is not moved and p != moved for p in result
    )
    assert len(fades(result)) == 4
    assert merged(result) == result


def test_user_points_inside_and_at_the_ends_keep_their_place() -> None:
    mine = [
        EnvPoint("u0", 0.0, 0.7),
        EnvPoint("u1", 1.0, 0.5),
        EnvPoint("u2", 9.0, 0.5),
        EnvPoint("u3", 10.0, 0.9),
        EnvPoint("u4", 12.0, 0.4),
    ]
    result = merged(mine)
    assert [p for p in result if not p.id.startswith(FADE_PREFIX)] == mine
    times = [p.time for p in result]
    assert times == sorted(times)
    # The music still starts from silence.
    assert result[0].id == "u0" and result[1].id.startswith("mix:fade:in0:")
    assert result[-1].id == "u4" and result[-2].id == "u3"
    assert result[-3].id.startswith("mix:fade:out1:")


def test_a_zero_fade_in_keeps_the_start_step_in_order() -> None:
    result = merged([], dur=10.0, fade_in=0.0, fade_out=3.0)
    assert [p.id.split(":")[2] for p in result] == list(SLOTS)
    assert tv(result) == legacy(10.0, 0.0, 3.0)
    assert merged(result, fade_in=0.0) == result


def test_a_zero_fade_out_keeps_the_end_step_in_order() -> None:
    result = merged([], dur=10.0, fade_in=2.0, fade_out=0.0)
    assert [p.id.split(":")[2] for p in result] == list(SLOTS)
    assert tv(result) == legacy(10.0, 2.0, 0.0)
    assert tv(result)[-2:] == [(10.0, 1.0), (10.0, 0.0)]
    assert merged(result, fade_out=0.0) == result


def test_a_line_drawn_before_the_first_mix_keeps_its_level() -> None:
    """The whole line dragged down saves a point at each end. The mix used to play it at full
    level from the end of the fade in to the start of the fade out."""
    mine = [EnvPoint("a", 0.0, 0.5), EnvPoint("b", 10.0, 0.5)]
    result = merged(mine)
    assert tv(result) == [
        (0.0, 0.5),
        (0.0, 0.0),
        (2.0, 0.5),
        (7.0, 0.5),
        (10.0, 0.0),
        (10.0, 0.5),
    ]
    assert merged(result) == result


def test_a_fade_ends_on_a_sloping_line_also_when_the_stem_changes() -> None:
    first = merged([EnvPoint("a", 0.0, 1.0), EnvPoint("b", 10.0, 0.5)])
    assert [p.value for p in fades(first)] == [0.0, 0.9, 0.65, 0.0]
    longer = merge_fades(first, 20.0, 2.0, 3.0).points
    assert [(p.time, p.value) for p in fades(longer)][1:3] == [(2.0, 0.9), (17.0, 0.5)]
    shorter = merge_fades(first, 8.0, 2.0, 3.0).points
    assert [round(p.value, 9) for p in fades(shorter)] == [0.0, 0.9, 0.75, 0.0]


def test_another_stem_length_and_back_gives_the_same_curve() -> None:
    first = merged([EnvPoint("a", 0.0, 0.2), EnvPoint("b", 5.0, 1.0), EnvPoint("c", 10.0, 0.2)])
    other = merge_fades(first, 6.0, 1.0, 1.0).points
    assert merged(other) == first


def test_a_dips_seam_point_is_not_the_users_line() -> None:
    """A cut after ducking leaves one, and the music must not stay at the dip's level."""
    seam = EnvPoint(DIP_SEAM_PREFIX + content_hash(8.0, 0.2), 8.0, 0.2)
    assert [p.value for p in fades(merged([seam]))] == [0.0, 1.0, 1.0, 0.0]


@pytest.mark.parametrize("fade_out", [0.0, 0.0001])
def test_no_fade_out_keeps_a_line_that_ends_a_moment_early_level(fade_out) -> None:
    result = merged([EnvPoint("a", 0.0, 0.5), EnvPoint("b", 9.9998, 0.5)], fade_out=fade_out)
    assert [p.value for p in result if p.time > 0 and p.time < 9.9999] == [0.5, 0.5]


def test_no_fade_out_keeps_the_end_as_loud_when_the_length_was_rounded_down() -> None:
    """A file's length is read to a millionth of a second, so a point at its end can lie past it."""
    end = 646445 / 48_000
    points = [EnvPoint("a", 5.0, 0.5), EnvPoint("b", end, 0.5)]
    result = merge_fades(points, math.floor(end * 1e6) / 1e6, 2.0, 0.0).points
    assert level_before(result, 9.0) == pytest.approx(0.5)


def test_a_fade_that_is_there_already_keeps_its_level() -> None:
    """A point added between the fades of a mix makes the shape the user sees, so that stays."""
    first = merged([])
    mine = sorted([*first, EnvPoint("dip", 5.0, 0.3)], key=lambda p: p.time)
    assert merged(mine) == mine


@pytest.mark.parametrize("off", [0.0, 1e-9, 2e-5, 9e-4])
def test_a_point_a_moment_before_the_end_does_not_cancel_the_fade_out(off) -> None:
    result = merged([EnvPoint("a", 0.0, 0.5), EnvPoint("b", 10.0 - off, 0.5)])
    assert [p.id.split(":")[2] if ":" in p.id else p.id for p in result][-2:] == ["out1", "b"]
    assert result[-2].value == 0.0
    assert merged(result) == result


def test_points_beyond_the_stem_are_kept() -> None:
    beyond = [EnvPoint("late", 30.0, 0.3), EnvPoint(generated_point_id(40.0, 0.1), 40.0, 0.1)]
    result = merged(beyond)
    assert result[-2:] == beyond
    assert merged(result) == result


def test_a_tie_puts_the_users_point_after_the_fade_point() -> None:
    result = merged([EnvPoint("u", 2.0, 0.5)])
    ids = [p.id for p in result if p.time == 2.0]
    assert ids[0].startswith("mix:fade:in1:") and ids[1] == "u"


def _uuid_fade(dur=10.0, fade_in=2.0, fade_out=3.0) -> list[EnvPoint]:
    return [EnvPoint(str(uuid.uuid4()), t, v) for t, v in legacy(dur, fade_in, fade_out)]


def test_the_legacy_uuid_fade_is_adopted_not_duplicated() -> None:
    result = merged(_uuid_fade())
    assert len(result) == 4 and all(p.id.startswith(FADE_PREFIX) for p in result)
    assert tv(result) == legacy(10.0, 2.0, 3.0)
    assert tv(merged(_uuid_fade(dur=12.0))) == legacy(10.0, 2.0, 3.0)


def test_a_four_point_envelope_of_another_shape_is_kept() -> None:
    mine = [
        EnvPoint(str(uuid.uuid4()), t, v)
        for t, v in [(0.0, 0.0), (1.0, 0.5), (5.0, 1.0), (9.0, 0.0)]
    ]
    assert all(p in merged(mine) for p in mine) and len(merged(mine)) == 8
    named = [EnvPoint(f"p{i}", p.time, p.value) for i, p in enumerate(_uuid_fade())]
    assert len(merged(named)) == 8


def test_the_legacy_shape_is_adopted_once() -> None:
    once = merged(_uuid_fade())
    assert merged(once) == once and len(once) == 4


DEPTH = DuckingParams(depth_db=-18.0)


def test_ducking_then_a_merge_then_ducking_keeps_the_dip_and_four_fade_points() -> None:
    spans = [(3.0, 4.0), (7.5, 9.5)]
    points = merged([])
    plan = plan_envelope(spans, points, DEPTH, 10.0, 1000)
    assert merged(plan.points) == plan.points
    for _ in range(5):
        plan = plan_envelope(spans, merged(plan.points), DEPTH, 10.0, 1000)
        assert (
            len(fades(plan.points))
            + sum(1 for p in plan.points if p.id.startswith(BASE_PREFIX) and "mix:fade:" in p.id)
            == 4
        )
    assert merged(plan.points) == plan.points


def test_ducking_over_a_fade_ramp_survives_a_merge_at_the_same_duration() -> None:
    plan = plan_envelope([(0.5, 1.5)], merged([]), DEPTH, 10.0, 1000)
    assert any(p.id.startswith(BASE_PREFIX) for p in plan.points)
    assert merged(plan.points) == plan.points
    base, _ = restore_base(plan.points)
    assert sorted(p.id for p in base if p.id.startswith(FADE_PREFIX)) == sorted(
        p.id for p in merged([])
    )


def test_restore_base_passes_fade_ids_through_untouched() -> None:
    points = merged([])
    restored, dropped = restore_base(points)
    assert restored == points and dropped == 0
    low = [lowered("in1", 2.0, 1.0, 0.2)]
    restored, _ = restore_base(low)
    assert restored == [EnvPoint(fade_point_id("in1", 2.0, 1.0), 2.0, 1.0)]


def _legacy_plus(extra, dur=500.0):
    return sorted([*_uuid_fade(dur, 2.0, 3.0), *extra], key=lambda p: p.time)


def test_a_legacy_fade_beside_dip_points_is_replaced_and_the_dip_kept() -> None:
    dip = [EnvPoint(generated_point_id(100.0, 0.12), 100.0, 0.12)]
    result = merge_fades(_legacy_plus(dip), 600.0, 2.0, 3.0)
    assert result.replaced_legacy == 4
    assert [p for p in result.points if not p.id.startswith(FADE_PREFIX)] == dip
    assert tv(fades(result.points)) == legacy(600.0, 2.0, 3.0)
    assert not any(p.time in (497.0, 500.0) for p in result.points)


@pytest.mark.parametrize(
    "extra",
    [
        [EnvPoint("mine", 50.0, 0.4)],
        [EnvPoint(str(uuid.uuid4()), 50.0, 0.4)],
        [EnvPoint(str(uuid.uuid4()), 30.0, 1.0), EnvPoint(str(uuid.uuid4()), 40.0, 0.0)],
        [EnvPoint(f"{BASE_PREFIX}mine:1.0:0.2", 120.0, 0.2)],
    ],
)
def test_a_legacy_fade_with_user_points_is_not_adopted_and_nothing_is_deleted(extra) -> None:
    old = _legacy_plus(extra)
    result = merge_fades(old, 500.0, 2.0, 3.0)
    assert result.replaced_legacy == 0
    assert all(p in result.points for p in old) and len(result.points) == len(old) + 4


def test_the_exact_four_legacy_case_reports_the_replacement() -> None:
    result = merge_fades(_uuid_fade(), 10.0, 2.0, 3.0)
    assert result.replaced_legacy == 4 and tv(result.points) == legacy(10.0, 2.0, 3.0)


@pytest.mark.parametrize("fade_in,fade_out", [(math.nan, 3.0), (2.0, math.inf)])
def test_a_non_finite_fade_length_leaves_the_envelope_alone(fade_in, fade_out) -> None:
    extras = EXTRAS["user"]
    assert merge_fades(extras, 10.0, fade_in, fade_out).points == extras


def _u(time: float, value: float) -> EnvPoint:
    return EnvPoint(str(uuid.uuid4()), time, value)


@pytest.mark.parametrize(
    "shape",
    [
        [(0.0, 0.0), (2.0, 1.0), (20.0, 1.0), (30.0, 0.0), (32.0, 1.0)],
        [(0.0, 0.0), (2.0, 1.0), (50.0, 0.2), (60.0, 1.0), (120.0, 0.0)],
    ],
)
def test_a_user_envelope_that_is_not_the_fade_geometry_is_untouched(shape) -> None:
    mine = [_u(t, v) for t, v in shape]
    result = merge_fades(mine, 130.0, 2.0, 3.0)
    assert result.replaced_legacy == 0
    assert all(p in result.points for p in mine)
    assert len(result.points) == len(mine) + 4


def test_a_legacy_fade_ducked_on_the_old_stem_is_replaced_and_the_rerun_is_asked_for() -> None:
    old = [_u(t, v) for t, v in legacy(500.0, 2.0, 3.0)]
    lowered_in = EnvPoint(f"{BASE_PREFIX}{old[1].id}:1.0:0.2", 2.0, 0.2)
    lowered_out = EnvPoint(f"{BASE_PREFIX}{old[2].id}:1.0:0.3", 497.0, 0.3)
    dip = EnvPoint(generated_point_id(100.0, 0.12), 100.0, 0.12)
    result = merge_fades([old[0], lowered_in, dip, lowered_out, old[3]], 600.0, 2.0, 3.0)
    assert result.replaced_legacy == 4 and result.replaced_under_duck == 2
    assert [p for p in result.points if not p.id.startswith(FADE_PREFIX)] == [dip]
    assert tv(fades(result.points)) == legacy(600.0, 2.0, 3.0)


@pytest.mark.parametrize("dur", [4.0, 30.0, 500.0])
@pytest.mark.parametrize("fade_in,fade_out", [(1.0, 1.0), (0.0, 3.0), (2.0, 0.0), (0.0, 0.0)])
def test_a_legacy_fade_built_with_the_current_settings_matches_at_any_stem_length(
    dur, fade_in, fade_out
) -> None:
    old = [_u(t, v) for t, v in legacy(dur, fade_in, fade_out)]
    result = merge_fades(old, 77.0, fade_in, fade_out)
    assert result.replaced_legacy == 4 and len(result.points) == 4
    assert merge_fades(result.points, 77.0, fade_in, fade_out).replaced_legacy == 0


def test_a_user_envelope_equal_to_the_old_shape_for_the_current_settings_is_replaced() -> None:
    mine = [_u(t, v) for t, v in legacy(10.0, 2.0, 3.0)]
    result = merge_fades(mine, 10.0, 2.0, 3.0)
    assert result.replaced_legacy == 4 and tv(result.points) == legacy(10.0, 2.0, 3.0)


def test_the_re_run_hint_counts_only_fade_points_near_a_dip() -> None:
    first = merged(_dip(50.0, 51.0, 100.0), dur=100.0)
    assert merge_fades(first, 100.0, 4.0, 3.0).replaced_under_duck == 0
    assert merge_fades(first, 100.0, 2.0, 6.0).replaced_under_duck == 0
    near = merged(_dip(97.5, 99.5, 100.0), dur=100.0)
    assert merge_fades(near, 100.0, 2.0, 6.0).replaced_under_duck >= 1
    assert merge_fades(near, 200.0, 2.0, 3.0).replaced_under_duck >= 1
    lowered_point = merged([lowered("out0", 97.0, 1.0, 0.2)], dur=100.0)
    assert merge_fades(lowered_point, 100.0, 2.0, 6.0).replaced_under_duck == 1


@pytest.mark.parametrize(
    "dur,fade_in,fade_out",
    [(0.5, 1.0, 0.0), (0.5, 2.0, 3.0), (1.0, 2.0, 3.0), (1.5, 1.0, 1.0), (0.5, 0.25, 5.0)],
)
def test_a_legacy_fade_for_a_stem_shorter_than_fade_in_is_adopted(dur, fade_in, fade_out) -> None:
    old = [_u(t, v) for t, v in legacy(dur, fade_in, fade_out)]
    result = merge_fades(old, dur, fade_in, fade_out)
    assert result.replaced_legacy == 4
    assert not any(p in result.points for p in old)
    assert len(result.points) == 4
    expected = [(t, v) for _, t, v in fade_targets(dur, fade_in, fade_out)]
    assert tv(result.points) == expected
    assert [p.time for p in result.points] == sorted(p.time for p in result.points)
    assert merge_fades(result.points, dur, fade_in, fade_out).points == result.points


def _legacy_shaped(points: list[EnvPoint], fade_in: float, fade_out: float) -> bool:
    """Independent check: exactly four uuid points forming the old shape for some stem end."""
    if len(points) != 4:
        return False
    ends = [p.time for p in points if p.value == 0.0 and p.time > 0]
    if len(ends) != 1:
        return False
    want = sorted(
        [(0.0, 0.0), (fade_in, 1.0), (max(fade_in, ends[0] - fade_out), 1.0), (ends[0], 0.0)]
    )
    return sorted((p.time, p.value) for p in points) == want


def test_user_uuid_envelopes_that_are_not_legacy_shaped_are_never_touched() -> None:
    import random

    rng = random.Random(4529)
    checked = 0
    for _ in range(400):
        fade_in = rng.choice([0.0, 0.5, 1.0, 2.0])
        fade_out = rng.choice([0.0, 1.0, 3.0])
        dur = rng.choice([0.5, 1.0, 4.0, 10.0])
        grid = [0.0, fade_in, max(fade_in, dur - fade_out), dur, dur + 1.0, dur / 2]
        mine = [
            EnvPoint(
                str(uuid.uuid4()),
                rng.choice(grid) if rng.random() < 0.6 else round(rng.uniform(0, 12), 3),
                rng.choice([0.0, 1.0]) if rng.random() < 0.6 else round(rng.uniform(0, 1.5), 3),
            )
            for _ in range(rng.randint(2, 8))
        ]
        if _legacy_shaped(mine, fade_in, fade_out):
            continue
        checked += 1
        result = merge_fades(mine, dur, fade_in, fade_out)
        assert result.replaced_legacy == 0
        assert all(p in result.points for p in mine)
        assert len(result.points) == len(mine) + 4
        assert merge_fades(result.points, dur, fade_in, fade_out).points == result.points
    assert checked > 150


def test_a_user_point_at_the_same_time_as_a_legacy_point_is_not_deleted() -> None:
    user = _u(2.0, 1.0)
    old = _uuid_fade(10.0, 2.0, 3.0)
    result = merge_fades([old[0], user, *old[1:]], 10.0, 2.0, 3.0)
    assert result.replaced_legacy == 0
    assert user in result.points and all(p in result.points for p in old)


def test_points_beyond_the_stem_do_not_pull_in_a_later_end() -> None:
    old = _uuid_fade(10.0, 2.0, 3.0)
    beyond = [_u(12.0, 1.0), _u(15.0, 0.0)]
    result = merge_fades([*old, *beyond], 10.0, 2.0, 3.0)
    assert result.replaced_legacy == 0
    assert all(p in result.points for p in [*old, *beyond])


def test_a_lowered_legacy_point_that_is_swapped_out_asks_for_a_ducking_rerun() -> None:
    old = _uuid_fade(10.0, 2.0, 3.0)
    lowered_b = EnvPoint(f"{BASE_PREFIX}{old[1].id}:1.0:0.2", 2.0, 0.2)
    dips = [EnvPoint(generated_point_id(1.5, 0.12), 1.5, 0.12)]
    result = merge_fades([old[0], *dips, lowered_b, old[2], old[3]], 10.0, 2.0, 3.0)
    assert result.replaced_legacy == 4 and result.replaced_under_duck == 1


def test_a_fade_point_nudged_by_less_than_a_microsecond_is_left_alone() -> None:
    first = merged([])
    nudged = [p._replace(time=p.time + 1e-7) if "in1" in p.id else p for p in first]
    result = merge_fades(nudged, 10.0, 2.0, 3.0)
    assert result.points == nudged and result.replaced_under_duck == 0


def test_a_lowered_managed_fade_point_blocks_adoption() -> None:
    old = _uuid_fade(10.0, 2.0, 3.0)
    managed = lowered("in1", 2.0, 1.0, 0.2)
    result = merge_fades([*old, managed], 10.0, 2.0, 3.0)
    assert result.replaced_legacy == 0 and all(p in result.points for p in old)


def test_only_canonical_uuid_ids_count_as_an_older_fade() -> None:
    odd = [
        EnvPoint(f"{{{uuid.uuid4()}}}" if i == 0 else str(uuid.uuid4()), t, v)
        for i, (t, v) in enumerate(legacy(10.0, 2.0, 3.0))
    ]
    assert merge_fades(odd, 10.0, 2.0, 3.0).replaced_legacy == 0
    nil = [EnvPoint("0" * 32, t, v) for t, v in legacy(10.0, 2.0, 3.0)]
    assert merge_fades(nil, 10.0, 2.0, 3.0).replaced_legacy == 0


def test_adopting_a_plain_legacy_fade_next_to_a_dip_asks_for_a_ducking_rerun() -> None:
    old = _uuid_fade(500.0, 2.0, 3.0)
    dip = EnvPoint(generated_point_id(498.0, 0.126), 498.0, 0.126)
    result = merge_fades([*old, dip], 600.0, 2.0, 3.0)
    assert result.replaced_legacy == 4 and result.replaced_under_duck >= 1
    assert dip in result.points


def test_adopting_a_plain_legacy_fade_with_a_dip_far_from_the_ramps_does_not() -> None:
    old = _uuid_fade(500.0, 2.0, 3.0)
    dip = _dip(100.0, 101.0, 600.0)
    result = merge_fades([*old, *dip], 600.0, 2.0, 3.0)
    assert result.replaced_legacy == 4 and result.replaced_under_duck == 0


def test_ducking_before_the_first_mix_asks_for_a_rerun_at_the_head_and_the_tail() -> None:
    head = plan_envelope([(0.5, 6.0)], [], DEPTH, 30.0, 1000).points
    assert merge_fades(head, 30.0, 2.0, 3.0).replaced_under_duck >= 1
    tail = plan_envelope([(25.0, 29.5)], [], DEPTH, 30.0, 1000).points
    assert merge_fades(tail, 30.0, 2.0, 3.0).replaced_under_duck >= 1
    middle = plan_envelope([(10.0, 12.0)], [], DEPTH, 30.0, 1000).points
    assert merge_fades(middle, 30.0, 2.0, 3.0).replaced_under_duck == 0
    first = merge_fades(head, 30.0, 2.0, 3.0).points
    assert merge_fades(first, 30.0, 2.0, 3.0).replaced_under_duck == 0


def test_a_retyped_lowered_fade_point_is_the_users_and_survives_a_new_length() -> None:
    first = merged([])
    in1 = next(p for p in first if "in1" in p.id)
    retyped = EnvPoint(f"{BASE_PREFIX}{in1.id}:1.0:0.125", in1.time, 0.4)
    points = [retyped if p is in1 else p for p in first]
    result = merge_fades(points, 10.0, 4.0, 3.0)
    assert retyped in result.points
    assert not any(p.id.startswith("mix:fade:in1:") for p in result.points)


def test_a_retyped_lowered_legacy_point_blocks_adoption() -> None:
    old = _uuid_fade(10.0, 2.0, 3.0)
    retyped = EnvPoint(f"{BASE_PREFIX}{old[1].id}:1.0:0.125", 2.0, 0.4)
    result = merge_fades([old[0], retyped, old[2], old[3]], 10.0, 2.0, 3.0)
    assert result.replaced_legacy == 0 and retyped in result.points


def test_two_points_in_one_slot_in_an_unsorted_envelope_never_collide() -> None:
    at3 = EnvPoint(fade_point_id("in1", 3.0, 1.0), 3.0, 1.0)
    at2 = EnvPoint(fade_point_id("in1", 2.0, 1.0), 2.0, 1.0)
    result = merge_fades([at3, at2], 10.0, 2.0, 3.0).points
    ids = [p.id for p in result]
    assert len(ids) == len(set(ids)) and at2 in result
    assert merge_fades(result, 10.0, 2.0, 3.0).points == result


def test_a_dip_check_does_not_count_fade_points() -> None:
    from podcast_mcp.engines.envelope_fades import _near_dip

    assert not _near_dip(merged([]), 0.0, 100.0)
    assert not _near_dip([lowered("in1", 2.0, 1.0, 0.2)], 0.0, 100.0)
    assert _near_dip([EnvPoint(generated_point_id(1.0, 0.1), 1.0, 0.1)], 0.0, 2.0)


def _without(points, slot):
    return [p for p in points if f"mix:fade:{slot}:" not in p.id]


def test_a_deleted_fade_end_next_to_a_dip_asks_for_a_rerun() -> None:
    dip = EnvPoint(generated_point_id(8.5, 0.126), 8.5, 0.126)
    base = merged([], dur=10.0)
    result = merge_fades([*_without(base, "out1"), dip], 10.0, 2.0, 3.0)
    assert result.replaced_under_duck >= 1
    dip_in = EnvPoint(generated_point_id(1.0, 0.126), 1.0, 0.126)
    result = merge_fades([*_without(base, "in0"), dip_in], 10.0, 2.0, 3.0)
    assert result.replaced_under_duck >= 1
    far = _dip(4.8, 5.0, 10.0)
    assert merge_fades([*_without(base, "out1"), *far], 10.0, 2.0, 3.0).replaced_under_duck == 0


def test_a_dip_entirely_past_the_stem_end_does_not_ask_for_a_rerun() -> None:
    points = plan_envelope([(10.0, 12.0)], [], DEPTH, 30.0, 1000).points
    assert merge_fades(points, 6.0, 2.0, 3.0).replaced_under_duck == 0


@pytest.mark.parametrize("order_swapped", [False, True])
def test_a_stale_managed_duplicate_in_a_slot_is_replaced(order_swapped) -> None:
    in0 = EnvPoint(fade_point_id("in0", 0.0, 0.0), 0.0, 0.0)
    in1 = EnvPoint(fade_point_id("in1", 2.0, 1.0), 2.0, 1.0)
    out0 = EnvPoint(fade_point_id("out0", 2.0, 1.0), 2.0, 1.0)
    stale = EnvPoint(fade_point_id("in1", 3.0, 1.0), 3.0, 1.0)
    out1 = EnvPoint(fade_point_id("out1", 4.0, 0.0), 4.0, 0.0)
    pair = [stale, in1] if order_swapped else [in1, stale]
    result = merge_fades([in0, *pair, out0, out1], 4.0, 1.0, 3.0).points
    assert stale not in result
    assert sum(1 for p in result if "mix:fade:in1:" in p.id) == 1
    assert tv(fades(result)) == legacy(4.0, 1.0, 3.0)
    assert merge_fades(result, 4.0, 1.0, 3.0).points == result


def test_a_user_moved_duplicate_in_a_slot_is_kept() -> None:
    first = merged([])
    mine = EnvPoint(fade_point_id("in1", 2.0, 1.0), 3.0, 1.0)
    result = merge_fades([*first, mine], 10.0, 2.0, 3.0).points
    assert mine in result


def test_a_nudged_fade_point_does_not_swallow_or_duplicate_a_slot() -> None:
    first = merged([])
    nudged = [p._replace(time=p.time + 1e-7) if "in1" in p.id else p for p in first]
    result = merge_fades(nudged, 10.0, 2.0, 3.0).points
    ids = [p.id for p in result]
    assert len(ids) == len(set(ids)) == 4


def test_a_span_enclosed_by_a_dip_asks_for_a_rerun() -> None:
    points = plan_envelope([(4.0, 19.0)], [], DEPTH, 20.0, 1000).points
    assert merge_fades(points, 8.0, 2.0, 3.0).replaced_under_duck >= 1
    after = plan_envelope([(4.0, 19.0)], [], DEPTH, 20.0, 1000).points
    assert merge_fades(after, 3.5, 2.0, 3.0).replaced_under_duck == 0


def test_a_held_duck_tail_encloses_the_fade_span() -> None:
    held = plan_envelope([(3.5, 10.0)], [], DuckingParams(depth_db=-18.0), 4.5, 1000).points
    assert held[-1].value < 1.0
    assert merge_fades(held, 8.0, 2.0, 3.0).replaced_under_duck >= 1
    lone = [EnvPoint(generated_point_id(3.0, 0.126), 3.0, 0.126)]
    assert merge_fades(lone, 8.0, 2.0, 3.0).replaced_under_duck >= 1
    assert merge_fades(lone, 2.0, 0.5, 0.5).replaced_under_duck == 0


def test_a_held_duck_head_asks_for_a_rerun_when_a_fade_moves_in_front() -> None:
    held_head = [
        EnvPoint(generated_point_id(5.0, 0.126), 5.0, 0.126),
        EnvPoint(generated_point_id(6.0, 1.0), 6.0, 1.0),
    ]
    old_fade = merged([], dur=10.0, fade_in=1.0, fade_out=3.0)
    assert merge_fades([*old_fade, *held_head], 10.0, 2.0, 3.0).replaced_under_duck >= 1


def test_a_user_boost_point_near_a_moved_fade_does_not_ask_for_a_rerun() -> None:
    boost = EnvPoint("duck:u:boost", 1.5, 1.2)
    old_fade = merged([], dur=10.0, fade_in=1.0, fade_out=3.0)
    result = merge_fades([*old_fade, boost], 10.0, 2.0, 3.0)
    assert result.replaced_under_duck == 0
    assert boost in result.points


def test_mix_duck_prefixes_are_recognized_in_legacy_adoption_and_lowered_fade_tracking() -> None:
    legacy_uuid_fade = _uuid_fade(100.0, 2.0, 3.0)
    mix_duck_g_point = EnvPoint(
        MIX_DUCK_GENERATED_PREFIX + generated_point_id(50.0, 0.316).removeprefix("duck:g:"),
        50.0,
        0.316,
    )
    adopted = merge_fades([*legacy_uuid_fade, mix_duck_g_point], 100.0, 2.0, 3.0)
    assert adopted.replaced_legacy == 4
    assert mix_duck_g_point in adopted.points
    assert len(fades(adopted.points)) == 4

    out0_id = fade_point_id("out0", 97.0, 1.0)
    mix_duck_b_fade_point = EnvPoint(
        f"{MIX_DUCK_BASE_PREFIX}{out0_id}:1.0:0.316",
        97.0,
        0.316,
    )
    replaced = merge_fades([mix_duck_b_fade_point], 100.0, 2.0, 6.0)
    assert replaced.replaced_under_duck == 1

    legacy_lowered_out = EnvPoint(
        f"{MIX_DUCK_BASE_PREFIX}{legacy_uuid_fade[2].id}:1.0:0.316",
        legacy_uuid_fade[2].time,
        0.316,
    )
    legacy_with_mix_b = merge_fades(
        [
            legacy_uuid_fade[0],
            legacy_uuid_fade[1],
            mix_duck_g_point,
            legacy_lowered_out,
            legacy_uuid_fade[3],
        ],
        120.0,
        2.0,
        3.0,
    )
    assert legacy_with_mix_b.replaced_legacy == 4
    assert legacy_with_mix_b.replaced_under_duck == 1
    assert mix_duck_g_point in legacy_with_mix_b.points


def test_a_track_that_starts_later_fades_in_from_its_first_clip() -> None:
    from_the_top = merge_fades([], 65.0, 2.0, 3.0).points
    later = merge_fades(from_the_top, 65.0, 2.0, 3.0, start=45.0)
    assert tv(later.points) == [(45.0, 0.0), (47.0, 1.0), (62.0, 1.0), (65.0, 0.0)]
    assert later == merge_fades([], 65.0, 2.0, 3.0, start=45.0)
    assert merge_fades(later.points, 65.0, 2.0, 3.0, start=45.0) == later


def test_a_short_clip_late_in_the_show_scales_its_fades_to_its_own_length() -> None:
    result = merge_fades([], 46.0, 2.0, 3.0, start=45.0).points
    assert tv(result) == [(45.0, 0.0), (45.4, 1.0), (45.4, 1.0), (46.0, 0.0)]


def test_music_still_starts_from_silence_where_a_point_marks_its_first_clip() -> None:
    mine = [EnvPoint("a", 0.0, 0.5), EnvPoint("b", 45.0, 0.5)]
    result = merge_fades(mine, 65.0, 2.0, 3.0, start=45.0).points
    assert tv(result)[:4] == [(0.0, 0.5), (45.0, 0.5), (45.0, 0.0), (47.0, 0.5)]
