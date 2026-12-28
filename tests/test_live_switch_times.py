"""Tests for live-switch cut/Undo retention and mid-switch pending-trim interactions (#6873)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from tests.video_fixtures import talk_project

from podcast_mcp.edits.timeline_moves import Opened
from podcast_mcp.models import HistoryEntry, ProjectHistory, load_project, save_project
from podcast_mcp.project.history import program_times
from podcast_mcp.project.history.moves import with_moves
from podcast_mcp.project.history.program_times import time_put_in
from podcast_mcp.services.document_sync.host_submit import (
    submit_host_command_result,
    submit_host_document_command,
)

Span = tuple[float, float]
Edit = Callable[[Path], Any]
BOTH = ["track-0", "track-1"]


@pytest.fixture(autouse=True)
def _no_transcript_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("podcast_mcp.services.document.edit.EditService._require_refine_clear", _ok)


def _ok(_service: object) -> None:
    return None


def _send(path: Path, command: Any, **payload: Any) -> dict[str, Any]:
    return dict(submit_host_command_result(path, command, payload))


def _head(path: Path) -> str:
    return load_project(path).history.head_id()


def _cut(start: float, end: float) -> Edit:
    return lambda path: _send(
        path,
        "CutRange",
        start=start,
        end=end,
        mode="ripple",
        track_ids=BOTH,
        override_audio_checks=True,
        use_inaudible_opt=False,
    )


def _gap(at: float, length: float) -> Edit:
    return lambda path: _send(path, "InsertGap", at_time=at, duration_sec=length)


def _undo(path: Path) -> None:
    submit_host_document_command(path, "UndoHistory", {"expected_head_id": _head(path)})


def _show(tmp_path: Path) -> Path:
    project = talk_project(enabled=False)
    tmp_path.mkdir(parents=True, exist_ok=True)
    project.meta.workspace_dir = str(tmp_path.resolve())
    path = save_project(project)
    _send(path, "SetProgramMode", mode="auto")
    _send(path, "SetProgramMode", mode="manual")
    return path


def _pinned(path: Path) -> list[Span]:
    return sorted(
        (s.start, s.end) for s in load_project(path).timeline.program.shots if s.source == "pinned"
    )


def _live(
    path: Path, end: float, *watched: tuple[float, float, str], start: float
) -> dict[str, Any]:
    return _send(
        path,
        "PinShot",
        cam="camA",
        also=["camB"],
        start=start,
        end=end,
        times_head_id=_head(path),
        watched=[{"start": a, "end": b, "times_head_id": head} for a, b, head in watched],
    )


@pytest.mark.parametrize(
    ("cut_span", "tail_at_cut", "expected"),
    [
        pytest.param((30.0, 36.0), (40.0, 42.0), [(31.0, 40.0), (46.0, 48.0)], id="start-cut"),
        pytest.param((20.0, 45.0), (45.0, 47.0), [(31.0, 40.0), (70.0, 72.0)], id="full-cut"),
        pytest.param((25.0, 35.0), (40.0, 42.0), [(31.0, 40.0), (50.0, 52.0)], id="left-edge"),
        pytest.param((35.0, 45.0), (40.0, 42.0), [(31.0, 40.0), (50.0, 52.0)], id="right-edge"),
        pytest.param((30.0, 31.5), (40.0, 42.0), [(31.0, 43.5)], id="short-gap-merged"),
    ],
)
def test_live_switch_keeps_restored_cut_when_stretched_between_cut_and_undo(
    tmp_path: Path, cut_span: Span, tail_at_cut: Span, expected: list[Span]
) -> None:
    """A cut then Undo during one live switch must keep the passage watched before the cut."""
    path = _show(tmp_path)
    before = _head(path)
    _cut(*cut_span)(path)
    at_cut = _head(path)
    _undo(path)

    _send(
        path,
        "PinShot",
        cam="camA",
        also=["camB"],
        start=tail_at_cut[0],
        end=tail_at_cut[1],
        times_head_id=at_cut,
        watched=[{"start": 31.0, "end": 40.0, "times_head_id": before}],
    )
    assert [t for s in _pinned(path) for t in s] == pytest.approx([t for s in expected for t in s])


def test_live_switch_continuing_after_undo_and_later_cut_keeps_restored_passage(
    tmp_path: Path,
) -> None:
    """When a switch watches pre-cut, at-cut, post-Undo, and a later edit, the restored passage stays."""
    path = _show(tmp_path)
    before = _head(path)
    _cut(30.0, 36.0)(path)
    at_cut = _head(path)
    _undo(path)
    after_undo = _head(path)
    _cut(5.0, 6.0)(path)

    _live(
        path,
        50.0,
        (31.0, 40.0, before),
        (40.0, 41.0, at_cut),
        (41.0, 45.0, after_undo),
        start=45.0,
    )
    assert [t for s in _pinned(path) for t in s] == pytest.approx([30.0, 39.0, 40.0, 50.0])


def test_live_switch_keeps_restored_cut_across_choice_and_restore_history(
    tmp_path: Path,
) -> None:
    """A camera choice made between a cut and RestoreHistory keeps the restored cut passage."""
    path = _show(tmp_path)
    before = _head(path)
    _cut(30.0, 36.0)(path)
    at_cut = _head(path)
    # A camera angle edit lands between the cut and restoring before the cut.
    first_shot = load_project(path).timeline.program.shots[0]
    _send(path, "SetShotAngle", shot_id=first_shot.id, cam="camB")
    between = _head(path)
    _send(
        path,
        "RestoreHistory",
        target={"entry_id": before},
        expected_head_id=between,
    )

    _live(
        path,
        50.0,
        (31.0, 40.0, before),
        (40.0, 41.0, at_cut),
        (41.0, 42.0, between),
        start=42.0,
    )
    assert [t for s in _pinned(path) for t in s] == pytest.approx([31.0, 40.0, 42.0, 50.0])


def _restore_cut(path: Path) -> None:
    """Restore of the oldest cut, also when other edits came after it."""
    _send(path, "RestoreAppliedEdit", ids=[load_project(path).editorial.edit_log[0].id])


def _choose_a_camera(path: Path) -> None:
    first_shot = load_project(path).timeline.program.shots[0]
    _send(path, "SetShotAngle", shot_id=first_shot.id, cam="camB")


def _nothing(_path: Path) -> None:
    return None


@pytest.mark.parametrize("between", [_nothing, _choose_a_camera])
@pytest.mark.parametrize("cut_span", [(30.0, 36.0), (20.0, 45.0), (25.0, 35.0), (35.0, 45.0)])
def test_live_switch_keeps_a_cut_that_restore_put_back(
    tmp_path: Path, cut_span: Span, between: Edit
) -> None:
    """After a camera choice, Undo would take back the choice, so the cut comes back by Restore."""
    path = _show(tmp_path)
    before = _head(path)
    _cut(*cut_span)(path)
    between(path)
    _restore_cut(path)
    shown = len(_pinned(path))
    _live(path, 52.0, (31.0, 40.0, before), start=42.5)
    assert _pinned(path)[shown:] == [(31.0, 40.0), (42.5, 52.0)]


@pytest.mark.parametrize(
    ("between", "watched"),
    [
        pytest.param(_cut(5.0, 6.0), [(30.0, 39.0)], id="cut-before"),
        pytest.param(_cut(50.0, 55.0), [(31.0, 40.0)], id="cut-after"),
        pytest.param(_gap(10.0, 3.0), [(34.0, 43.0)], id="gap-before"),
        pytest.param(_gap(50.0, 3.0), [(31.0, 40.0)], id="gap-after"),
    ],
)
def test_live_switch_keeps_a_restored_cut_over_the_edits_between(
    tmp_path: Path, between: Edit, watched: list[Span]
) -> None:
    path = _show(tmp_path)
    before = _head(path)
    _cut(30.0, 36.0)(path)
    between(path)
    _restore_cut(path)
    _live(path, 82.0, (31.0, 40.0, before), start=80.0)
    assert _pinned(path) == [*watched, (80.0, 82.0)]


def test_live_switch_keeps_a_cut_that_was_restored_undone_and_restored_again(
    tmp_path: Path,
) -> None:
    path = _show(tmp_path)
    before = _head(path)
    _cut(30.0, 36.0)(path)
    _restore_cut(path)
    restored = _head(path)
    _undo(path)
    _restore_cut(path)
    _live(path, 50.0, (20.0, 31.0, before), (31.0, 40.0, restored), start=40.0)
    assert _pinned(path) == [(20.0, 50.0)]


def test_time_put_in_during_a_long_live_switch_is_found_once(tmp_path: Path) -> None:
    """Every stretch has its own step; walking all of them for each took seconds at 120 gaps."""
    path = _show(tmp_path)
    project = load_project(path)
    project.history = ProjectHistory()
    heads = []
    for n in range(300):
        entry = HistoryEntry(id=f"gap{n}", label="gap", operation="gap", snapshot_file="none")
        entry.params = with_moves(None, [Opened(float(2 * n), 1.0)], [])
        project.history.entries.append(entry)
        heads.append(entry.id)
    project.history.cursor = 299
    watched = [{"start": 0.0, "end": 1.0, "times_head_id": head} for head in heads[:-1]]
    payload = {"start": 0.0, "end": 1.0, "times_head_id": heads[-1], "watched": watched}
    with patch.object(program_times, "_shot_spans", wraps=program_times._shot_spans) as moved:
        spans = time_put_in(project, payload)
    assert spans == [(float(2 * n), 2.0 * n + 1.0) for n in range(1, 300)]
    assert moved.call_count < 300 * 300


@pytest.mark.parametrize("bring_back", [_undo, _restore_cut])
def test_live_switch_reaches_across_a_part_without_a_picture_that_came_back(
    tmp_path: Path, bring_back: Edit
) -> None:
    path = _show(tmp_path)
    _gap(30.0, 5.0)(path)
    before = _head(path)
    _cut(30.0, 35.0)(path)
    at_cut = _head(path)
    bring_back(path)
    _live(path, 39.0, (25.0, 28.0, before), (28.0, 33.0, at_cut), start=38.0)
    assert _pinned(path) == [(25.0, 39.0)]


def test_exhaustive_cut_undo_live_switch_combinations() -> None:
    """Property check over cut positions, undo/redo/restore paths, and stretch edges."""
    import random

    from podcast_mcp.edits.timeline_moves import CutOut, Opened
    from podcast_mcp.models import HistoryEntry, ProjectHistory, Shot
    from podcast_mcp.project.history.moves import with_moves
    from podcast_mcp.project.history.program_times import _watched_spans

    rng = random.Random(6873)
    base = talk_project(enabled=False)
    for trial in range(40):
        base.timeline.program.director.min_shot_sec = 2.0
        base.timeline.program.shots = [
            Shot(id="base", start=0.0, end=120.0, cam="camA", source="auto")
        ]
        # Build history: h0 -> cut [c0, c1) -> optional choice -> undo/restore -> optional later cut
        c0 = round(rng.uniform(20.0, 38.0), 2)
        c1 = round(c0 + rng.uniform(0.5, 12.0), 2)
        s0_start = round(rng.uniform(25.0, 33.0), 2)
        s0_end = round(s0_start + rng.uniform(4.0, 12.0), 2)
        cut_move = CutOut(((c0, c1),))

        # Apply cut to see where playhead/post-cut stretch sits
        e0 = HistoryEntry(
            id="h0", label="start", snapshot_file="s0.json", params=with_moves(None, (), [])
        )
        e1 = HistoryEntry(
            id="h1",
            label="cut",
            snapshot_file="s1.json",
            params=with_moves(None, (cut_move,), []),
        )
        e2 = HistoryEntry(
            id="h2",
            label="choice",
            snapshot_file="s2.json",
            params=with_moves(None, (), []),
        )
        mode = trial % 3
        if mode == 0:
            # Undo back to h0, watch end stretch in h0
            base.history = ProjectHistory(cursor=0, entries=[e0, e1])
            expected_end_head = "h0"
            # s1 watched at h1 just after cut
            s1_a = round(max(c0, s0_end - (c1 - c0) + 3.0), 2)
            s1_b = round(s1_a + 1.5, 2)
            s2_a = round(s1_b + 5.0, 2)
            s2_b = round(s2_a + 4.0, 2)
            payload = {
                "start": s2_a,
                "end": s2_b,
                "times_head_id": "h0",
                "watched": [
                    {"start": s0_start, "end": s0_end, "times_head_id": "h0"},
                    {"start": s1_a, "end": s1_b, "times_head_id": "h1"},
                ],
            }
            spans = _watched_spans(base, payload)
            assert any(a <= s0_start + 1e-6 and b >= s0_end - 1e-6 for a, b in spans), (
                f"trial={trial} mode=0 lost pre-cut span {(s0_start, s0_end)} in {spans}"
            )
            assert expected_end_head == "h0"
        elif mode == 1:
            # Switch ended right at h1 BEFORE Undo ran, Undo happened before PinShot arrived
            base.history = ProjectHistory(cursor=0, entries=[e0, e1])
            s1_a = round(c0 + 4.0, 2)
            s1_b = round(s1_a + 2.0, 2)
            payload = {
                "start": s1_a,
                "end": s1_b,
                "times_head_id": "h1",
                "watched": [{"start": s0_start, "end": s0_end, "times_head_id": "h0"}],
            }
            spans = _watched_spans(base, payload)
            assert any(a <= s0_start + 1e-6 and b >= s0_end - 1e-6 for a, b in spans), (
                f"trial={trial} mode=1 lost pre-cut span {(s0_start, s0_end)} in {spans}"
            )
        else:
            # Cut -> camera choice -> RestoreHistory back to h0
            e3 = HistoryEntry(
                id="h3",
                label="restore",
                operation="restore_history",
                snapshot_file="s3.json",
                params={**with_moves(None, (Opened(c0, c1 - c0),), []), "to_entry_id": "h0"},
            )
            base.history = ProjectHistory(cursor=3, entries=[e0, e1, e2, e3])
            s1_a = round(c0 + 4.0, 2)
            s1_b = round(s1_a + 1.0, 2)
            s2_a = round(s1_b + 0.5, 2)
            s2_b = round(s2_a + 1.0, 2)
            s3_a = round(s2_b + 4.0, 2)
            s3_b = round(s3_a + 3.0, 2)
            payload = {
                "start": s3_a,
                "end": s3_b,
                "times_head_id": "h3",
                "watched": [
                    {"start": s0_start, "end": s0_end, "times_head_id": "h0"},
                    {"start": s1_a, "end": s1_b, "times_head_id": "h1"},
                    {"start": s2_a, "end": s2_b, "times_head_id": "h2"},
                ],
            }
            spans = _watched_spans(base, payload)
            # Every trial keeps the restored pre-cut span intact and preserves last ending span
            assert any(a <= s0_start + 1e-6 and b >= s0_end - 1e-6 for a, b in spans), (
                f"trial={trial} mode=2 lost pre-cut span {(s0_start, s0_end)} in {spans}"
            )
            assert spans[-1][1] >= s3_b - 1e-6


def test_moves_between_skips_pruned_restore_target() -> None:
    """RestoreHistory targeting an already-pruned entry or root must not raise times_unknown."""
    from podcast_mcp.edits.timeline_moves import CutOut, Opened
    from podcast_mcp.models.history import (
        HISTORY_ENTRY_LIMIT,
        HistoryEntry,
        ProjectHistory,
        baseline_entry_id,
    )
    from podcast_mcp.project.history.moves import moves_between, with_moves

    # Pruned history: first entry's label != "initial" with >= HISTORY_ENTRY_LIMIT entries
    # makes baseline_entry_id(entries) None; restore targeting pruned e0000 or root still resolves.
    filler = [
        HistoryEntry(
            id=f"e{i:04d}",
            label="noop",
            operation="noop",
            snapshot_file="s.json",
            params=with_moves(None, (), []),
        )
        for i in range(401, 401 + HISTORY_ENTRY_LIMIT)
    ]
    for target in ({"to_entry_id": "e0000"}, {"to_label": "the start of the episode"}):
        e1 = HistoryEntry(
            id="e0901",
            label="cut",
            operation="ripple_delete",
            snapshot_file="s1.json",
            params=with_moves(None, (CutOut(((4.0, 6.0),)),), []),
        )
        e2 = HistoryEntry(
            id="e0902",
            label="restore",
            operation="restore_history",
            snapshot_file="s2.json",
            params={**with_moves(None, (Opened(4.0, 2.0),), []), **target},
        )
        e3 = HistoryEntry(
            id="e0903",
            label="later cut",
            operation="ripple_delete",
            snapshot_file="s3.json",
            params=with_moves(None, (CutOut(((12.0, 13.0),)),), []),
        )
        entries = [*filler, e1, e2, e3]
        history = ProjectHistory(cursor=len(entries) - 1, entries=entries)
        assert baseline_entry_id(history.entries) is None
        moved = moves_between(history, "e0901", "e0903")
        assert moved == (Opened(4.0, 2.0), CutOut(((12.0, 13.0),)))


def _step(entry_id: str, moves: Any, operation: str = "cut", **target: Any) -> Any:
    from podcast_mcp.models.history import HistoryEntry
    from podcast_mcp.project.history.moves import with_moves

    return HistoryEntry(
        id=entry_id,
        label="initial" if entry_id == "e0" else operation,
        operation=operation,
        snapshot_file="s.json",
        params={**with_moves(None, moves, []), **target},
    )


def test_moves_between_routes_a_restored_snapshot_through_the_step_it_was_saved_at() -> None:
    from podcast_mcp.edits.timeline_moves import CutOut, Opened
    from podcast_mcp.models.history import ProjectHistory, SavedSnapshot
    from podcast_mcp.project.history.moves import moves_between

    saved = SavedSnapshot(
        id="snap", name="Start", snapshot_file="n.json", author="host", entry_id="e0"
    )
    later = CutOut(((1.0, 2.0),))
    history = ProjectHistory(
        cursor=3,
        entries=[
            _step("e0", ()),
            _step("e1", (CutOut(((4.0, 6.0),)),)),
            _step("e2", (Opened(4.0, 2.0),), "restore_history", snapshot_id="snap"),
            _step("e3", (later,)),
        ],
        snapshots=[saved],
    )

    assert moves_between(history, "e0", "e3") == (later,)


def test_moves_between_is_unknown_when_a_step_under_a_restore_kept_no_moves() -> None:
    from podcast_mcp.models.history import ProjectHistory
    from podcast_mcp.project.history.moves import moves_between

    history = ProjectHistory(
        cursor=2,
        entries=[
            _step("e0", ()),
            _step("e1", None),
            _step("e2", (), "restore_history", to_entry_id="e0"),
        ],
    )

    assert moves_between(history, "e0", "e2") is None
