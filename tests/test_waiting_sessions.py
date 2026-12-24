"""A recorded session that waits for Accept keeps its place in the audio (#1449)."""

from __future__ import annotations

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.insert_anchor import (
    capture_insert_anchor,
    capture_range_anchors,
    resolve_insert_anchor,
    resolve_range,
)
from podcast_mcp.edits.reinsert import apply_reinsert
from podcast_mcp.edits.timeline_ops import duplicate_segment, insert_gap, move_segment
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.session_records import SessionSuggestion
from podcast_mcp.services.document import EditService
from podcast_mcp.util.coded_error import CodedValueError
from ripple_restore_helpers import build, cut, workspace
from test_timeline_follow import EDITS
from test_timeline_follow import _ripple_cut as ripple_cut
from test_timeline_follow import dispatcher_grant as dispatcher_grant


def _add_pickups(project: EpisodeProject, at: float, start: float, end: float) -> None:
    """A recorded session waiting at ``at``, and one waiting to replace ``[start, end)``."""
    first, last = capture_range_anchors(project, start, end, ["host"])
    project.editorial.session_suggestions = [
        SessionSuggestion(
            id="ss-insert",
            kind="insert",
            session_id="insert",
            session_number=1,
            at_sec=at,
            anchor=capture_insert_anchor(project, at),
        ),
        SessionSuggestion(
            id="ss-replace",
            kind="replace",
            session_id="replace",
            session_number=2,
            from_sec=start,
            to_sec=end,
            track_ids=["host"],
            anchor=first,
            end_anchor=last,
        ),
    ]


def _pickups(project: EpisodeProject) -> tuple[float, float, float]:
    insert, swap = project.editorial.session_suggestions
    assert insert.anchor.at_sec == insert.at_sec
    assert (swap.anchor.at_sec, swap.end_anchor.at_sec) == (swap.from_sec, swap.to_sec)
    return insert.at_sec, swap.from_sec, swap.to_sec


@pytest.mark.parametrize("copied", [False, True], ids=["once", "copied"])
@pytest.mark.parametrize("name", EDITS)
def test_a_waiting_pickup_follows_its_audio(tmp_path, name, copied):
    project = build(tmp_path)
    if copied:
        duplicate_segment(project, 5.9, 7.6, 10.0, defaults=load_defaults())
    _add_pickups(project, 6.0, 6.5, 7.5)
    edit, by = EDITS[name]
    edit(project)
    moved = pytest.approx((6.0 + by, 6.5 + by, 7.5 + by))
    assert _pickups(project) == moved
    insert, swap = project.editorial.session_suggestions
    assert (resolve_insert_anchor(project, insert.anchor), *resolve_range(project, swap)) == moved


def test_a_pickup_over_a_range_that_was_cut_into_is_refused_until_restore(tmp_path):
    project = build(tmp_path)
    _add_pickups(project, 6.0, 6.5, 7.5)
    ripple_cut(project, 6.8, 7.0)
    [_insert, swap] = project.editorial.session_suggestions
    with pytest.raises(CodedValueError, match="has changed since"):
        resolve_range(project, swap)
    ripple_cut(project, 2.0, 2.5)
    record = project.editorial.edit_log[0]
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    assert _pickups(project) == pytest.approx((5.5, 6.0, 7.0))


@pytest.mark.parametrize("copied_to", [None, 1.0, 10.0], ids=["once", "copied before", "after"])
@pytest.mark.parametrize("cut_span", [(5.0, 8.0), (5.5, 6.7), (7.0, 9.0)])
def test_restore_puts_a_pickup_back_at_its_place(tmp_path, cut_span, copied_to):
    project = build(tmp_path)
    if copied_to is not None:
        duplicate_segment(project, 5.9, 7.6, copied_to, defaults=load_defaults())
    by = 1.7 if copied_to == 1.0 else 0.0
    cut_span = (cut_span[0] + by, cut_span[1] + by)
    _add_pickups(project, 6.0 + by, 6.5 + by, 7.5 + by)
    ripple_cut(project, *cut_span)
    [record] = project.editorial.edit_log
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    assert _pickups(project) == pytest.approx((6.0 + by, 6.5 + by, 7.5 + by))


