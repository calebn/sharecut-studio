"""A duplicated project can approve the captions and camera picks that waited in the first one."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from tests.test_times_read_at import (  # noqa: F401
    Edit,
    _head,
    _no_transcript_gate,
    _pinned,
    _propose,
    _send,
    _show,
    cut,
    gap,
    move_part,
)

from podcast_mcp.models import load_project
from podcast_mcp.project.io import copy_relocated_workspace
from podcast_mcp.project.store import WriteGrantKind, write_grant

pytestmark = pytest.mark.agent_review_required

EDITS: list[Any] = [
    pytest.param([], id="nothing"),
    pytest.param([cut(30, 36)], id="cut-before"),
    pytest.param([cut(100, 103)], id="cut-after"),
    pytest.param([gap(5, 4), cut(20, 21)], id="gap-and-cut"),
]


def _copy(path: Path, to: Path) -> Path:
    with write_grant(WriteGrantKind.DISPATCHER):
        return Path(copy_relocated_workspace(path, to, name="Copy"))


def _approve(path: Path, *ids: str) -> list[str]:
    result = _send(path, "ApproveEdits", ids=list(ids), hold_blocked=True)
    return [row["code"] for row in result["held"]]


def _program(path: Path) -> tuple[list[tuple[str, float, float]], Any]:
    overlays = load_project(path).timeline.program.overlays
    return [(o.kind, round(o.start, 3), round(o.end, 3)) for o in overlays], _pinned(path)


@pytest.mark.parametrize("edits", EDITS)
def test_both_projects_end_up_the_same(tmp_path: Path, edits: list[Edit]) -> None:
    (tmp_path / "first").mkdir()
    path = _show(tmp_path / "first", [(60.0, 64.0), (80.0, 84.0), (90.0, 94.0)])
    moved, trimmed, updated = (o.id for o in load_project(path).timeline.program.overlays)
    _propose(path, "AddOverlay", kind="lower_third", ref="track-0", start=40.0, end=44.0)
    _propose(path, "MoveOverlay", overlay_id=moved, start=66.0)
    _propose(path, "TrimOverlay", overlay_id=trimmed, end=82.0)
    _propose(path, "UpdateOverlay", overlay_id=updated, start=91.0, end=95.0)
    ids = _propose(path, "PinShot", cam="camA", also=["camB"], start=50.0, end=55.0)
    for edit in edits:
        edit(path)
    copy = _copy(path, tmp_path / "copy")
    assert [_approve(one, *ids) for one in (path, copy)] == [[], []]
    assert _program(copy) == _program(path)
    assert len(_program(copy)[0]) == 4


def test_a_live_switch_that_was_suggested_can_be_approved_there(tmp_path: Path) -> None:
    (tmp_path / "first").mkdir()
    path = _show(tmp_path / "first")
    head = _head(path)
    watched = [{"start": 45.0, "end": 50.0, "times_head_id": head}]
    pin = {"cam": "camA", "also": ["camB"], "start": 50.0, "end": 55.0}
    ids = _propose(path, "PinShot", **pin, times_head_id=head, watched=watched)
    copy = _copy(path, tmp_path / "copy")
    assert [_approve(one, *ids) for one in (path, copy)] == [[], []]
    assert _program(copy) == _program(path)


def test_what_was_cut_away_or_taken_apart_stays_pending_there(tmp_path: Path) -> None:
    (tmp_path / "first").mkdir()
    path = _show(tmp_path / "first", [(60.0, 64.0)])
    _propose(path, "AddOverlay", kind="lower_third", ref="track-0", start=40.0, end=44.0)
    ids = _propose(path, "PinShot", cam="camA", also=["camB"], start=50.0, end=56.0)
    move_part(52.0, 54.0, 10.0)(path)
    cut(41.0, 47.0)(path)
    copy = _copy(path, tmp_path / "copy")
    before = _program(copy)
    assert len(_approve(copy, *ids)) == 2
    assert _program(copy) == before


@pytest.mark.parametrize(
    "changes",
    [
        [("MoveOverlay", {"start": 61.0}), ("TrimOverlay", {"end": 66.0})],
        [("TrimOverlay", {"start": 59.0}), ("TrimOverlay", {"end": 66.0})],
    ],
    ids=["move-and-trim", "both-edges"],
)
def test_two_changes_of_one_caption_do_not_undo_each_other(tmp_path: Path, changes: Any) -> None:
    (tmp_path / "first").mkdir()
    path = _show(tmp_path / "first", [(60.0, 64.0)])
    (caption,) = (o.id for o in load_project(path).timeline.program.overlays)
    ids: list[str] = []
    for kind, change in changes:
        ids = _propose(path, kind, overlay_id=caption, **change)
    cut(30, 36)(path)
    copy = _copy(path, tmp_path / "copy")
    assert [_approve(one, *ids) for one in (path, copy)] == [[], []]
    assert _program(copy) == _program(path)
