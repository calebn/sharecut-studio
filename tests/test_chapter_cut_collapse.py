from __future__ import annotations

import json
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import cut_application
from podcast_mcp.edits.chapters import add_chapter
from podcast_mcp.edits.comment_remap import remap_review_anchors_for_replace
from podcast_mcp.edits.padded_cut import settle_padded_cut
from podcast_mcp.edits.reinsert import PadEdges, capture_anchors, pad_record
from podcast_mcp.edits.ripple import RippleRemoval
from podcast_mcp.edits.segment_insert import SegmentAudio, insert_segment
from podcast_mcp.edits.session_gap import open_session_gap
from podcast_mcp.edits.timeline_ops import (
    RippledSpan,
    _write_ripple_delete,
    insert_gap,
    move_segment,
)
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    ChapterMarker,
    EpisodeProject,
    SourceEdge,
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
    project = build(tmp_path, length=LONG)
    [anchor] = capture_anchors(project, [], chapters, 10.6, 30.0)
    assert (anchor.kind, anchor.index, anchor.post_start) == ("chapter", 0, None)
    assert anchor.start == pytest.approx(-0.6)
    assert anchor.chapter is not None
    assert anchor.chapter.time == pytest.approx(-0.6)
    assert (anchor.track_id, anchor.source) == ("host", SourceEdge(source_id=None, sec=10.0))
    assert capture_anchors(project, [], chapters, 10.6, 30.0, collapse=False) == []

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


def test_a_dropped_chapter_whose_audio_a_later_cut_took_returns_with_that_cut(
    tmp_path, monkeypatch
):
    ws = _ws(tmp_path, monkeypatch, _marks((0.0, "A"), (30.1, "B")))
    _cut(ws, 0.5, 30.0)
    assert _rows(ws.project) == _approx([(0.6, "B")])
    (first,) = [record.id for record in ws.project.editorial.edit_log]
    _cut(ws, 0.0, 0.2)
    _revert(ws, [first])
    assert _rows(load_project(ws.path)) == _approx([(29.9, "B")])
    [second] = [record.id for record in ws.project.editorial.edit_log]
    _revert(ws, [second])
    assert _rows(load_project(ws.path)) == _approx([(0.0, "A"), (30.1, "B")])


def test_revert_of_a_dropped_chapter_off_the_audio_clamps_to_zero(tmp_path, monkeypatch):
    project = build(tmp_path, layout="hole-left", length=12.0)
    project.editorial.chapters = _marks((0.98, "A"), (1.95, "B"))
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    _cut(ws, 1.0, 1.9)
    assert [title for _, title in _rows(ws.project)] == ["B"]
    [first] = [record.id for record in ws.project.editorial.edit_log]
    [anchor] = [a for a in ws.project.editorial.edit_log[0].inverse.anchors if a.kind == "chapter"]
    assert anchor.source is None
    _cut(ws, 0.0, 0.99)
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

    def spy(project, spans, pad):
        calls.append(pad.pad.sec)
        return settle(project, spans, pad)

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


IMAGE = "https://example.com/a.png"


def _exact(project: EpisodeProject) -> list[tuple[object, str, str | None]]:
    return [(c.time, c.title, c.image_url) for c in project.editorial.chapters]


def _expected(first: float, second: float = 30.1) -> list[tuple[object, str, str | None]]:
    return [
        (pytest.approx(first, abs=1e-9), "A", IMAGE),
        (pytest.approx(second, abs=1e-9), "B", None),
    ]


@pytest.mark.parametrize("first", [10.0, 9.9])
def test_revert_after_a_gap_between_a_dropped_chapter_and_the_seam_is_exact(
    tmp_path, monkeypatch, first
):
    ws = _ws(tmp_path, monkeypatch, _marks((first, "A", IMAGE), (30.1, "B")))
    _cut(ws, 10.6, 30.0)
    [record] = ws.project.editorial.edit_log
    ws.mutate(
        "before gap",
        "after gap",
        lambda p: insert_gap(p, 10.3, 5.0, defaults=load_defaults(), shift_anchors=True),
    )
    _revert(ws, [record.id])
    assert _exact(load_project(ws.path)) == _expected(first, 35.1)