@pytest.mark.parametrize("copy_cut", [(4.0, 4.5), (0.9, 2.9)], ids=["elsewhere", "of the copy"])
def test_restore_elsewhere_does_not_move_a_pickup_to_a_copy(tmp_path, copy_cut):
    project = build(tmp_path)
    duplicate_segment(project, 5.9, 7.6, 1.0, defaults=load_defaults())
    _add_pickups(project, 7.7, 8.2, 9.2)
    ripple_cut(project, *copy_cut)
    gone = copy_cut[1] - copy_cut[0]
    ripple_cut(project, 7.0 - gone, 9.5 - gone)
    for record in list(project.editorial.edit_log):
        apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    assert _pickups(project) == pytest.approx((7.7, 8.2, 9.2))


def test_restore_of_one_cut_over_a_line_and_its_copy_tells_them_apart(tmp_path):
    project = build(tmp_path)
    duplicate_segment(project, 5.0, 6.0, 6.0, defaults=load_defaults())
    _add_pickups(project, 5.0, 5.2, 5.8)
    ripple_cut(project, 4.5, 7.5)
    [record] = project.editorial.edit_log
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    assert _pickups(project) == pytest.approx((5.0, 5.2, 5.8))


@pytest.mark.refine_gate
@pytest.mark.parametrize("pad_mode", ["silence", "room_tone"])
def test_restore_of_a_padded_cut_puts_a_pickup_back(
    tmp_path, monkeypatch, dispatcher_grant, pad_mode
):
    project = build(tmp_path)
    _add_pickups(project, 6.3, 6.1, 6.5)
    project.edit_decisions.append(cut("first", 6.0, 6.8, gap=0.2))
    ws = workspace(project, monkeypatch, tmp_path, pad_mode=pad_mode)
    assert EditService(ws).approve(["first"]) == 1
    assert ws.project.editorial.session_suggestions[0].at_sec < 6.3
    [record] = ws.project.editorial.edit_log
    EditService(ws).revert_applied([record.id])
    assert _pickups(ws.project) == pytest.approx((6.3, 6.1, 6.5))


@pytest.mark.parametrize("before", [(1.0, 1.7), (3.1, 3.7)])
def test_a_pickup_range_carried_to_the_start_never_goes_below_it(tmp_path, before):
    project = build(tmp_path)
    _add_pickups(project, 6.0, 6.5, 7.5)
    ripple_cut(project, *before)
    ripple_cut(project, 0.1, 0.3)
    row = project.editorial.session_suggestions[1]
    move_segment(project, row.from_sec, row.to_sec, 0.0, defaults=load_defaults())
    assert project.editorial.session_suggestions[1].from_sec >= 0.0
    EpisodeProject.model_validate(project.model_dump())


def test_restore_does_not_place_a_pickup_before_the_start(tmp_path):
    project = build(tmp_path)
    project.clips = [c for c in project.clips if c.track_id == "host"]
    project.clips[0].timeline_start = 5.0
    _add_pickups(project, 3.0, 6.0, 7.0)  # the first one waits in the silence
    ripple_cut(project, 9.0, 9.5)
    ripple_cut(project, 0.0, 4.0)
    record = project.editorial.edit_log[0]
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    EpisodeProject.model_validate(project.model_dump())


@pytest.mark.parametrize("copied", [False, True], ids=["once", "copied"])
@pytest.mark.parametrize("between", ["gap", "cut"])
def test_an_edit_between_a_cut_and_its_restore_keeps_a_range_in_place(tmp_path, between, copied):
    project = build(tmp_path)
    by = 0.0
    if copied:
        duplicate_segment(project, 5.9, 7.6, 1.0, defaults=load_defaults())
        by = 1.7
    _add_pickups(project, 6.0 + by, 6.5 + by, 7.5 + by)
    ripple_cut(project, 5.5 + by, 8.0 + by)
    # Just after the seam, but before the time the range had.
    if between == "gap":
        insert_gap(project, 5.8 + by, 0.5, defaults=load_defaults(), shift_anchors=True)
    else:
        ripple_cut(project, 5.8 + by, 6.2 + by)
    record = project.editorial.edit_log[0]
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    assert _pickups(project) == pytest.approx((6.0 + by, 6.5 + by, 7.5 + by))
