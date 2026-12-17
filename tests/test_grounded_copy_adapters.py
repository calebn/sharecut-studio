"""CLI and MCP adapter tests for grounded show notes and clip copy (#4459)."""

from __future__ import annotations

import json
from pathlib import Path

from tests.test_grounded_copy_service import _make_episode
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.mcp.tools.feed import (
    decide_grounded_copy_tool,
    feed_read,
    list_grounded_copy_tool,
    propose_grounded_copy_tool,
)

runner = CliRunner()


def test_mcp_tools_propose_list_and_decide_grounded_copy(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    proj = str(ws.project.workspace_path())

    initial = json.loads(list_grounded_copy_tool(proj))
    assert len(initial["link_callouts_detected"]) == 1
    assert len(initial["approved_clips"]) == 1
    assert initial["show_notes"] == []

    proposed = json.loads(
        propose_grounded_copy_tool(
            proj,
            show_notes=[
                {
                    "at_sec": 4.0,
                    "text": "Tested 3 studio microphones and cut noise by 40%.",
                }
            ],
            clip_copy=[
                {
                    "clip_id": "clip_approved",
                    "title": "3 studio microphones cut noise 40%",
                    "post": "Maya tested 3 studio microphones and cut background noise by 40%.",
                }
            ],
        )
    )
    assert proposed["ungrounded_count"] == 0
    note_ids = [n["id"] for n in proposed["proposed_show_notes"]]
    clip_id = proposed["proposed_clip_copy"][0]["id"]
    assert len(note_ids) == 2  # 1 supplied + 1 auto-detected link callout

    decided = json.loads(decide_grounded_copy_tool(proj, accept_ids=[*note_ids, clip_id]))
    assert set(decided["accepted_ids"]) == {*note_ids, clip_id}

    notes_html = feed_read(proj, "notes_html")
    assert "Highlights" in notes_html
    assert "Links mentioned" in notes_html


def test_cli_feed_copy_workflow(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    proj = str(ws.project.workspace_path())

    payload_file = tmp_path / "draft.json"
    payload_file.write_text(
        json.dumps(
            {
                "show_notes": [
                    {"at_sec": 4.0, "text": "Maya tested 3 studio microphones and cut noise 40%."}
                ]
            }
        ),
        encoding="utf-8",
    )

    res_propose = runner.invoke(
        app,
        ["feed", "copy", "propose", "-p", proj, "--from-file", str(payload_file)],
    )
    assert res_propose.exit_code == 0, res_propose.output
    data = json.loads(res_propose.output)
    ids = [n["id"] for n in data["proposed_show_notes"]]
    assert len(ids) == 2

    res_list = runner.invoke(app, ["feed", "copy", "list", "-p", proj, "--status", "pending"])
    assert res_list.exit_code == 0, res_list.output
    assert len(json.loads(res_list.output)["show_notes"]) == 2

    res_check = runner.invoke(app, ["feed", "copy", "check", "-p", proj, "--id", ids[0]])
    assert res_check.exit_code == 0, res_check.output
    assert json.loads(res_check.output)["ungrounded_count"] == 0

    res_accept = runner.invoke(app, ["feed", "copy", "accept", "-p", proj, ids[0]])
    assert res_accept.exit_code == 0, res_accept.output
    assert ids[0] in json.loads(res_accept.output)["accepted_ids"]

    res_reject = runner.invoke(app, ["feed", "copy", "reject", "-p", proj, ids[1]])
    assert res_reject.exit_code == 0, res_reject.output
    assert ids[1] in json.loads(res_reject.output)["rejected_ids"]


def test_cli_feed_copy_propose_from_file_errors_are_clean_coded_errors(tmp_path: Path) -> None:
    ws = _make_episode(tmp_path)
    proj = str(ws.project.workspace_path())

    missing = runner.invoke(
        app,
        ["feed", "copy", "propose", "-p", proj, "--from-file", str(tmp_path / "missing.json")],
    )
    assert missing.exit_code == 1
    assert "Traceback" not in missing.output
    assert "invalid_input_file" in missing.output

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    res_bad = runner.invoke(
        app, ["feed", "copy", "propose", "-p", proj, "--from-file", str(bad_json)]
    )
    assert res_bad.exit_code == 1
    assert "Traceback" not in res_bad.output
    assert "invalid_input_file" in res_bad.output

    bad_shape = tmp_path / "bad_shape.json"
    bad_shape.write_text(json.dumps({"show_notes": "not-a-list"}), encoding="utf-8")
    res_shape = runner.invoke(
        app, ["feed", "copy", "propose", "-p", proj, "--from-file", str(bad_shape)]
    )
    assert res_shape.exit_code == 1
    assert "Traceback" not in res_shape.output
    assert "invalid_input_file" in res_shape.output
