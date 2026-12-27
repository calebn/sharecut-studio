"""Volume points keep the audio they were drawn on through cuts, opened time, moves and Restore."""

from __future__ import annotations

import random

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.envelope_ripple import (
    CurveSlice,
    cut_points,
    fill_points,
    level_after,
    level_before,
    open_points,
    slice_points,
)
from podcast_mcp.edits.envelopes import apply_envelopes
from podcast_mcp.edits.pending_ops import propose_envelope
from podcast_mcp.edits.project_copy import cut_copy
from podcast_mcp.edits.reinsert import apply_reinsert
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent, apply_trim_geometry, plan_trim
from podcast_mcp.edits.timeline_ops import (
    _write_ripple_delete,
    insert_gap,
    move_segment,
    ripple_delete_range,
)
from podcast_mcp.engines.ducking import EnvPoint
from podcast_mcp.models import AutomationEnvelope, AutomationPoint, EditMode, EpisodeProject
from podcast_mcp.models.pending_ops import ENVELOPE_POINTS_MAX
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import EditService
from ripple_restore_helpers import build, cut, workspace

# A dip on the voice from 7 to 8 seconds.
DIP = [("a", 6.9, 1.0), ("b", 7.0, 0.2), ("c", 8.0, 0.2), ("d", 8.1, 1.0)]


@pytest.fixture
def dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _draw(project: EpisodeProject, points=DIP, track_id: str = "host") -> None:
    project.mix.automation_envelopes.append(
        AutomationEnvelope(
            track_id=track_id,
            points=[AutomationPoint(id=i, time=t, value=v) for i, t, v in points],
        )
    )


def _curve(project: EpisodeProject, track_id: str = "host") -> list[tuple[str, float, float]]:
    env = project.volume_envelope_for(track_id)
    assert env is not None
    return [(p.id, round(p.time, 6), round(p.value, 6)) for p in env.points]


def _cut(project: EpisodeProject, start: float, end: float) -> None:
    removal = RippleRemoval.of([TrackExtent("host", start, end)])
    ripple_delete_range(project, removal, record_log=True, defaults=load_defaults())


def _moved(delta: float) -> list[tuple[str, float, float]]:
    return [(i, round(t + delta, 6), v) for i, t, v in DIP]


def test_a_cut_moves_a_dip_with_the_words_it_was_drawn_on(tmp_path):
    project = build(tmp_path)
    _draw(project)
    _cut(project, 1.0, 3.0)
    assert _curve(project) == _moved(-2.0)


def test_a_cut_through_a_dip_keeps_the_level_on_both_sides(tmp_path):
    project = build(tmp_path)
    _draw(project)
    _cut(project, 6.0, 7.5)
    assert _curve(project) == [
        ("seam:0", 6.0, 1.0),
        ("seam:1", 6.0, 0.2),
        ("c", 6.5, 0.2),
        ("d", 6.6, 1.0),
    ]


def test_a_cut_around_a_dip_takes_it_and_leaves_one_flat_point(tmp_path):
    project = build(tmp_path)
    _draw(project)
    _cut(project, 6.5, 8.5)
    assert _curve(project) == [("seam:0", 6.5, 1.0)]


def test_a_cut_on_a_scratch_copy_leaves_the_real_curve_alone(tmp_path):
    project = build(tmp_path)
    _draw(project)
    _cut(cut_copy(project), 1.0, 3.0)
    assert _curve(project) == _moved(0.0)


def test_a_track_that_does_not_ripple_keeps_its_points(tmp_path):
    project = build(tmp_path)
    _draw(project, track_id="music")
    _cut(project, 1.0, 3.0)
    assert _curve(project, "music") == _moved(0.0)


def test_an_opened_gap_moves_later_points(tmp_path):
    project = build(tmp_path)
    _draw(project)
    insert_gap(project, 2.0, 1.5, defaults=load_defaults())
    assert _curve(project) == _moved(1.5)


