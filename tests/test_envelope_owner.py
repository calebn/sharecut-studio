"""A cut after a mix or ducking leaves the points those made as theirs, not as the user's."""

from __future__ import annotations

import random

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.envelope_ripple import (
    cut_points,
    fill_points,
    level_after,
    level_before,
    move_levels,
    open_points,
    slice_points,
)
from podcast_mcp.edits.reinsert import apply_reinsert
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
from podcast_mcp.edits.timeline_ops import _write_ripple_delete
from podcast_mcp.engines.ducking import DuckingParams, EnvPoint, plan_envelope, restore_base
from podcast_mcp.engines.envelope_owner import base_points, is_fade, loosened, numbered, settled
from podcast_mcp.engines.music_mix import compose_music_envelope
from podcast_mcp.models import AutomationEnvelope, AutomationPoint, EpisodeProject
from podcast_mcp.models.editorial import ReinsertClips
from ripple_restore_helpers import build

LENGTH = 60.0
SPEECH = [(4.0, 11.0), (15.0, 26.0), (33.0, 41.0), (47.0, 58.0)]
MINE = [("a", 8.0, 1.0), ("b", 20.0, 0.25), ("c", 22.0, 0.25), ("d", 30.0, 0.8)]


def _mixed(points: list[EnvPoint], speech=SPEECH, length: float = LENGTH) -> list[EnvPoint]:
    return compose_music_envelope(
        points, length, 2.0, 3.0, speech_spans=speech, duck_db=-10.0, has_dialogue=True
    )[0]


def _ducked(points: list[EnvPoint], speech=SPEECH, length: float = LENGTH) -> list[EnvPoint]:
    return plan_envelope(
        speech, points, DuckingParams(depth_db=-10.0), length, max_points=9999
    ).points


def _cut(points: list[EnvPoint], start: float, end: float) -> list[EnvPoint]:
    return settled(cut_points(loosened(points), start, end))


def _open(points: list[EnvPoint], at: float, duration: float) -> list[EnvPoint]:
    return settled(open_points(loosened(points), at, duration))


def _user_points(points: list[EnvPoint]) -> list[EnvPoint]:
    return [p for p in base_points(loosened(points)) if not is_fade(p)]


def _after_cut(start: float, end: float) -> list[tuple[float, float]]:
    def moved(time: float) -> float:
        return time - max(min(time, end) - start, 0.0)

    spans = [(moved(a), moved(b)) for a, b in SPEECH]
    return [(a, b) for a, b in spans if b > a]


def _close(a: float, b: float) -> bool:
    return abs(a - b) <= 0.05 * max(abs(a), abs(b)) + 1e-6


def _same_curve(a: list[EnvPoint], b: list[EnvPoint], length: float = LENGTH) -> bool:
    times = [i * length / 997 for i in range(998)]
    return all(_close(level_before(a, t), level_before(b, t)) for t in times)


def _user_curve(rnd: random.Random) -> list[EnvPoint]:
    times = sorted(rnd.uniform(0, LENGTH) for _ in range(rnd.randint(0, 6)))
    return [EnvPoint(f"u{i}", t, rnd.choice([0.2, 0.5, 0.9, 1.0])) for i, t in enumerate(times)]


@pytest.mark.parametrize("placed", [_mixed, _ducked])
@pytest.mark.parametrize(("start", "end"), [(0.5, 1.5), (5.0, 9.0), (10.5, 16.0), (24.0, 35.0)])
def test_no_generated_point_becomes_the_users_after_a_cut(placed, start, end):
    cut = _cut(placed([]), start, end)

    assert _user_points(cut) == []
    kept, _dropped = restore_base(cut)
    assert [p for p in kept if not p.id.startswith(("mix:fade:", "seam:f:"))] == []


