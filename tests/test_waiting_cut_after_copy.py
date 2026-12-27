"""A cut that waits for approval still works after its passage was copied, and spares the copy."""

from __future__ import annotations

from pathlib import Path

import pytest

from late_view import Show
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.receipt_index import find_unremoved_sources
from podcast_mcp.edits.tighten import propose_tighten_edits
from podcast_mcp.edits.tighten_intensity import with_tighten_intensity
from podcast_mcp.edits.timeline_ops import duplicate_segment
from podcast_mcp.models import CutIntent, EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.models.editorial import AppliedEditRecord
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document.timeline import TimelineService
from test_held_times import _layout
from test_tighten_approval_agrees import SYNTH_RATE, _defaults, _project, _scene

COPIES = {"teaser": 0.0, "right after": 14.0, "at the end": 145.0}


@pytest.fixture
def show(minimal_project: Path) -> Show:
    return Show(minimal_project)


def _wait(show: Show, start: float, end: float, kind: EditDecisionType) -> str:
    waiting = EditDecision(
        id=f"w{start}",
        track_id="host",
        type=kind,
        start=start,
        end=end,
        applied=False,
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
    )

    def add(project: EpisodeProject) -> None:
        project.editorial.edit_decisions.append(waiting)

    with write_grant(WriteGrantKind.DISPATCHER):
        show.sync.ws.mutate("before", "after", add)
    return waiting.id


def _copy(show: Show, at: float, how: str) -> None:
    if how == "duplicate":
        show.send("DuplicateSegment", {"source_start": 8, "source_end": 14, "insert_at": at})
        return
    held = TimelineService(show.sync.ws).copy_segment(8, 14, ["host", "guest"]).model_dump()
    paste = {"insert_at": at, "duration": 6.0, "extracts": held["extracts"]}
    show.send("PasteSegment", {**paste, "mode": "ripple"})


def _approve(show: Show, *ids: str) -> list[object]:
    result = show.send("ApproveEdits", {"ids": list(ids), "hold_blocked": True})
    return result["review_result"]["held"]


@pytest.mark.parametrize("how", ["duplicate", "paste"])
@pytest.mark.parametrize("at", COPIES.values(), ids=COPIES)
def test_the_cut_is_made_in_the_passage_and_the_copy_keeps_the_words(
    show: Show, at: float, how: str
) -> None:
    cut = _wait(show, 10, 12, EditDecisionType.REMOVE)
    _copy(show, at, how)
    assert _approve(show, cut) == []
    plays = [(start, end) for _at, start, end in _layout(show)]
    assert (8, 14) in plays
    assert [span for span in plays if span[0] == 0 or span[0] == 12] == [
        (0, 10),
        (12, 14 if at == 14 else 30),
    ]


def _drag(show: Show, start: float, by: float) -> None:
    """Both speakers' clips that start at ``start``, moved by hand."""
    clips = [c for c in show.sync.ws.project.clips if c.timeline_start == start]
    moves = [{"clip_id": c.id, "track_id": c.track_id, "timeline_start": start + by} for c in clips]
    show.send("MoveClips", {"clips": moves})


def test_a_passage_moved_by_copying_it_and_cutting_the_original_keeps_its_cut(show: Show) -> None:
    cut = _wait(show, 10, 12, EditDecisionType.REMOVE)
    _copy(show, 50, "duplicate")
    show.cut(8, 14)
    assert _approve(show, cut) == []
    assert not any(start < 12 and end > 10 for _at, start, end in _layout(show))


def test_a_cut_beside_a_copied_passage_follows_its_words(show: Show) -> None:
    cut = _wait(show, 16, 18, EditDecisionType.REMOVE)
    _copy(show, 14, "duplicate")
    _drag(show, 20, 70)
    assert _approve(show, cut) == []
    plays = [(start, end) for _at, start, end in _layout(show)]
    assert (14, 16) in plays
    assert (18, 30) in plays