def test_a_moved_part_takes_its_dip_along(tmp_path):
    project = build(tmp_path)
    _draw(project)
    move_segment(project, 6.5, 8.5, 2.0, defaults=load_defaults())
    assert _curve(project) == _moved(2.0 - 6.5)


def test_a_rippling_trim_moves_the_points_after_it_on_every_track(tmp_path):
    project = build(tmp_path)
    first = project.clips[0]
    project.clips = [
        *(c.model_copy(update={"source_end": 5.0, "timing": None}) for c in project.clips),
        *(
            c.model_copy(
                update={
                    "id": f"{c.id}-2",
                    "source_start": 5.0,
                    "timeline_start": 5.0,
                    "timing": None,
                }
            )
            for c in project.clips
        ),
    ]
    _draw(project)
    _draw(project, track_id="guest")
    plan = plan_trim(project, first.id, "out", 3.0, EditMode.RIPPLE)
    assert plan.delta == pytest.approx(-2.0)
    apply_trim_geometry(project, plan, defaults=load_defaults())
    assert _curve(project) == _curve(project, "guest") == _moved(-2.0)
    grown = plan_trim(project, first.id, "out", 5.0, EditMode.RIPPLE)
    apply_trim_geometry(project, grown, defaults=load_defaults())
    assert _curve(project) == _curve(project, "guest") == _moved(0.0)


def test_a_waiting_volume_change_moves_with_the_curve_it_replaces(tmp_path):
    project = build(tmp_path)
    _draw(project)
    env = project.volume_envelope_for("host")
    decision = propose_envelope(
        project,
        track_id="host",
        points=[{"id": "n", "time": 7.0, "value": 0.5}, {"id": "m", "time": 8.0, "value": 0.5}],
        expected_points=[p.model_dump() for p in env.points],
    )
    _cut(project, 6.5, 7.5)
    waiting = next(d for d in project.editorial.edit_decisions if d.id == decision.id)
    proposal = waiting.envelope_proposal
    # The point the cut took needs no stand-in: the level is 0.5 without it.
    assert [(p.id, p.time, p.value) for p in proposal.points] == [("m", 7.0, 0.5)]
    assert (waiting.start, waiting.end, proposal.point_count) == (7.0, 7.0, 1)
    live = project.volume_envelope_for("host").points
    assert [p.model_dump() for p in proposal.expected_points] == [p.model_dump() for p in live]


@pytest.mark.refine_gate
@pytest.mark.parametrize("gap", [None, 0.3])
@pytest.mark.parametrize(
    "points",
    [DIP, [("x", 0.5, 1.0), ("y", 1.4, 0.3), ("z", 5.0, 0.8)], [("one", 1.5, 0.5)]],
    ids=["after", "through", "single"],
)
def test_restore_puts_every_point_back(tmp_path, monkeypatch, dispatcher_grant, gap, points):
    project = build(tmp_path)
    _draw(project, points)
    before = _curve(project)
    project.edit_decisions = [cut("c1", 1.0, 1.9, gap=gap)]
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    assert EditService(ws).approve(["c1"]) == 1
    assert _curve(ws.project) != before
    [record] = ws.project.editorial.edit_log
    EditService(ws).revert_applied([record.id])
    assert _curve(ws.project) == before


@pytest.mark.refine_gate
@pytest.mark.parametrize("order", [("c1", "c2"), ("c2", "c1")])
def test_two_cuts_that_took_every_point_give_them_all_back(
    tmp_path, monkeypatch, dispatcher_grant, order
):
    project = build(tmp_path)
    _draw(project, [("p", 1.2, 0.2), ("q", 1.6, 1.0), ("r", 5.2, 0.4), ("s", 5.6, 0.9)])
    before = _curve(project)
    project.edit_decisions = [cut("c1", 1.0, 1.9), cut("c2", 5.0, 5.9)]
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    for decision_id in ("c1", "c2"):
        assert EditService(ws).approve([decision_id]) == 1
    records = dict(zip(("c1", "c2"), ws.project.editorial.edit_log, strict=True))
    for decision_id in order:
        EditService(ws).revert_applied([records[decision_id].id])
    assert _curve(ws.project) == before


