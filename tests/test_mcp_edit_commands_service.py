"""Focused unit tests for edit tool orchestration moved out of mcp/tools/edits.py (#7055)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.models import (
    Clip,
    EditDecision,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService, ReviewTriageService
from podcast_mcp.services.document_sync import (
    edit_commands,
    submit_apply_auto_edits,
    submit_propose_tighten,
    submit_range_cut_proposal,
    submit_reject_edits,
    submit_time_range_cut,
    submit_update_pending_edit,
    submit_utterance_cut,
    submit_words_cut,
)
from podcast_mcp.util.coded_error import CodedValueError


def _seed_dialogue_project(minimal_project: Path, tmp_path: Path) -> Path:
    wav = tmp_path / "host.wav"
    wav.write_bytes(b"RIFF")
    project = load_project(minimal_project)
    project.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path=str(wav), duration_sec=6.0),
        ),
        Track(
            id="music",
            label="Music",
            role=TrackRole.MUSIC,
            media=MediaAsset(path=str(wav), duration_sec=6.0),
        ),
    ]
    project.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=6.0,
            timeline_start=0.0,
        )
    ]
    save_project(project, minimal_project)
    return minimal_project


def test_submit_range_cut_proposal_defaults_to_dialogue_tracks(
    minimal_project: Path, tmp_path: Path
) -> None:
    path = _seed_dialogue_project(minimal_project, tmp_path)
    out = submit_range_cut_proposal(path, 1.0, 2.0, "range-cut-1", mode="ripple")
    assert out["proposed"] is True
    assert out["action_ids"] == ["range-cut-1"]
    saved: EpisodeProject = load_project(path)
    assert len(saved.edit_decisions) == 1
    assert saved.edit_decisions[0].exact_range is not None
    assert saved.edit_decisions[0].exact_range.track_ids == ["host"]


def test_submit_propose_tighten_attaches_audit_and_handles_audit_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    project_path = tmp_path / "episode.podcast"

    def fake_submit(
        path: str | Path,
        command_type: Any,
        payload: Any = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        assert Path(path) == project_path
        assert command_type == "ProposeTighten"
        assert payload == {"edit_mode": "mute", "intensity": "light"}
        return {
            "operation": "propose_edits",
            "edits": [{"id": "e1"}, {"id": "e2"}],
            "skip_counts": {},
            "summary": "2 proposed",
        }

    monkeypatch.setattr(edit_commands, "submit_host_command_result", fake_submit)
    monkeypatch.setattr(edit_commands.ProjectWorkspace, "open", lambda _p: object())
    monkeypatch.setattr(
        EditService,
        "check_proposed",
        lambda _self, ids: ({"e1": "unsure_word"} if ids == ["e1", "e2"] else {}, True),
    )

    checked_out = submit_propose_tighten(project_path, edit_mode="mute", intensity="light")
    assert checked_out["edits"] == [
        {"id": "e1", "audio_check": {"status": "held", "reason": "unsure_word"}},
        {"id": "e2", "audio_check": {"status": "clean"}},
    ]

    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(
        EditService,
        "check_proposed",
        lambda _self, _ids: (_ for _ in ()).throw(RuntimeError("unreadable audio")),
    )
    fallback_out = submit_propose_tighten(project_path, edit_mode="mute", intensity="light")
    assert fallback_out["edits"] == [{"id": "e1"}, {"id": "e2"}]
    assert any("Advisory edit audit failed" in rec.message for rec in caplog.records)


def test_edit_command_wire_envelopes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[tuple[str, dict[str, Any], str | None]] = []

    def fake_submit(
        _path: str | Path,
        command_type: str,
        payload: dict[str, Any] | None = None,
        *,
        client_id: str | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        seen.append((command_type, payload or {}, client_id))
        if command_type == "StageTimeRangeCut":
            return {"status": "pending_host_approval", "edit_ids": ["ed-1"]}
        if command_type in ("StageUtteranceCut", "StageWordsCut"):
            return {
                "status": "pending_host_approval",
                "edit_ids": ["ed-1"],
                "text": "so there",
            }
        if command_type == "RejectEdits":
            return {"count": 2, "unknown_ids": []}
        if command_type == "UpdatePendingEdit":
            return {"edit": {"id": "ed-1", "start": 0.5, "end": 1.2}}
        if command_type == "ApplyAutoEdits":
            return {"operation": "apply_auto_edits", "applied_count": 3}
        raise AssertionError(f"Unexpected command {command_type}")

    monkeypatch.setattr(edit_commands, "submit_host_command_result", fake_submit)
    p = tmp_path / "episode.podcast"

    assert submit_time_range_cut(p, "host", 1.0, 2.0, reason="nl", use_inaudible_opt=False) == {
        "track_id": "host",
        "start": 1.0,
        "end": 2.0,
        "status": "pending_host_approval",
        "edit_ids": ["ed-1"],
    }
    assert submit_utterance_cut(p, 4, use_inaudible_opt=True) == {
        "operation": "cut_utterance",
        "utterance_index": 4,
        "text": "so there",
        "use_inaudible_opt": True,
        "status": "pending_host_approval",
        "edit_ids": ["ed-1"],
    }
    assert submit_words_cut(p, "host", 1, 3, source_id="s1") == {
        "operation": "cut_words",
        "track_id": "host",
        "source_id": "s1",
        "start_word_index": 1,
        "end_word_index": 3,
        "text": "so there",
        "use_inaudible_opt": None,
        "status": "pending_host_approval",
        "edit_ids": ["ed-1"],
    }
    assert submit_reject_edits(p, ["e1", "e2"]) == {
        "operation": "reject_edits",
        "rejected_count": 2,
        "rejected_ids": ["e1", "e2"],
        "unknown_ids": [],
    }
    expected = {
        "track_id": "host",
        "type": "remove",
        "timebase": "source",
        "start": 0.2,
        "end": 0.4,
    }
    assert submit_update_pending_edit(p, "ed-1", 0.5, 1.2, expected, snap=False) == {
        "operation": "update_pending_edit",
        "edit": {"id": "ed-1", "start": 0.5, "end": 1.2},
    }
    assert seen[-1] == (
        "UpdatePendingEdit",
        {
            "id": "ed-1",
            "start": 0.5,
            "end": 1.2,
            "expected": expected,
            "snap": False,
            "override_audio_checks": False,
        },
        "mcp:host",
    )
    assert submit_apply_auto_edits(p) == {
        "operation": "apply_auto_edits",
        "applied_count": 3,
    }


def test_review_triage_resolve_item_validates_source_string(
    minimal_project: Path,
) -> None:
    ws = ProjectWorkspace.open(minimal_project)
    ws.project.edit_decisions.append(
        EditDecision(id="e1", track_id="host", start=0.1, end=0.3, reason="filler:um")
    )
    save_project(ws.project, minimal_project)

    with pytest.raises(CodedValueError) as exc_info:
        ReviewTriageService(ws).resolve_item("edit:e1", "dismiss", "bogus", source="guest")
    assert exc_info.value.code == "invalid_arguments"