@pytest.mark.parametrize(("start", "end"), [(5.0, 9.0), (10.5, 16.0), (19.0, 21.0), (24.0, 35.0)])
def test_mix_then_cut_then_mix_equals_cut_then_mix(start, end):
    mine = [EnvPoint(*p) for p in MINE]
    length = LENGTH - (end - start)
    speech = _after_cut(start, end)

    twice = _mixed(_cut(_mixed(mine), start, end), speech, length)
    once = _mixed(_cut(mine, start, end), speech, length)

    assert _same_curve(twice, once, length)
    assert [(p.id, round(p.time, 6)) for p in _user_points(twice)] == [
        (p.id, round(p.time, 6)) for p in _user_points(once)
    ]


def test_a_cut_in_a_mixed_track_keeps_what_the_next_mix_plays():
    """The user's points shape the two fades and set the line between them."""
    mixed = _mixed([EnvPoint("a", 1.0, 0.7), EnvPoint("b", 58.5, 0.3)], [])

    cut = _cut(mixed, 12.0, 30.0)

    assert _same_curve(_mixed(cut, [], LENGTH - 18.0), cut, LENGTH - 18.0)
    assert _close(level_before(cut, 12.0), level_before(mixed, 12.0))
    assert _close(level_after(cut, 12.0), level_after(mixed, 30.0))


@pytest.mark.parametrize("placed", [_mixed, _ducked])
def test_random_cuts_and_openings_keep_the_curve_without_dips(placed):
    rnd = random.Random(1449)
    for _ in range(150):
        mine = _user_curve(rnd)
        with_dips = placed(mine)
        if placed is _mixed:
            mine = _mixed(mine, [])
        length = LENGTH
        for _ in range(rnd.randint(1, 4)):
            at = rnd.uniform(0, length - 8)
            span = rnd.uniform(0.2, 7)
            if rnd.random() < 0.7:
                level = (level_before(with_dips, at), level_after(with_dips, at + span))
                mine, with_dips = (
                    _cut(mine, at, at + span),
                    _cut(with_dips, at, at + span),
                )
                sounds = (level_before(with_dips, at), level_after(with_dips, at))
                length -= span
            else:
                level = (level_before(with_dips, at), level_after(with_dips, at))
                mine, with_dips = _open(mine, at, span), _open(with_dips, at, span)
                sounds = (level_before(with_dips, at), level_after(with_dips, at + span))
                length += span
            assert at <= 1e-6 or _close(level[0], sounds[0])
            assert _close(level[1], sounds[1])
            assert len({p.id for p in with_dips}) == len(with_dips)
            base = base_points(loosened(with_dips))
            assert _same_curve(base, mine, length) if mine else base == []


@pytest.mark.parametrize("placed", [_mixed, _ducked])
@pytest.mark.parametrize(("start", "end"), [(4.0, 15.0), (15.0, 33.0), (4.0, 11.35)])
def test_two_dip_points_that_meet_keep_different_ids(placed, start, end):
    """A cut from one phrase's first word to the next one's puts two dips on the same spot."""
    cut = _cut(placed([]), start, end)
    twice = _open(_cut(cut, 20.0, 21.0), 30.0, 1.0)

    for points in (cut, twice):
        assert len({p.id for p in points}) == len(points)
        assert _user_points(points) == []


def test_a_copy_of_a_lowered_point_keeps_the_users_level():
    point = EnvPoint("mix:duck:b:seam:1:0.8:0.3", 5.0, 0.3)

    copy = point._replace(id=numbered(point.id, 2))

    assert _user_points([copy]) == [EnvPoint("seam:1:2", 5.0, 0.8)]


STEP = [("a", 10.0, 1.0), ("b", 10.0, 0.3)]
RAMP = [("a", 6.0, 1.0), ("b", 30.0, 0.3)]


@pytest.mark.parametrize("placed", [_mixed, _ducked])
@pytest.mark.parametrize(
    ("mine", "before", "start", "end"),
    [(STEP, None, 10.0, 12.0), (STEP, None, 8.0, 10.0), (RAMP, (11.5, 14.5), 11.5, 13.0)],
    ids=["from a step", "up to a step", "from an earlier join"],
)
def test_restore_brings_back_the_users_own_line(placed, mine, before, start, end, tmp_path):
    points = placed([EnvPoint(*p) for p in mine])
    if before:
        points = _cut(points, *before)
    project = build(tmp_path)
    _save(project, points)
    own = _user_points(points)
    removal = RippleRemoval.of([TrackExtent("host", start, end)])

    _write_ripple_delete(project, removal, defaults=load_defaults())
    [record] = project.editorial.edit_log
    assert isinstance(record.inverse, ReinsertClips)
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())

    assert _same_curve(_user_points(_points(project)), own)
    assert _same_curve(_points(project), points)