@pytest.mark.refine_gate
def test_a_waiting_volume_change_still_matches_after_cut_and_restore(
    tmp_path, monkeypatch, dispatcher_grant
):
    project = build(tmp_path)
    _draw(project, [("x", 0.5, 1.0), ("y", 1.4, 0.3), ("z", 5.0, 0.8)])
    project.edit_decisions = [cut("c1", 1.0, 1.9, gap=0.3)]
    waiting = propose_envelope(
        project,
        track_id="host",
        points=[{"id": "n", "time": 5.0, "value": 0.5}],
        expected_points=[p.model_dump() for p in project.volume_envelope_for("host").points],
    )
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    assert EditService(ws).approve(["c1"]) == 1
    [record] = ws.project.editorial.edit_log
    EditService(ws).revert_applied([record.id])
    assert EditService(ws).approve([waiting.id]) == 1
    assert _curve(ws.project) == [("n", 5.0, 0.5)]


@pytest.mark.refine_gate
def test_restore_gives_a_waiting_volume_change_its_own_points_back(
    tmp_path, monkeypatch, dispatcher_grant
):
    project = build(tmp_path)
    _draw(project, [("x", 0.5, 1.0), ("z", 11.0, 1.0)])
    project.edit_decisions = [cut("c1", 1.0, 1.9)]
    dip = [("x", 0.5, 1.0), ("n", 1.2, 0.1), ("n2", 1.6, 0.1), ("n3", 1.7, 1.0)]
    waiting = propose_envelope(
        project,
        track_id="host",
        points=[{"id": i, "time": t, "value": v} for i, t, v in dip],
        expected_points=[p.model_dump() for p in project.volume_envelope_for("host").points],
    )
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    assert EditService(ws).approve(["c1"]) == 1
    [record] = ws.project.editorial.edit_log
    EditService(ws).revert_applied([record.id])
    assert EditService(ws).approve([waiting.id]) == 1
    assert _curve(ws.project) == dip


@pytest.mark.refine_gate
@pytest.mark.parametrize("matched", [True, False])
def test_a_cut_and_a_volume_change_approve_together(
    tmp_path, monkeypatch, dispatcher_grant, matched
):
    project = build(tmp_path)
    _draw(project)
    project.edit_decisions = [cut("c1", 1.0, 1.9)]
    saved = [p.model_dump() for p in project.volume_envelope_for("host").points]
    waiting = propose_envelope(
        project,
        track_id="host",
        points=[{"id": "n", "time": 7.0, "value": 0.5}, {"id": "m", "time": 8.0, "value": 0.6}],
        expected_points=saved if matched else None,
    )
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    assert EditService(ws).approve(["c1", waiting.id]) == 2
    assert _curve(ws.project) == [("n", 6.1, 0.5), ("m", 7.1, 0.6)]


@pytest.mark.refine_gate
@pytest.mark.parametrize("together", [True, False])
@pytest.mark.parametrize(
    "new",
    [[("n", 0.2, 0.3), ("m", 9.0, 0.3)], [("n", 1.2, 0.1), ("m", 1.6, 0.1), ("k", 1.7, 0.4)]],
    ids=["flat", "dip"],
)
def test_restore_after_an_approved_volume_change_gives_that_change_back(
    tmp_path, monkeypatch, dispatcher_grant, together, new
):
    project = build(tmp_path)
    _draw(project, [("x", 0.5, 1.0), ("z", 11.0, 1.0)])
    project.edit_decisions = [cut("c1", 1.0, 1.9)]
    waiting = propose_envelope(
        project, track_id="host", points=[{"id": i, "time": t, "value": v} for i, t, v in new]
    )
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    for ids in [["c1", waiting.id]] if together else [["c1"], [waiting.id]]:
        assert EditService(ws).approve(ids) == len(ids)
    record = next(r for r in ws.project.editorial.edit_log if r.inverse is not None)
    EditService(ws).revert_applied([record.id])
    assert _curve(ws.project) == new


