from __future__ import annotations

import json
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import cut_application
from podcast_mcp.edits.chapters import add_chapter
from podcast_mcp.edits.comment_remap import remap_review_anchors_for_replace
from podcast_mcp.edits.reinsert import capture_anchors
from podcast_mcp.edits.segment_insert import SegmentAudio, insert_segment
from podcast_mcp.edits.session_gap import open_session_gap
from podcast_mcp.edits.timeline_ops import insert_gap, move_segment
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    ChapterMarker,
    EpisodeProject,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.segments.model import MediaEntry, SegmentClip, SegmentFile
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document_sync import (
    submit_host_command_result,
    submit_host_history_command,
)
from ripple_helpers import ripple_cut, ripple_cut_spans, trim
from ripple_restore_helpers import build, cut, workspace

pytestmark = pytest.mark.refine_gate

LONG = 40.0


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _marks(*rows: tuple[float, str] | tuple[float, str, str]) -> list[ChapterMarker]:
    return [
        ChapterMarker(time=row[0], title=row[1], image_url=row[2] if len(row) == 3 else None)
        for row in rows
    ]


def _ws(tmp_path, monkeypatch, chapters, *, length=LONG, pad_mode="silence", decisions=()):
    project = build(tmp_path, length=length)
    project.editorial.chapters = chapters
    project.edit_decisions = list(decisions)
    return workspace(project, monkeypatch, tmp_path, pad_mode=pad_mode)


def _rows(project: EpisodeProject) -> list[tuple[float, str]]:
    return [(c.time, c.title) for c in project.editorial.chapters]


def _approx(rows: list[tuple[float, str]]) -> list[tuple[object, str]]:
    return [(pytest.approx(t, abs=1e-9), title) for t, title in rows]


def _cut(ws, start: float, end: float) -> None:
    ws.mutate(
        "before cut", "after cut", lambda p: ripple_cut(p, start, end, use_inaudible_opt=False)
    )


def _revert(ws, ids: list[str]) -> None:
    assert EditService(ws).revert_applied(ids)["status"] == "restored"


def test_a_cut_that_squeezes_two_chapters_into_one_second_keeps_the_later(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch, _marks((10.0, "A"), (30.1, "B")))
    _cut(ws, 10.6, 30.0)
    assert _rows(ws.project) == _approx([(10.7, "B")])


def test_a_far_cut_that_only_shifts_a_sub_second_pair_keeps_both(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch, _marks((10.9, "A"), (11.4, "B")))
    _cut(ws, 5.0, 5.5)
    assert _rows(ws.project) == _approx([(10.4, "A"), (10.9, "B")])


@pytest.mark.parametrize(("start", "end"), [(5.0, 10.0), (20.4, 20.6)])
def test_a_legacy_pair_shifted_or_squeezed_stays(tmp_path, monkeypatch, start, end):
    ws = _ws(tmp_path, monkeypatch, _marks((20.2, "A"), (20.7, "B")))
    _cut(ws, start, end)
    assert [title for _, title in _rows(ws.project)] == ["A", "B"]


def test_a_group_of_three_keeps_only_the_latest(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch, _marks((10.0, "A"), (30.1, "B"), (30.5, "C")))
    _cut(ws, 10.3, 30.0)
    assert _rows(ws.project) == _approx([(10.8, "C")])


def test_a_newcomer_squeezed_into_a_legacy_second_keeps_only_the_newcomer(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch, _marks((5.1, "P"), (5.6, "Q"), (30.2, "R")))
    _cut(ws, 5.8, 30.1)
    assert _rows(ws.project) == _approx([(5.9, "R")])


def test_chapters_meeting_at_the_seam_keep_the_one_from_the_cut_end(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch, _marks((10.6, "Start"), (29.9, "Inside"), (30.0, "End")))
    _cut(ws, 10.6, 30.0)
    assert _rows(ws.project) == _approx([(10.6, "End")])


def test_multi_span_removal_collapses_per_span(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch, _marks((10.0, "A"), (20.2, "B"), (30.1, "C")))
    ws.mutate(
        "before cuts",
        "after cuts",
        lambda p: ripple_cut_spans(p, [(10.6, 20.0), (20.5, 30.0)], use_inaudible_opt=False),
    )
    assert _rows(ws.project) == _approx([(10.0, "A"), (11.2, "C")])
    assert len(ws.project.editorial.edit_log) == 2


