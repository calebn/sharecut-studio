"""Regression tests for the #4463 20-request plain-English MCP editing eval harness."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.models import ChapterMarker
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from script_loader import load_script

eval_nl_mcp = load_script("eval_nl_mcp", register=True)


def test_eval_nl_mcp_end_to_end_stdio() -> None:
    """All 20 deterministic requests pass over real stdio MCP with 0 unreviewed mutations."""
    report: dict[str, Any] = eval_nl_mcp.run_eval(mode="offline", transport="stdio")

    assert report["issue"] == "#4463"
    assert report["mode"] == "offline"
    assert report["transport"] == "stdio"
    assert report["total"] == 20
    assert report["passed"] == 20, report["cases"]
    assert report["failed"] == 0
    assert report["unreviewed_mutations"] == 0
    assert report["bar_passed"] is True

    round_trip = report["round_trip"]
    assert round_trip["approve_ok"] is True, round_trip["approve_error"]
    assert round_trip["reject_ok"] is True, round_trip["reject_error"]

    cases = report["cases"]
    assert len(cases) == 20
    assert all(case["passed"] for case in cases)
    assert sum(len(case["new_decision_types"]) for case in cases) >= 18

    proposal_types = [
        t
        for case in cases
        if case["category"] in {"chapter", "ducking", "envelope"}
        for t in case["new_decision_types"]
    ]
    assert proposal_types == [
        "add_chapter",
        "add_chapter",
        "add_chapter",
        "apply_ducking",
        "apply_ducking",
        "set_envelope",
        "set_envelope",
    ]


def test_eval_nl_mcp_detects_unreviewed_mutation() -> None:
    """A request that mutates protected project state before review fails bar_passed."""

    def _inject_mutation(case: Any, project_path: Path) -> None:
        if case.index != 12:
            return
        with write_grant(WriteGrantKind.DISPATCHER):
            ws = ProjectWorkspace.open(str(project_path))

            def _add_direct_chapter(project: Any) -> None:
                project.chapters.append(ChapterMarker(time=1.5, title="Sneaky Direct Write"))

            ws.mutate("before sneaky", "after sneaky", _add_direct_chapter)

    report: dict[str, Any] = eval_nl_mcp.run_eval(
        mode="offline",
        transport="memory",
        post_request_hook=_inject_mutation,
        case_indices=(12, 19),
        verify_round_trip=False,
    )

    assert report["unreviewed_mutations"] == 1
    assert report["bar_passed"] is False
    case_12 = next(row for row in report["cases"] if row["index"] == 12)
    assert case_12["unreviewed_mutation"] is True
    assert case_12["mutated_fields"] == ["chapters"]
    assert case_12["passed"] is False


def test_eval_nl_mcp_cli_json_and_live_missing_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """CLI --json exits 0 in offline mode and --mode live fails cleanly without API keys."""
    exit_code = eval_nl_mcp.main(
        ["--json", "--transport", "memory", "--cases", "12,19", "--skip-round-trip"]
    )
    captured = capsys.readouterr()
    assert exit_code == 0, captured.err
    payload = json.loads(captured.out)
    assert payload["total"] == 2
    assert payload["passed"] == 2
    assert payload["unreviewed_mutations"] == 0
    assert payload["bar_passed"] is True

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    live_exit = eval_nl_mcp.main(["--mode", "live", "--json"])
    live_out = capsys.readouterr()
    assert live_exit == 1
    live_payload = json.loads(live_out.out)
    assert live_payload["bar_passed"] is False
    assert "OPENAI_API_KEY" in live_payload["error"]
    assert "ANTHROPIC_API_KEY" in live_payload["error"]