@pytest.mark.refine_gate
def test_restore_keeps_a_voice_silent_that_was_silenced_after_the_cut(
    tmp_path, monkeypatch, dispatcher_grant
):
    project = build(tmp_path)
    _draw(project, [("x", 0.5, 1.0), ("y", 1.4, 0.8), ("z", 11.0, 1.0)])
    project.edit_decisions = [cut("c1", 1.0, 1.9)]
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    assert EditService(ws).approve(["c1"]) == 1
    project = ws.project
    [record] = project.editorial.edit_log
    apply_envelopes(project, {"host": [{"id": "s", "time": 0.0, "value": 0.0}]})
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    assert _curve(project) == [("s", 0.0, 0.0)]


def test_restore_gives_points_back_after_time_was_added_at_the_seam(tmp_path):
    project = build(tmp_path)
    project.clips = [
        piece
        for c in project.clips
        for piece in (
            c.model_copy(update={"source_end": 5.6, "timing": None}),
            c.model_copy(
                update={
                    "id": f"{c.id}-2",
                    "source_start": 7.1,
                    "timeline_start": 7.1,
                    "timing": None,
                }
            ),
        )
    ]
    _draw(project, [("a", 5.0, 1.0), ("b", 5.4, 0.4), ("z", 11.0, 0.4)])
    removal = RippleRemoval.of([TrackExtent("host", 4.8, 5.6)])
    _write_ripple_delete(project, removal, defaults=load_defaults())
    insert_gap(project, 4.8, 1.0, defaults=load_defaults())
    [record] = project.editorial.edit_log
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    assert [p for p in _curve(project) if not p[0].startswith("seam")] == [
        ("a", 5.0, 1.0),
        ("b", 5.4, 0.4),
        ("z", 12.0, 0.4),
    ]


def test_moving_another_part_does_not_empty_a_curve_a_cut_flattened(tmp_path):
    project = build(tmp_path)
    _draw(project)
    _cut(project, 6.5, 8.5)
    move_segment(project, 1.0, 2.0, 4.0, defaults=load_defaults())
    assert _curve(project) == [("seam:0", 6.5, 1.0)]


@pytest.mark.refine_gate
def test_restore_leaves_a_curve_somebody_cleared_alone(tmp_path, monkeypatch, dispatcher_grant):
    project = build(tmp_path)
    _draw(project)
    project.edit_decisions = [cut("c1", 6.5, 8.5)]
    ws = workspace(project, monkeypatch, tmp_path)
    assert EditService(ws).approve(["c1"]) == 1
    project = ws.project
    [record] = project.editorial.edit_log
    project.mix.automation_envelopes[0].points = []
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    assert _curve(project) == []


@pytest.mark.parametrize("matched", [True, False])
def test_a_waiting_change_at_the_point_limit_stays_within_it(tmp_path, matched):
    project = build(tmp_path)
    points = [
        {"id": f"n{i}", "time": i * 12.0 / ENVELOPE_POINTS_MAX, "value": float(i % 2)}
        for i in range(ENVELOPE_POINTS_MAX)
    ]
    if matched:
        _draw(project, [(p["id"], p["time"], p["value"]) for p in points])
    propose_envelope(
        project, track_id="host", points=points, expected_points=points if matched else None
    )
    insert_gap(project, 5.0001, 1.0, defaults=load_defaults())
    [decision] = project.editorial.edit_decisions
    proposal = decision.envelope_proposal
    assert len(proposal.points) == ENVELOPE_POINTS_MAX
    if matched:
        live = project.volume_envelope_for("host").points
        assert [p.model_dump() for p in proposal.expected_points] == [p.model_dump() for p in live]


@pytest.mark.refine_gate
def test_restoring_a_cut_from_before_points_moved_leaves_them_where_they_are(
    tmp_path, monkeypatch, dispatcher_grant
):
    project = build(tmp_path)
    project.edit_decisions = [cut("c1", 1.0, 1.9)]
    ws = workspace(project, monkeypatch, tmp_path)
    assert EditService(ws).approve(["c1"]) == 1
    project = ws.project
    [record] = project.editorial.edit_log
    _draw(project)
    old = record.inverse.model_copy(update={"levels": None})
    apply_reinsert(project, record, old, defaults=load_defaults())
    assert _curve(project) == _moved(0.0)