def _replace_project(times: list[float]) -> EpisodeProject:
    project = EpisodeProject.create("replace", "/tmp/replace")
    project.editorial.chapters = [ChapterMarker(time=t, title=f"c{t:g}") for t in times]
    return project


def test_replace_collapses_a_squeezed_group_to_the_latest():
    project = _replace_project([1.0, 2.0, 3.0, 4.0, 6.0])
    remap_review_anchors_for_replace(project, 2.0, 4.0, 3.0)
    assert _rows(project) == [(1.0, "c1"), (2.0, "c3"), (5.0, "c4"), (7.0, "c6")]


def test_replace_length_change_only_shifts_and_keeps_pairs():
    project = _replace_project([1.0, 10.9, 11.4])
    remap_review_anchors_for_replace(project, 2.0, 4.0, 2.5)
    assert _rows(project) == _approx([(1.0, "c1"), (11.4, "c10.9"), (11.9, "c11.4")])


def test_move_segment_and_trim_with_removal_collapse(tmp_path):
    project = build(tmp_path / "move", length=LONG)
    project.editorial.chapters = _marks((10.0, "A"), (30.1, "B"))
    move_segment(project, 10.6, 30.0, LONG, defaults=load_defaults())
    assert _rows(project) == _approx([(10.7, "B")])

    trimmed = build(tmp_path / "trim", layout="edges")
    trimmed.editorial.chapters = _marks((1.1, "A"), (1.95, "B"))
    trim(trimmed, "host-m", "out", 1.2)
    assert _rows(trimmed) == _approx([(1.25, "B")])


def _short_segment(seconds: float) -> tuple[SegmentFile, dict[str, SegmentAudio]]:
    segment = SegmentFile(
        id="sting",
        name="Sting",
        kind="intro",
        role=TrackRole.INTRO,
        clips=[SegmentClip(audio="a.flac", offset_sec=0.0, duration_sec=seconds, lane=0)],
        media={"a.flac": MediaEntry(sha256="0" * 64, bytes=1)},
    )
    audio = {
        "a.flac": SegmentAudio(
            source_id="seg_sting",
            path="raw/segment-sting.flac",
            duration_sec=seconds,
            sample_rate=48000,
            channels=1,
        )
    }
    return segment, audio


def test_inserts_never_drop_chapters(tmp_path):
    pair = _marks((10.9, "A"), (11.4, "B"))
    expected = _approx([(11.1, "A"), (11.6, "B")])
    defaults = load_defaults()

    segment_project = build(tmp_path / "segment", length=LONG)
    segment_project.editorial.chapters = list(pair)
    segment, audio = _short_segment(0.2)
    insert_segment(segment_project, segment, audio, 5.0, defaults=defaults)
    assert _rows(segment_project) == expected

    gap_project = build(tmp_path / "gap", length=LONG)
    gap_project.editorial.chapters = list(pair)
    insert_gap(gap_project, 5.0, 0.2, defaults=defaults, shift_anchors=True)
    assert _rows(gap_project) == expected

    session_project = build(tmp_path / "session", length=LONG)
    session_project.editorial.chapters = list(pair)
    open_session_gap(session_project, 5.0, 0.2, ["host", "guest"], defaults=defaults)
    assert _rows(session_project) == expected


def test_history_undo_restores_both_and_redo_restores_the_post_cut_snapshot(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch, _marks((10.0, "A"), (30.1, "B")))
    path = str(ws.path)
    submit_host_command_result(
        path,
        "CutRange",
        {"start": 10.6, "end": 30.0, "mode": "ripple", "use_inaudible_opt": False},
    )
    after = load_project(Path(path)).editorial.chapters
    assert _rows(load_project(Path(path))) == _approx([(10.7, "B")])
    submit_host_history_command(path, "UndoHistory", {}, unguarded=True)
    assert _rows(load_project(Path(path))) == [(10.0, "A"), (30.1, "B")]
    submit_host_history_command(path, "RedoHistory", {}, unguarded=True)
    assert load_project(Path(path)).editorial.chapters == after