@pytest.mark.parametrize("first", [10.0, 9.9])
@pytest.mark.parametrize("order", ["first-then-second", "second-then-first", "together"])
def test_revert_after_a_later_cut_took_a_dropped_chapters_audio_is_exact(
    tmp_path, monkeypatch, first, order
):
    ws = _ws(tmp_path, monkeypatch, _marks((first, "A", IMAGE), (30.1, "B")))
    _cut(ws, 10.6, 30.0)
    _cut(ws, 9.5, 10.5)
    ids = [record.id for record in ws.project.editorial.edit_log]
    if order == "together":
        _revert(ws, ids)
    else:
        for record_id in ids if order == "first-then-second" else ids[::-1]:
            _revert(ws, [record_id])
    restored = load_project(ws.path)
    assert _exact(restored) == _expected(first)
    assert restored.editorial.edit_log == []


def test_revert_puts_a_dropped_chapter_after_the_window_back_on_its_audio(tmp_path, monkeypatch):
    ws = _ws(tmp_path, monkeypatch, _marks((10.0, "A"), (30.1, "B"), (30.5, "C")))
    _cut(ws, 10.3, 30.0)
    [record] = ws.project.editorial.edit_log
    ws.mutate(
        "before gap",
        "after gap",
        lambda p: insert_gap(p, 10.35, 5.0, defaults=load_defaults(), shift_anchors=True),
    )
    _revert(ws, [record.id])
    assert _rows(load_project(ws.path)) == _approx([(10.0, "A"), (35.1, "B"), (35.5, "C")])


def test_a_reloaded_project_with_unsorted_chapters_collapses_like_a_sorted_one(
    tmp_path, monkeypatch
):
    ws = _ws(tmp_path, monkeypatch, _marks((30.1, "B"), (10.0, "A")))
    assert _rows(load_project(ws.path)) == [(30.1, "B"), (10.0, "A")]
    _cut(ws, 10.6, 30.0)
    assert _rows(load_project(ws.path)) == _approx([(10.7, "B")])


def test_a_pad_off_the_seam_decides_the_collapse_from_where_it_opened(tmp_path, monkeypatch):
    project = build(tmp_path, layout="hole-left", length=12.0)
    project.editorial.chapters = _marks((0.97, "A"), (2.0, "B"))
    project.edit_decisions = [cut("c", 1.0, 1.9, gap=1.0)]
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    assert EditService(ws).approve(["c"]) == 1
    [record] = ws.project.editorial.edit_log
    assert record.inverse is not None and record.inverse.pad is not None
    assert record.inverse.pad.offset_from_seam == pytest.approx(-0.05)
    assert _rows(ws.project) == _approx([(2.1, "B")])
    _revert(ws, [record.id])
    assert _rows(load_project(ws.path)) == _approx([(0.97, "A"), (2.0, "B")])


def test_revert_of_a_pad_off_the_seam_puts_back_the_fades_at_the_pad_edges(tmp_path, monkeypatch):
    project = build(tmp_path, layout="hole-right", length=12.0)
    project.edit_decisions = [cut("c", 1.0, 1.9, gap=0.25)]
    ws = workspace(project, monkeypatch, tmp_path, pad_mode="silence")
    assert EditService(ws).approve(["c"]) == 1
    padded = {c.id: c for c in ws.project.clips}
    assert (padded["extra-b"].fade_out_ms, padded["extra-c"].fade_in_ms) != (0, 0)
    [record] = ws.project.editorial.edit_log
    _revert(ws, [record.id])
    restored = {c.id: c for c in load_project(ws.path).clips}
    assert (restored["extra-b"].fade_out_ms, restored["extra-c"].fade_in_ms) == (0, 0)
    assert restored["extra-c"].join_in_mode == padded["extra-c"].join_in_mode


def test_a_two_span_padded_cut_defers_only_the_earliest_span(tmp_path):
    project = build(tmp_path, length=LONG)
    project.editorial.chapters = _marks((10.0, "A"), (20.05, "E"), (21.2, "F"), (31.2, "C"))
    spans: list[RippledSpan] = []
    removal = RippleRemoval.of(unselected=[(10.6, 20.0), (21.5, 31.0)])
    defaults = load_defaults()
    _write_ripple_delete(
        project, removal, record_log=False, defaults=defaults, spans_out=spans, pad_follows=True
    )
    assert [title for _, title in _rows(project)] == ["A", "E", "C"]
    insert_gap(project, 10.6, 0.8, defaults=defaults, shift_anchors=True)
    pad = PadEdges(pad_record(sec=0.8, offset_from_seam=0.0, room_tone_clip_ids=[]))
    settled = settle_padded_cut(project, spans, pad)
    assert [(s.start, s.end) for s in settled] == [(10.6, 20.0), (21.5, 31.0)]
    assert _rows(project) == _approx([(10.0, "A"), (11.45, "E"), (13.1, "C")])