def _random_curve(rnd: random.Random) -> list[EnvPoint]:
    times = sorted(rnd.uniform(0, 60) for _ in range(rnd.choice([1, 2, 3, 5, 8])))
    if len(times) > 2 and rnd.random() < 0.3:
        times[1] = times[0]
    return [EnvPoint(f"p{i}", t, rnd.choice([0, 0.2, 0.5, 1, 1])) for i, t in enumerate(times)]


def test_random_curves_keep_their_level_at_every_join():
    rnd = random.Random(7)
    for _ in range(1500):
        points = _random_curve(rnd)
        start = rnd.uniform(0.1, 55)
        end = min(start + rnd.choice([0.1, 1, 5, 20]), 60.0)
        length = end - start
        closed = cut_points(points, start, end)
        assert len({p.id for p in closed}) == len(closed)
        assert level_before(closed, start) == pytest.approx(level_before(points, start), rel=0.021)
        assert level_after(closed, start) == pytest.approx(level_after(points, end), rel=0.021)

        to = rnd.uniform(0, 60 - length)
        piece = slice_points(points, start, end)
        moved = fill_points(open_points(closed, to, length), to, length, piece)
        for share in (0, 0.3, 0.7, 0.999):
            assert level_after(moved, to + share * length) == pytest.approx(
                level_after(points, start + share * length), rel=0.021, abs=1e-6
            )


def test_a_second_cut_up_to_a_point_keeps_the_level_the_first_one_left():
    points = [EnvPoint("a", 5.0, 1.0), EnvPoint("b", 9.0, 0.2)]
    once = cut_points(points, 5.0, 6.0)
    assert level_after(once, 5.0) == pytest.approx(0.8)
    twice = cut_points(once, 4.5, 5.0)
    assert level_after(twice, 4.5) == pytest.approx(0.8)


def test_a_point_just_past_the_join_is_not_saved_out_of_order():
    points = [EnvPoint("a", 5.390000000000001, 1.0), EnvPoint("b", 8.0, 0.2)]
    times = [p.time for p in cut_points(points, 5.39, 8.0)]
    assert times == sorted(times) == [5.39, 5.39]


def test_a_seam_point_goes_away_when_nothing_needs_it():
    points = [EnvPoint("a", 1.0, 1.0), EnvPoint("b", 5.0, 0.0)]
    piece = slice_points(points, 2.0, 3.0)
    closed = cut_points(points, 2.0, 3.0)
    assert [p.id for p in closed] == ["a", "seam:0", "seam:1", "b"]
    assert fill_points(open_points(closed, 2.0, 1.0), 2.0, 1.0, piece) == points


def test_an_empty_curve_stays_empty():
    assert cut_points([], 1.0, 2.0) == open_points([], 1.0, 2.0) == []
    assert fill_points([], 1.0, 2.0, CurveSlice((), 1.0, 1.0)) == []


def test_three_cuts_over_one_point_restore_to_the_same_levels(tmp_path):
    points = [("a", 1.0, 1.0), ("h", 8.0, 0.5), ("i", 11.0, 1.0)]
    project = build(tmp_path)
    _draw(project, points)
    for start, end in [(8.0, 9.0), (6.0, 8.0), (5.0, 7.0)]:
        removal = RippleRemoval.of([TrackExtent("host", start, end)])
        _write_ripple_delete(project, removal, defaults=load_defaults())
    while project.editorial.edit_log:
        record = project.editorial.edit_log.pop()
        apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    whole = [EnvPoint(*p) for p in points]
    now = [EnvPoint(*p) for p in _curve(project)]
    for time in range(1, 12):
        assert level_after(now, time) == pytest.approx(level_after(whole, time), rel=0.021)
    assert {p[0] for p in points} <= {p.id for p in now}