def test_revert_restores_the_dropped_chapter_time_index_and_image_url(tmp_path, monkeypatch):
    image = "https://example.com/a.png"
    ws = _ws(tmp_path, monkeypatch, _marks((10.0, "A", image), (30.1, "B")))
    _cut(ws, 10.6, 30.0)
    [record] = ws.project.editorial.edit_log
    result = json.loads(mcp_server.revert_applied_edit_tool(str(ws.path), [record.id]))
    assert result["status"] == "restored"
    restored = load_project(ws.path).editorial.chapters
    assert [(c.time, c.title, c.image_url) for c in restored] == [
        (pytest.approx(10.0, abs=1e-9), "A", image),
        (pytest.approx(30.1, abs=1e-9), "B", None),
    ]


def test_revert_restores_a_dropped_chapter_after_the_window(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch, _marks((10.0, "A"), (30.1, "B"), (30.5, "C")))
    _cut(ws, 10.3, 30.0)
    assert [title for _, title in _rows(ws.project)] == ["C"]
    [record] = ws.project.editorial.edit_log
    _revert(ws, [record.id])
    assert _rows(load_project(ws.path)) == _approx([(10.0, "A"), (30.1, "B"), (30.5, "C")])


SIX = [(0.3, "A"), (1.5, "X"), (1.95, "B"), (2.95, "C"), (3.4, "D"), (5.0, "E")]


@pytest.mark.parametrize("gap", [None, 0.25])
@pytest.mark.parametrize("order", ["a-then-b", "b-then-a", "together"])
def test_revert_of_two_cuts_in_any_order_keeps_chapters_sorted_and_exact(
    tmp_path, monkeypatch, gap, order
):
    ws = _ws(
        tmp_path,
        monkeypatch,
        _marks(*SIX),
        length=12.0,
        decisions=[cut("a", 0.6, 1.9, gap=gap), cut("b", 3.0, 3.3, gap=gap)],
    )
    assert EditService(ws).approve(["a"]) == 1
    assert EditService(ws).approve(["b"]) == 1
    kept = ["B", "D", "E"] if gap is None else ["B", "C", "D", "E"]
    assert [title for _, title in _rows(ws.project)] == kept
    ids = [record.id for record in ws.project.editorial.edit_log]
    assert len(ids) == 2
    first, second = ids
    if order == "a-then-b":
        _revert(ws, [first])
        _revert(ws, [second])
    elif order == "b-then-a":
        _revert(ws, [second])
        _revert(ws, [first])
    else:
        _revert(ws, ids)
    restored = load_project(ws.path)
    assert _rows(restored) == _approx(SIX)


def test_capture_anchors_includes_a_collapse_dropped_chapter_outside_the_window(
    tmp_path, monkeypatch
):
    chapters = _marks((10.0, "A"), (30.1, "B"))
    [anchor] = capture_anchors([], chapters, 10.6, 30.0)
    assert (anchor.kind, anchor.index, anchor.post_start) == ("chapter", 0, None)
    assert anchor.start == pytest.approx(-0.6)
    assert anchor.chapter is not None
    assert anchor.chapter.time == pytest.approx(-0.6)
    assert capture_anchors([], chapters, 10.6, 30.0, collapse=False) == []

    ws = _ws(tmp_path, monkeypatch, chapters)
    _cut(ws, 10.6, 30.0)
    [record] = load_project(ws.path).editorial.edit_log
    assert record.inverse is not None
    dropped = [a for a in record.inverse.anchors if a.kind == "chapter"]
    assert [(a.index, a.post_start) for a in dropped] == [(0, None)]
    assert dropped[0].start == pytest.approx(-0.6)
    save_project(load_project(ws.path))
    assert load_project(ws.path).editorial.edit_log[0].inverse == record.inverse


def test_a_chapter_inside_the_cut_is_still_dropped_and_restored(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch, _marks((5.0, "A"), (20.0, "X"), (35.0, "B")))
    _cut(ws, 10.0, 30.0)
    assert _rows(ws.project) == _approx([(5.0, "A"), (15.0, "B")])
    [record] = ws.project.editorial.edit_log
    _revert(ws, [record.id])
    assert _rows(load_project(ws.path)) == _approx([(5.0, "A"), (20.0, "X"), (35.0, "B")])