def test_direct_cut_receipt_counts_titles_and_undo_restores_exact_chapters(tmp_path, monkeypatch):
    before = _marks((10.0, "Same"), (15.0, "Other"), (20.0, "Same"), (30.1, "Later"))
    ws = _ws(tmp_path, monkeypatch, before)
    result = submit_host_command_result(
        str(ws.path),
        "CutRange",
        {"start": 10.6, "end": 30.0, "mode": "ripple", "use_inaudible_opt": False},
    )
    assert result["dropped_chapter_titles"] == ["Same", "Other", "Same"]
    assert _rows(load_project(ws.path)) == _approx([(10.7, "Later")])
    submit_host_history_command(str(ws.path), "UndoHistory", {}, unguarded=True)
    assert load_project(ws.path).editorial.chapters == before


def test_direct_cut_receipt_counts_only_missing_duplicate_and_omits_later_no_loss(
    tmp_path, monkeypatch
):
    ws = _ws(tmp_path, monkeypatch, _marks((5.0, "Same"), (20.0, "Same"), (35.0, "Later")))
    result = submit_host_command_result(
        str(ws.path),
        "CutRange",
        {"start": 10.0, "end": 30.0, "mode": "ripple", "use_inaudible_opt": False},
    )
    assert result["dropped_chapter_titles"] == ["Same"]
    assert _rows(load_project(ws.path)) == _approx([(5.0, "Same"), (15.0, "Later")])
    result = submit_host_command_result(
        str(ws.path),
        "CutRange",
        {"start": 1.0, "end": 2.0, "mode": "ripple", "use_inaudible_opt": False},
    )
    assert "dropped_chapter_titles" not in result


def test_direct_cut_same_command_retry_replays_receipt_without_a_second_history_step(
    tmp_path, monkeypatch
):
    from podcast_mcp.services.document_sync.host_submit import submit_host_document_command

    ws = _ws(tmp_path, monkeypatch, _marks((20.0, "Inside"), (35.0, "Later")))
    payload = {"start": 10.0, "end": 30.0, "mode": "ripple", "use_inaudible_opt": False}
    first = submit_host_document_command(
        str(ws.path), "CutRange", payload, command_id="receipt-retry", include_snapshot=False
    )
    saved = load_project(ws.path)
    head = saved.history.head_id()
    chapters = list(saved.editorial.chapters)
    retry = submit_host_document_command(
        str(ws.path), "CutRange", payload, command_id="receipt-retry", include_snapshot=False
    )
    assert first["command"]["payload"]["result"]["dropped_chapter_titles"] == ["Inside"]
    assert retry["idempotent"] is True
    assert retry["command"]["payload"]["result"] == first["command"]["payload"]["result"]
    saved = load_project(ws.path)
    assert saved.history.head_id() == head
    assert saved.editorial.chapters == chapters


def _pending_add_chapter(edit_id: str, at: float, title: str):
    from podcast_mcp.models import ChapterProposal, EditDecision, EditDecisionType, EditTimebase

    return EditDecision(
        id=edit_id,
        track_id=None,
        type=EditDecisionType.ADD_CHAPTER,
        start=at,
        end=at,
        timebase=EditTimebase.TIMELINE,
        reason="nl:add_chapter",
        review_required=True,
        applied=False,
        chapter_proposal=ChapterProposal(time=at, title=title),
    )


def test_mixed_approve_reports_dropped_chapter_even_when_batch_adds_same_title(
    tmp_path, monkeypatch
):
    from podcast_mcp.services.document_sync.host_submit import submit_host_document_command

    ws = _ws(
        tmp_path,
        monkeypatch,
        _marks((10.0, "Same"), (30.1, "Same"), (35.0, "Later")),
        decisions=[
            cut("c1", 10.6, 30.0, gap=None),
            _pending_add_chapter("add_same", 2.0, "Same"),
        ],
    )
    first = submit_host_document_command(
        str(ws.path),
        "ApproveEdits",
        {"ids": ["c1", "add_same"], "hold_blocked": True},
        command_id="mixed-approve-1",
        include_snapshot=False,
    )
    assert first["command"]["payload"]["result"]["dropped_chapter_titles"] == ["Same"]
    assert first["review_result"]["dropped_chapter_titles"] == ["Same"]
    retry = submit_host_document_command(
        str(ws.path),
        "ApproveEdits",
        {"ids": ["c1", "add_same"], "hold_blocked": True},
        command_id="mixed-approve-1",
        include_snapshot=False,
    )
    assert retry["idempotent"] is True
    assert retry["review_result"]["dropped_chapter_titles"] == ["Same"]
    assert _rows(load_project(ws.path)) == _approx([(2.0, "Same"), (10.7, "Same"), (15.6, "Later")])