def test_restore_knows_the_point_at_the_cuts_end_after_a_new_mix(tmp_path):
    """The mix put a dip over the point, so its id changed, and it still belongs after the seam."""
    mine = [EnvPoint("a", 2.0, 1.0), EnvPoint("b", 8.0, 0.6), EnvPoint("c", 10.0, 1.0)]
    project = build(tmp_path)
    length = project.timeline.duration_sec
    _save(project, _mixed(mine, [(3.0, 4.0)], length))
    removal = RippleRemoval.of([TrackExtent("host", 6.0, 8.0)])
    _write_ripple_delete(project, removal, defaults=load_defaults())
    _save(project, _mixed(_points(project), [(5.0, 7.0)], length - 2.0))
    [record] = project.editorial.edit_log
    assert isinstance(record.inverse, ReinsertClips)

    apply_reinsert(project, record, record.inverse, defaults=load_defaults())

    own = [(p.id, round(p.time, 6), p.value) for p in _user_points(_points(project))]
    assert own == [("a", 2.0, 1.0), ("b", 8.0, 0.6), ("c", 10.0, 1.0)]


def test_a_part_taken_out_and_put_back_is_still_generated():
    placed = loosened(_mixed([]))
    piece = slice_points(placed, 3.0, 13.0)

    opened = open_points(cut_points(placed, 3.0, 13.0), 30.0, 10.0)
    back = settled(fill_points(opened, 30.0, 10.0, piece))

    assert _user_points(back) == []


def test_a_point_the_user_changed_stays_theirs():
    dip = next(p for p in _mixed([]) if p.id.startswith("mix:duck:g:"))
    retyped = dip._replace(value=0.123)

    assert settled(loosened([dip])) == [dip]
    assert _user_points([dip]) == []
    assert _user_points([retyped]) == [retyped]


@pytest.mark.parametrize("placed", [_mixed, _ducked])
def test_restore_after_a_cut_of_the_start_puts_everything_back(placed, tmp_path):
    points = placed([EnvPoint("a", 1.5, 0.4), EnvPoint("b", 5.0, 1.0)])
    project = build(tmp_path)
    _save(project, points)
    removal = RippleRemoval.of([TrackExtent("host", 0.0, 3.0)])

    _write_ripple_delete(project, removal, defaults=load_defaults())
    [record] = project.editorial.edit_log
    assert isinstance(record.inverse, ReinsertClips)
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())

    assert _same_curve(_points(project), points)
    assert "a" in {p.id for p in _user_points(_points(project))}


def test_restore_after_a_new_mix_puts_the_users_points_back(tmp_path):
    """The mix has moved its dips since the cut, so only the user's own levels can match."""
    project = build(tmp_path)
    length = project.timeline.duration_sec
    mine = [EnvPoint("a", 3.0, 1.0), EnvPoint("b", 5.0, 0.3), EnvPoint("c", 5.2, 1.0)]
    speech = [(4.0, 7.0)]
    _save(project, _mixed(mine, speech, length))
    removal = RippleRemoval.of([TrackExtent("host", 4.5, 5.5)])

    _write_ripple_delete(project, removal, defaults=load_defaults())
    _save(project, _mixed(_points(project), [(6.0, 8.0)], length - 1.0))
    assert not {"b", "c"} & {p.id for p in _user_points(_points(project))}
    [record] = project.editorial.edit_log
    assert isinstance(record.inverse, ReinsertClips)
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())

    own = {p.id: (round(p.time, 6), p.value) for p in _user_points(_points(project))}
    assert (own["b"], own["c"]) == ((5.0, 0.3), (5.2, 1.0))


