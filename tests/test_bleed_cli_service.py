"""Unit tests for the CLI-extracted bleed helpers in ``services.document.bleed_cli``."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.models import Clip, Track, TrackRole, load_project, save_project
from podcast_mcp.services.document import (
    bleed_cli,
    bleed_topology_for_project,
    debleed_for_project,
    diagnose_bleed_for_project,
    format_bleed_diagnosis_report,
    format_track_topology_report,
    set_clip_auto_reduction_for_project,
    set_track_debleed_for_project,
)
from podcast_mcp.util.coded_error import CodedValueError


def test_format_bleed_diagnosis_report_handles_empty_and_populated() -> None:
    empty_report: dict[str, Any] = {
        "window": {"start": 1.0, "end": 5.5},
        "pairs": [],
    }
    assert format_bleed_diagnosis_report(empty_report) == (
        "Bleed diagnosis [1.00s .. 5.50s] (timeline):\n  No dialogue track pairs to diagnose."
    )

    populated: dict[str, Any] = {
        "window": {"start": 0.0, "end": 12.0},
        "pairs": [
            {
                "victim_track_id": "t_host",
                "peer_track_id": "t_guest",
                "regime": "bleed",
                "lag_ms": 14.2,
                "ncc_before": 0.72,
                "ncc_after": 0.15,
                "reduction_db": 9.5,
                "residual_above_floor_db": 2.1,
                "room_floor_continuity_score": 0.94,
                "own_speech_preservation_score": 0.99,
                "causes": ["leakage"],
            },
            {
                "victim_track_id": "t_guest",
                "peer_track_id": "t_host",
                "regime": "quiet",
                "lag_ms": None,
                "ncc_before": 0.10,
                "ncc_after": 0.10,
                "reduction_db": None,
                "residual_above_floor_db": None,
                "room_floor_continuity_score": 1.0,
                "own_speech_preservation_score": 1.0,
                "causes": [],
            },
        ],
    }
    rendered = format_bleed_diagnosis_report(populated)
    assert "t_host <- t_guest: regime=bleed lag=14.2ms" in rendered
    assert "ncc=0.72->0.15 reduction=9.5dB residual=+2.1dB" in rendered
    assert "causes=leakage" in rendered
    assert "t_guest <- t_host: regime=quiet lag=n/a" in rendered
    assert "reduction=n/a residual=n/a" in rendered
    assert "causes=none" in rendered


def test_format_track_topology_report_handles_empty_clean_and_findings() -> None:
    no_pairs: dict[str, Any] = {
        "window": {"start": 0.0, "end": 10.0, "truncated": True},
        "pairs": [],
        "findings": [],
    }
    assert format_track_topology_report(no_pairs) == (
        "Track topology [0.00s .. 10.00s] (first part only):\n  No dialogue track pairs to check."
    )

    clean: dict[str, Any] = {
        "window": {"start": 2.0, "end": 8.0, "truncated": False},
        "pairs": [{"track_id": "a", "peer_id": "b", "kind": "separate", "peer_level_db": None}],
        "findings": [],
    }
    clean_text = format_track_topology_report(clean)
    assert "a vs b: separate" in clean_text
    assert "Nothing to fix: de-bleed handles these tracks on its own." in clean_text

    with_findings: dict[str, Any] = {
        "window": {"start": 0.0, "end": 6.0, "truncated": False},
        "pairs": [
            {"track_id": "a", "peer_id": "b", "kind": "combined_call", "peer_level_db": -1.5}
        ],
        "findings": [
            {
                "message": "Track a carries both voices.",
                "actions": [
                    {"label": "Keep a", "recommended": True},
                    {"label": "Ignore", "recommended": False},
                ],
                "preview": {"track_id": "a", "clips": [{"start": 1.0, "end": 3.5}]},
            }
        ],
    }
    rendered = format_track_topology_report(with_findings)
    assert "a vs b: combined_call peer at -1.5dB" in rendered
    assert "Track a carries both voices." in rendered
    assert "  - Keep a (recommended)" in rendered
    assert "  - Ignore" in rendered
    assert "  Listen: a at 1.0-3.5s" in rendered


def test_set_clip_auto_reduction_for_project_validates_and_submits(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = load_project(minimal_project)
    project.tracks = [Track(id="t1", label="Host", role=TrackRole.DIALOGUE)]
    project.clips = [
        Clip(
            id="clip_1",
            track_id="t1",
            source="raw/t1.wav",
            source_start=0.0,
            source_end=5.0,
            timeline_start=0.0,
            auto_reduction=True,
        )
    ]
    save_project(project, minimal_project)

    with pytest.raises(CodedValueError) as missing_err:
        set_clip_auto_reduction_for_project(minimal_project, clip_id="nope", enabled=False)
    assert missing_err.value.code == "clip_not_found"

    captured: dict[str, Any] = {}

    def _fake_submit(
        project_path: Path, command_type: str, payload: dict[str, Any], *, client_id: str
    ) -> dict[str, Any]:
        captured["project_path"] = project_path
        captured["command_type"] = command_type
        captured["payload"] = payload
        captured["client_id"] = client_id
        return {"clip_id": payload["clip_id"], "auto_reduction": payload["auto_reduction"]}

    monkeypatch.setattr(bleed_cli, "submit_host_command_result", _fake_submit)
    result = set_clip_auto_reduction_for_project(minimal_project, clip_id="clip_1", enabled=False)
    assert result == {"clip_id": "clip_1", "auto_reduction": False}
    assert captured == {
        "project_path": minimal_project,
        "command_type": "SetClipAutoReduction",
        "payload": {
            "clip_id": "clip_1",
            "auto_reduction": False,
            "expected": {"auto_reduction": True},
        },
        "client_id": "cli",
    }


def test_debleed_and_track_debleed_branch_on_agent_held(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = SimpleNamespace(flag=False)
    monkeypatch.setattr(bleed_cli, "agent_is_held", lambda _proj: held.flag)
    monkeypatch.setattr(
        bleed_cli,
        "submit_debleed",
        lambda _ws, *, force: {"mode": "held", "force": force},
    )
    monkeypatch.setattr(
        bleed_cli,
        "submit_track_debleed",
        lambda _ws, *, track_id, speaker, enabled: {
            "mode": "held",
            "track_id": track_id,
            "speaker": speaker,
            "enabled": enabled,
        },
    )
    monkeypatch.setattr(
        bleed_cli,
        "run_audio_edit",
        lambda _ws, op, params, *, lock_timeout, progress=None: {
            "mode": "direct",
            "op": op,
            "params": params,
            "has_progress": progress is not None,
            "lock_timeout": lock_timeout,
        },
    )

    assert debleed_for_project(minimal_project, force=True, progress=object())["mode"] == "direct"
    assert (
        set_track_debleed_for_project(minimal_project, track_id="t1", speaker=None, enabled=False)[
            "mode"
        ]
        == "direct"
    )

    held.flag = True
    assert debleed_for_project(minimal_project, force=False) == {"mode": "held", "force": False}
    assert set_track_debleed_for_project(
        minimal_project, track_id="t1", speaker="Ana", enabled=True
    ) == {"mode": "held", "track_id": "t1", "speaker": "Ana", "enabled": True}


def test_diagnose_and_topology_cli_adapters_delegate_cleanly(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample_diag = {"window": {"start": 0.0, "end": 4.0}, "pairs": []}
    sample_topo = {
        "window": {"start": 0.0, "end": 4.0, "truncated": False},
        "pairs": [],
        "findings": [],
    }

    class _FakeDiag:
        def __init__(self, _ws: Any) -> None:
            pass

        def diagnose(self, **_kwargs: Any) -> Any:
            return SimpleNamespace(report=sample_diag)

    class _FakeTopo:
        def __init__(self, _ws: Any) -> None:
            pass

        def report(self, **_kwargs: Any) -> dict[str, Any]:
            return sample_topo

    monkeypatch.setattr(bleed_cli, "BleedDiagnoseService", _FakeDiag)
    monkeypatch.setattr(bleed_cli, "TrackTopologyService", _FakeTopo)

    assert diagnose_bleed_for_project(minimal_project) == sample_diag
    assert bleed_topology_for_project(minimal_project) == sample_topo

    runner = CliRunner()
    res_diag = runner.invoke(app, ["bleed", "diagnose", str(minimal_project), "--json"])
    assert res_diag.exit_code == 0, res_diag.output
    assert json.loads(res_diag.output) == sample_diag

    res_topo = runner.invoke(app, ["bleed", "topology", str(minimal_project)])
    assert res_topo.exit_code == 0, res_topo.output
    assert "Track topology [0.00s .. 4.00s]:" in res_topo.output

    res_diag_text = runner.invoke(app, ["bleed", "diagnose", str(minimal_project)])
    assert res_diag_text.exit_code == 0, res_diag_text.output
    assert "No dialogue track pairs to diagnose." in res_diag_text.output

    monkeypatch.setattr(bleed_cli, "agent_is_held", lambda _proj: True)
    monkeypatch.setattr(
        bleed_cli,
        "submit_debleed",
        lambda _ws, *, force: {"held": True, "force": force},
    )
    monkeypatch.setattr(
        bleed_cli,
        "submit_track_debleed",
        lambda _ws, *, track_id, speaker, enabled: {
            "held": True,
            "track_id": track_id,
            "speaker": speaker,
            "enabled": enabled,
        },
    )
    res_debleed = runner.invoke(
        app, ["edit", "debleed", "--project", str(minimal_project), "--force"]
    )
    assert res_debleed.exit_code == 0, res_debleed.output
    assert json.loads(res_debleed.output) == {"held": True, "force": True}

    res_set_debleed = runner.invoke(
        app,
        ["edit", "set-debleed", "--project", str(minimal_project), "--track", "t1", "--disabled"],
    )
    assert res_set_debleed.exit_code == 0, res_set_debleed.output
    assert json.loads(res_set_debleed.output) == {
        "held": True,
        "track_id": "t1",
        "speaker": None,
        "enabled": False,
    }
