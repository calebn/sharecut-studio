"""A provisional receipt refuses a finished cut: nothing is published and the edit stays."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.edits import cut_effects
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.cut_mutes import apply_lower
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.cut_prefix import apply_prefix_edits
from podcast_mcp.edits.cut_ranges import apply_ranges
from podcast_mcp.edits.cut_trim import TimelineCut, apply_timeline_cut
from podcast_mcp.edits.range_target import range_geometry, range_media_seal
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
from podcast_mcp.models import EditDecisionType, EditMode
from podcast_mcp.models.editorial import CutIntent, ExactRangeTarget, RangeInterval
from test_cut_copy_write_scope import _edit, build, digest


def _refuse_receipts(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(before, candidate, edits=(), **kwargs):
        ids = [edit.id for edit in edits] or sorted(kwargs.get("operation_ids", ()))
        return [CutScopeHold(edit_id, (), "operation_scope") for edit_id in ids]

    monkeypatch.setattr(cut_effects, "complete_effect_receipts", refuse)


def _mute(name: str, start: float, end: float, reason: str = "nl:range"):
    return _edit(name, start, end, reason=reason).model_copy(update={"type": EditDecisionType.MUTE})


def test_a_refused_timeline_cut_leaves_the_project(tmp_path: Path, monkeypatch) -> None:
    ws = build(tmp_path)
    before = digest(ws.project)
    _refuse_receipts(monkeypatch)

    with pytest.raises(ScopeChangedAtApproval):
        apply_timeline_cut(
            ws.project,
            TimelineCut(RippleRemoval.of([TrackExtent("host", 3.8, 4.2)]), EditMode.RIPPLE),
            application_intent=CutIntent.PROGRAMMATIC,
            params={},
            defaults=ws.effective_config(),
        )

    assert digest(ws.project) == before


@pytest.mark.parametrize("kind", [EditDecisionType.REMOVE, EditDecisionType.MUTE])
def test_a_refused_exact_range_leaves_the_project(tmp_path: Path, monkeypatch, kind) -> None:
    ws = build(tmp_path)
    spans = [RangeInterval(start=13.8, end=14.2)]
    edit = _edit("range", 13.8, 14.2).model_copy(
        update={
            "type": kind,
            "timebase": "timeline",
            "exact_range": ExactRangeTarget(
                intervals=spans,
                track_ids=["host"],
                clips=range_geometry(ws.project, spans, ["host"]),
                media_seals={"host": range_media_seal(ws.project, "host")},
            ),
        }
    )
    before = digest(ws.project)
    _refuse_receipts(monkeypatch)

    with pytest.raises(ScopeChangedAtApproval):
        apply_ranges(ws.project, [edit], defaults=ws.effective_config())

    assert digest(ws.project) == before


def test_a_refused_mute_stays_pending_on_approval(tmp_path: Path, monkeypatch) -> None:
    ws = build(tmp_path)
    ws.project.edit_decisions = [_mute("quiet", 13.8, 14.2)]
    _refuse_receipts(monkeypatch)
    held: list = []

    count = approve_edits(ws.project, ["quiet"], defaults=ws.effective_config(), held_out=held)

    assert count == 0
    assert [h.edit_id for h in held] == ["quiet"]
    assert [e.id for e in ws.project.edit_decisions] == ["quiet"]
    assert not any(c.mute_regions for c in ws.project.clips if c.id == "host0")


def test_a_refused_automatic_mute_stays_pending(tmp_path: Path, monkeypatch) -> None:
    ws = build(tmp_path)
    ws.project.edit_decisions = [_mute("quiet", 13.8, 14.2, reason="filler:um")]
    _refuse_receipts(monkeypatch)

    count = apply_prefix_edits(
        ws.project, "filler:", config_key="tighten", defaults=ws.effective_config()
    )

    assert count == 0
    assert [e.id for e in ws.project.edit_decisions] == ["quiet"]
    assert not any(c.mute_regions for c in ws.project.clips if c.id == "host0")


def test_a_refused_lower_reports_false_and_leaves_the_project(tmp_path: Path, monkeypatch) -> None:
    ws = build(tmp_path)
    before = digest(ws.project)
    _refuse_receipts(monkeypatch)

    lowered = apply_lower(ws.project, _edit("low", 3.8, 4.2), defaults=ws.effective_config())

    assert lowered is False
    assert digest(ws.project) == before