def test_restore_and_a_move_under_one_long_dip_add_no_points_of_the_users(tmp_path):
    """The dip lowers every point and has none of its own, so nothing but the ids shows it."""
    project = build(tmp_path)
    length = project.timeline.duration_sec
    mine = [EnvPoint("a", 0.0, 1.0), EnvPoint("b", length, 1.0)]
    points = _ducked(mine, [(0.0, length)], length)
    _save(project, points)
    removal = RippleRemoval.of([TrackExtent("host", 4.0, 6.0)])

    _write_ripple_delete(project, removal, defaults=load_defaults())
    [record] = project.editorial.edit_log
    assert isinstance(record.inverse, ReinsertClips)
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    assert _user_points(_points(project)) == mine

    move_levels(project, 2.0, 4.0, 5.0, ["guest"])
    assert _same_curve(_user_points(_points(project)), mine, length)


@pytest.mark.parametrize(
    ("at", "start", "end"), [(3.0, 0.74, 3.95), (8.0, 7.5, 11.0)], ids=["fade-in", "fade-out"]
)
def test_restore_from_inside_a_fade_after_a_new_mix_keeps_the_users_point(at, start, end, tmp_path):
    """The new mix drops the point that held the fade's level at the join."""
    project = build(tmp_path)
    length = project.timeline.duration_sec
    _save(project, _mixed([EnvPoint("a", at, 0.5)], [], length))
    removal = RippleRemoval.of([TrackExtent("host", start, end)])
    _write_ripple_delete(project, removal, defaults=load_defaults())
    _save(project, _mixed(_points(project), [], length - (end - start)))
    [record] = project.editorial.edit_log
    assert isinstance(record.inverse, ReinsertClips)

    apply_reinsert(project, record, record.inverse, defaults=load_defaults())

    own = {p.id: (round(p.time, 6), p.value) for p in _user_points(_points(project))}
    assert own["a"] == (at, 0.5)


@pytest.mark.parametrize(
    ("start", "end"), [(0.0, 4.0), (0.7, 4.0), (4.0, 8.0), (8.0, 11.5), (8.0, None)]
)
@pytest.mark.parametrize("mine", [[], [(0.0, 0.5), (12.0, 0.5)], [(0.0, 0.2), (6.0, 1.0)]])
def test_restore_after_a_new_mix_and_another_mix_give_the_first_curve(mine, start, end, tmp_path):
    """The mix between them put its fades where the shorter track started and ended."""
    project = build(tmp_path)
    length = project.timeline.duration_sec
    end = end or length
    first = _mixed([EnvPoint(f"u{i}", t, v) for i, (t, v) in enumerate(mine)], [], length)
    _save(project, first)
    removal = RippleRemoval.of([TrackExtent("host", start, end)])
    _write_ripple_delete(project, removal, defaults=load_defaults())
    _save(project, _mixed(_points(project), [], length - (end - start)))
    [record] = project.editorial.edit_log
    assert isinstance(record.inverse, ReinsertClips)

    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    again = _mixed(_points(project), [], length)

    assert [(p.id, round(p.time, 5), round(p.value, 5)) for p in again] == [
        (p.id, round(p.time, 5), round(p.value, 5)) for p in first
    ]


@pytest.mark.parametrize("mixed_again", [False, True])
@pytest.mark.parametrize(("start", "end"), [(0.0, 4.0), (4.0, 8.0), (8.0, 11.5)])
@pytest.mark.parametrize("level", [1.0, 0.8])
def test_restore_leaves_a_curve_the_user_lowered_after_the_cut(
    level, start, end, mixed_again, tmp_path
) -> None:
    project = build(tmp_path)
    length = project.timeline.duration_sec
    mine = [] if level == 1.0 else [EnvPoint("a", 0.0, level), EnvPoint("b", length, level)]
    _save(project, _mixed(mine, [], length))
    removal = RippleRemoval.of([TrackExtent("host", start, end)])
    _write_ripple_delete(project, removal, defaults=load_defaults())
    left = length - (end - start)
    lowered = [EnvPoint("x", 0.0, 0.3), EnvPoint("y", left, 0.3)]
    _save(project, _mixed(lowered, [], left) if mixed_again else lowered)
    [record] = project.editorial.edit_log
    assert isinstance(record.inverse, ReinsertClips)

    apply_reinsert(project, record, record.inverse, defaults=load_defaults())

    assert max(p.value for p in _points(project)) == pytest.approx(0.3)