def test_approve_edits_tool_cli_and_unreported_mode_carry_dropped_chapters(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from podcast_mcp.cli.main import app

    ws_plain = _ws(
        tmp_path / "plain",
        monkeypatch,
        _marks((10.0, "Intro"), (30.1, "Keep")),
        decisions=[cut("c1", 10.6, 30.0, gap=None)],
    )
    plain = submit_host_command_result(str(ws_plain.path), "ApproveEdits", {"ids": ["c1"]})
    assert plain == {"count": 1, "dropped_chapter_titles": ["Intro"]}

    ws_mcp = _ws(
        tmp_path / "mcp",
        monkeypatch,
        _marks((10.0, "Intro"), (30.1, "Keep")),
        decisions=[cut("c1", 10.6, 30.0, gap=None), _pending_add_chapter("a1", 2.0, "Intro")],
    )
    reply = json.loads(mcp_server.approve_edits_tool(str(ws_mcp.path), ["c1", "a1"]))
    assert reply["approved_count"] == 2
    assert reply["dropped_chapter_titles"] == ["Intro"]

    ws_cli = _ws(
        tmp_path / "cli",
        monkeypatch,
        _marks((10.0, "Intro"), (30.1, "Keep")),
        decisions=[cut("c1", 10.6, 30.0, gap=None), _pending_add_chapter("a1", 2.0, "Intro")],
    )
    cli_res = CliRunner().invoke(
        app, ["edit", "approve", "--project", str(ws_cli.path), "--ids", "c1,a1"]
    )
    assert cli_res.exit_code == 0, cli_res.output
    assert 'Approved 2 edit(s). Removed chapter: "Intro".' in cli_res.output


def test_approve_held_and_noloss_omit_dropped_chapters(tmp_path, monkeypatch):
    from podcast_mcp.models import EditDecision, EditDecisionType

    mute = EditDecision(
        id="m1",
        track_id="host",
        type=EditDecisionType.MUTE,
        start=10.5,
        end=11.5,
        reason="filler:um",
        review_required=True,
        applied=False,
        scope="track",
    )
    ws = _ws(
        tmp_path,
        monkeypatch,
        _marks((10.0, "Intro"), (30.1, "Keep")),
        decisions=[mute, cut("c1", 1.0, 2.0, gap=None)],
    )
    res = submit_host_command_result(
        str(ws.path), "ApproveEdits", {"ids": ["m1", "c1"], "hold_blocked": True}
    )
    assert res["count"] == 2
    assert "dropped_chapter_titles" not in res


def test_apply_suggested_actions_and_revise_report_dropped_chapters_without_masking(
    tmp_path, monkeypatch
):
    c1 = cut("c1", 10.6, 15.0, gap=None)
    c1.reason = "filler:um"
    c2 = cut("c2", 25.0, 29.0, gap=None)
    c2.reason = "filler:uh"
    ws = _ws(
        tmp_path,
        monkeypatch,
        _marks((12.0, "Ad"), (27.0, "Ad"), (35.0, "Outro")),
        decisions=[c1, c2],
    )
    first = json.loads(
        mcp_server.apply_suggested_actions_tool(str(ws.path), overrides={"c2": "leave"})
    )
    assert first["dropped_chapter_titles"] == ["Ad"]
    assert first["summary"] == 'Applied 1 leave, 1 cut. Removed chapter: "Ad".'

    # Revising to restore the first "Ad" while cutting the second "Ad" must still report "Ad".
    revised = json.loads(
        mcp_server.apply_suggested_actions_tool(
            str(ws.path), overrides={"c1": "leave", "c2": "cut"}, revise=True
        )
    )
    assert revised["dropped_chapter_titles"] == ["Ad"]
    assert revised["summary"] == 'Applied 1 leave, 1 cut. Removed chapter: "Ad".'

    kept = json.loads(
        mcp_server.apply_suggested_actions_tool(
            str(ws.path), overrides={"c1": "leave", "c2": "leave"}, revise=True
        )
    )
    assert "dropped_chapter_titles" not in kept
    assert kept["summary"] == "Applied 2 leave."