def test_revert_after_a_later_cut_moved_the_seam_near_zero_clamps_to_zero(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch, _marks((0.0, "A"), (30.1, "B")))
    _cut(ws, 0.5, 30.0)
    assert _rows(ws.project) == _approx([(0.6, "B")])
    [first] = [record.id for record in ws.project.editorial.edit_log]
    _cut(ws, 0.0, 0.2)
    _revert(ws, [first])
    restored = load_project(ws.path)
    assert restored.editorial.chapters[0].title == "A"
    assert restored.editorial.chapters[0].time == 0.0
    assert project_invariant_violations(restored) == []


def test_revert_after_a_later_add_keeps_chapters_sorted(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch, _marks((10.0, "A"), (30.1, "B")))
    _cut(ws, 10.6, 30.0)
    [record] = ws.project.editorial.edit_log
    ws.mutate("before add", "after add", lambda p: add_chapter(p, 5.0, "Z"))
    _revert(ws, [record.id])
    assert _rows(load_project(ws.path)) == _approx([(5.0, "Z"), (10.0, "A"), (30.1, "B")])


@pytest.mark.parametrize("pad_mode", ["silence", "room_tone"])
def test_a_padded_cut_decides_the_collapse_after_the_pad(tmp_path, monkeypatch, pad_mode):
    ws = _ws(
        tmp_path,
        monkeypatch,
        _marks((10.0, "A"), (30.1, "B")),
        pad_mode=pad_mode,
        decisions=[cut("c", 10.4, 30.0, gap=0.8)],
    )
    assert EditService(ws).approve(["c"]) == 1
    assert _rows(ws.project) == _approx([(10.0, "A"), (11.3, "B")])


@pytest.mark.parametrize(
    ("pad_mode", "gap"), [("silence", None), ("silence", 0.25), ("room_tone", 0.25)]
)
def test_a_padded_cut_that_still_squeezes_drops_and_revert_restores_exactly(
    tmp_path, monkeypatch, pad_mode, gap
):
    ws = _ws(
        tmp_path,
        monkeypatch,
        _marks((10.0, "A"), (30.1, "B")),
        pad_mode=pad_mode,
        decisions=[cut("c", 10.4, 30.0, gap=gap)],
    )
    assert EditService(ws).approve(["c"]) == 1
    landed = 10.5 + (gap or 0.0)
    assert _rows(ws.project) == _approx([(landed, "B")])
    [record] = ws.project.editorial.edit_log
    assert record.inverse is not None
    assert (record.inverse.pad is None) == (gap is None)
    _revert(ws, [record.id])
    assert _rows(load_project(ws.path)) == _approx([(10.0, "A"), (30.1, "B")])


@pytest.mark.parametrize("gap", [0.25, None])
def test_pad_follows_exactly_when_a_pad_is_laid(tmp_path, monkeypatch, gap):
    ws = _ws(
        tmp_path,
        monkeypatch,
        _marks((10.0, "A"), (30.1, "B")),
        decisions=[cut("c", 10.4, 30.0, gap=gap)],
    )
    calls: list[float] = []
    settle = cut_application.settle_padded_cut

    def spy(project, span, pad):
        calls.append(pad.pad.sec)
        return settle(project, span, pad)

    monkeypatch.setattr(cut_application, "settle_padded_cut", spy)
    assert EditService(ws).approve(["c"]) == 1
    assert calls == ([0.25] if gap else [])


def test_a_cut_on_a_project_with_a_huge_legacy_chapter_does_not_raise(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch, _marks((5.0, "A"), (1.7e308, "Far")))
    project = load_project(ws.path)
    assert project.editorial.chapters[-1].time == 1.7e308
    _cut(ws, 1.0, 2.0)
    ws.mutate("before add", "after add", lambda p: add_chapter(p, 20.0, "Z"))
    assert [title for _, title in _rows(load_project(ws.path))] == ["A", "Z", "Far"]