@pytest.mark.parametrize("mixed_again", [False, True])
@pytest.mark.parametrize(
    ("mine", "start", "end"),
    [
        # Trimming the first second of a line that has a point at 0.
        ([(0.0, 0.5), (12.0, 0.5)], 0.0, 1.0),
        # The user's own fade to silence before the mix's fade, and one from silence after it.
        ([(7.0, 1.0), (8.0, 0.0)], 6.0, None),
        ([(7.0, 1.0), (8.0, 0.0)], 6.0, 11.5),
        ([(3.0, 0.0), (5.0, 1.0)], 0.7, 6.0),
    ],
)
def test_restore_brings_a_line_back_around_silence(mine, start, end, mixed_again, tmp_path):
    project = build(tmp_path)
    length = project.timeline.duration_sec
    end = end or length
    first = _mixed([EnvPoint(f"u{i}", t, v) for i, (t, v) in enumerate(mine)], [], length)
    _save(project, first)
    removal = RippleRemoval.of([TrackExtent("host", start, end)])
    _write_ripple_delete(project, removal, defaults=load_defaults())
    if mixed_again:
        _save(project, _mixed(_points(project), [], length - (end - start)))
    [record] = project.editorial.edit_log
    assert isinstance(record.inverse, ReinsertClips)

    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    again = _mixed(_points(project), [], length)

    assert [(p.id, round(p.time, 5), round(p.value, 5)) for p in again] == [
        (p.id, round(p.time, 5), round(p.value, 5)) for p in first
    ]


@pytest.mark.parametrize(
    ("mine", "start", "end"),
    [([(10.5, 1.0), (11.5, 0.1)], 8.0, 11.0), ([(0.0, 0.0), (1.9, 1.0)], 1.0, 4.0)],
)
def test_the_users_own_fade_cut_in_two_leaves_the_middle_as_loud(mine, start, end, tmp_path):
    project = build(tmp_path)
    length = project.timeline.duration_sec
    points = [EnvPoint(f"u{i}", t, v) for i, (t, v) in enumerate(mine)]
    _save(project, _mixed(points, [], length))
    removal = RippleRemoval.of([TrackExtent("host", start, end)])
    _write_ripple_delete(project, removal, defaults=load_defaults())

    again = _mixed(_points(project), [], length - (end - start))

    assert [level_after(again, t) for t in (3.0, 5.0)] == pytest.approx([1.0, 1.0])


@pytest.mark.parametrize(("start", "length"), [(20.0, 23.0), (13.1, 16.1)])
def test_a_cut_up_to_the_fade_out_keeps_the_level_before_it(start, length) -> None:
    """The fade's own point then lies at the join, with the level from after the cut."""
    mine = [EnvPoint(f"u{i}", t, v) for i, (t, v) in enumerate([(25.0, 0.2), (30.0, 0.9)])]
    cut = settled(cut_points(loosened(_mixed(mine, [], 40.0)), start, 37.0))

    again = _mixed(cut, [], length)

    assert [level_after(again, t) for t in (4.0, 12.0, start - 0.1)] == pytest.approx([0.2] * 3)
    assert _mixed(again, [], length) == again


def _points(project: EpisodeProject) -> list[EnvPoint]:
    env = project.volume_envelope_for("guest")
    assert env is not None
    return [EnvPoint(p.id, p.time, p.value) for p in env.points]


def _save(project: EpisodeProject, points: list[EnvPoint]) -> None:
    project.mix.automation_envelopes = [
        AutomationEnvelope(
            track_id="guest", points=[AutomationPoint(**p._asdict()) for p in points]
        )
    ]