def test_cuts_approved_one_by_one_all_land_in_the_first_of_two_equal_passages(show: Show) -> None:
    show.send("SplitAtTime", {"at_time": 8.0})
    cuts = [_wait(show, at, at + 1, EditDecisionType.REMOVE) for at in (9, 11)]
    _copy(show, 14, "duplicate")
    assert [_approve(show, cut) for cut in cuts] == [[], []]
    plays = [(start, end) for _at, start, end in _layout(show)][:6]
    assert plays == [(0, 8), (8, 9), (10, 11), (12, 14), (8, 14), (14, 30)]


def test_a_teaser_made_again_after_it_was_cut_leaves_the_words_in_their_place(show: Show) -> None:
    show.send("SplitAtTime", {"at_time": 8.0})
    show.send("SplitAtTime", {"at_time": 14.0})
    cut = _wait(show, 10, 12, EditDecisionType.REMOVE)
    _copy(show, 0, "duplicate")
    show.cut(0, 6)
    _copy(show, 0, "duplicate")
    assert _approve(show, cut) == []
    plays = [(start, end) for _at, start, end in _layout(show)][:5]
    assert plays == [(8, 14), (0, 8), (8, 10), (12, 14), (14, 30)]


@pytest.mark.parametrize("at", [10, 12], ids=["before", "after"])
def test_a_cut_of_just_the_copied_words_leaves_one_of_them(show: Show, at: float) -> None:
    cut = _wait(show, 10, 12, EditDecisionType.REMOVE)
    show.send("DuplicateSegment", {"source_start": 10, "source_end": 12, "insert_at": at})
    assert _approve(show, cut) == []
    assert _layout(show)[:3] == [(0, 0, 10), (10, 10, 12), (12, 12, 30)]


def test_a_mute_that_waits_silences_the_words_in_the_copy_too(show: Show) -> None:
    """A mute is on the recording's words, wherever they play."""
    mute = _wait(show, 10, 12, EditDecisionType.MUTE)
    _copy(show, 0, "duplicate")
    assert _approve(show, mute) == []
    clips = [c for c in show.sync.ws.project.clips if c.track_id == "host" and c.source_start < 30]
    assert {c.timeline_start for c in clips if c.mute_regions} == {0, 6}


@pytest.mark.parametrize("intent", CutIntent)
@pytest.mark.parametrize("copied", [(0.0, 20.0, 0.0), (10.0, 25.0, 49.0)], ids=["first", "last"])
def test_tighten_suggestions_are_approved_alike_with_and_without_a_teaser(
    tmp_path: Path, copied: tuple[float, float, float], intent: CutIntent
) -> None:
    """The first copy ends inside a filler, whose words then play in the copy alone."""
    show = _project(tmp_path / "p", _scene(15, 50.0), shift_sec=0.0, rate=SYNTH_RATE)
    ids = [d.id for d in propose_tighten_edits(show, _defaults(), intensity="aggressive").decisions]
    defaults = with_tighten_intensity(_defaults(), "aggressive")

    def approved(project: EpisodeProject) -> tuple[set[str], float]:
        def played() -> float:
            return sum(c.source_end - c.source_start for c in project.clips)

        before = played()
        held: list = []
        approve_edits(project, ids, defaults=defaults, application_intent=intent, held_out=held)
        return {h.edit_id for h in held}, before - played()

    copy = show.model_copy(deep=True)
    duplicate_segment(copy, *copied, defaults=defaults)
    plain_held, plain_gone = approved(show)
    held, gone = approved(copy)
    assert len(plain_held) < len(ids)
    assert held == plain_held
    assert gone == pytest.approx(plain_gone, abs=1e-3)


def test_a_cut_that_took_nothing_is_still_reported(show: Show) -> None:
    cut = _wait(show, 10, 12, EditDecisionType.REMOVE)
    _copy(show, 0, "duplicate")
    before = show.sync.ws.project
    (edit,) = (e for e in before.edit_decisions if e.id == cut)
    row = AppliedEditRecord(
        id="r", decision_ids=[cut], operation="ripple_delete", applied_at="2026-01-01T00:00:00Z"
    )
    assert find_unremoved_sources(before, before, [edit], {cut: row}, {}) == {cut}
