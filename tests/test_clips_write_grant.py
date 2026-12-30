"""Social clip MCP tools and ClipService.export route through DocumentSyncService / submit_system (#3115)."""

from __future__ import annotations

import ast
import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from mcp.client import Client
from mcp.server import MCPServer
from typer.testing import CliRunner

from actors import HOST_PERSON
from podcast_mcp.cli.main import app
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import clips as clip_tools
from podcast_mcp.models import (
    CombinedTranscript,
    CombinedUtterance,
    MediaAsset,
    SocialClipCandidate,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import acting_as
from podcast_mcp.project.store import (
    WriteGrantKind,
    reset_write_counts_for_tests,
    write_counts,
    write_grant,
    write_guard_mode,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document import ClipService, HistoryService
from podcast_mcp.services.document_sync import SYSTEM_MUTATION, DocumentSyncService
from podcast_mcp.services.document_sync.capabilities import (
    EDIT_COMMANDS,
    HOST_ONLY_DOCUMENT_COMMANDS,
    authorize_document_command,
)
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.document_sync.service import document_db_path
from podcast_mcp.util.coded_error import CodedValueError

pytestmark = pytest.mark.usefixtures("mcp_acts_as_host")

CLIPS_TOOLS_PATH = Path(__file__).resolve().parents[1] / "src/podcast_mcp/mcp/tools/clips.py"


def _registered_tools(registrar: Any) -> dict[str, Any]:
    server = MCPServer("check")
    registrar(server)
    return {tool.name: tool.fn for tool in server._tool_manager.list_tools()}


def _journal_rows(project_path: str | Path) -> list[dict[str, Any]]:
    return DocumentSyncService.open(project_path).store.commands_after(0)


@pytest.fixture
def seeded_clip_project(tmp_path: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    # The tests fake the cut, so there is no sound to declick.
    monkeypatch.setattr(
        FFmpegEngine, "fade_edges", lambda _self, cut, out, _sec: shutil.copyfile(cut, out)
    )
    with write_grant(WriteGrantKind.DISPATCHER):
        path = mcp_server.episode_create(str(tmp_path / "ws"))
    project = load_project(Path(path))
    raw = project.workspace_path() / "raw" / "host.wav"
    raw.parent.mkdir(parents=True, exist_ok=True)
    raw.write_bytes(sample_wav.read_bytes())
    project.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=300.0),
        )
    )
    project.timeline.duration_sec = 300.0
    project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=20.0,
                text="What if we tried this approach today?",
            ),
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=80.0,
                end=100.0,
                text="Why does this work? Here is the secret in 3 steps.",
            ),
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=160.0,
                end=180.0,
                text="Is this the mistake nobody talks about?",
            ),
        ]
    )
    save_project(project, Path(path))
    reset_write_counts_for_tests()
    return path


def test_the_guard_is_strict_here() -> None:
    assert write_guard_mode() == "strict"


def test_no_clip_tool_uses_notify_after_mutation() -> None:
    source = CLIPS_TOOLS_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    mutating_sets = [
        {elt.id for elt in node.value.elts if isinstance(elt, ast.Name)}
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "mutating" for t in node.targets)
        and isinstance(node.value, ast.Set)
    ]
    assert mutating_sets == []
    assert "notify_after_mutation" not in source

    tools = _registered_tools(clip_tools.register)
    assert len(tools) == 6
    wrapped = {name for name, fn in tools.items() if hasattr(fn, "__wrapped__")}
    assert wrapped == set()
    assert importlib.util.find_spec("podcast_mcp.mcp.tools.agent_notify") is None


@pytest.mark.asyncio
async def test_propose_approve_reject_and_export_mcp_tools_use_dispatcher_and_audit(
    seeded_clip_project: str,
) -> None:
    async with Client(mcp_server.mcp) as client:
        proposed_res = await client.call_tool(
            "propose_social_clips_tool",
            {"project_path": seeded_clip_project, "platform": "tiktok", "max_clips": 3},
        )
        assert not proposed_res.is_error, proposed_res.content
        assert write_counts() == {WriteGrantKind.DISPATCHER.value: 1}
        proposed = json.loads(proposed_res.content[0].text)
        assert len(proposed) == 3
        first_id, second_id, third_id = [c["id"] for c in proposed]

        reset_write_counts_for_tests()
        approved_res = await client.call_tool(
            "approve_social_clips_tool",
            {"project_path": seeded_clip_project, "ids": [first_id, second_id]},
        )
        assert not approved_res.is_error, approved_res.content
        assert approved_res.content[0].text == "Approved 2 clip(s)"
        assert write_counts() == {WriteGrantKind.DISPATCHER.value: 1}

        reset_write_counts_for_tests()
        rejected_res = await client.call_tool(
            "reject_social_clips_tool",
            {"project_path": seeded_clip_project, "ids": [third_id]},
        )
        assert not rejected_res.is_error, rejected_res.content
        assert rejected_res.content[0].text == "Rejected 1 clip(s)"
        assert write_counts() == {WriteGrantKind.DISPATCHER.value: 1}

        reset_write_counts_for_tests()
        history_before_export = len(load_project(Path(seeded_clip_project)).history.entries)
        with patch(
            "podcast_mcp.clips.social.FFmpegEngine.extract_segment",
            side_effect=lambda src, dst, start, end: dst.write_bytes(b"RIFF") or dst,
        ):
            exported_res = await client.call_tool(
                "export_social_clips_tool",
                {"project_path": seeded_clip_project, "ids": [first_id]},
            )
        assert not exported_res.is_error, exported_res.content
        assert write_counts() == {WriteGrantKind.DISPATCHER.value: 2}  # the mix, then the clip
        exported = json.loads(exported_res.content[0].text)
        assert len(exported) == 1
        assert exported[0]["id"] == first_id
        assert Path(exported[0]["wav"]).is_file()
        assert Path(exported[0]["json"]).is_file()

    rows = _journal_rows(seeded_clip_project)
    assert [row["type"] for row in rows] == [
        "ProposeSocialClips",
        "ApproveSocialClips",
        "RejectSocialClips",
        SYSTEM_MUTATION,
        SYSTEM_MUTATION,
    ]
    assert rows[3]["payload"]["label"] == "master mix"
    for row in rows[:3]:
        assert row["client_id"] == "mcp-agent"
        assert row["role"] == "agent"
        assert row["audit"]["actor_kind"] == "host_agent"
        assert row["audit"]["outcome"] == "applied"
    export_row = rows[4]
    assert export_row["client_id"] == "system:clips"
    assert export_row["role"] == "agent"
    assert export_row["payload"] == {"label": "export social clips", "projection": "full"}
    assert export_row["audit"]["actor_kind"] == "system"
    assert export_row["audit"]["outcome"] == "applied"
    assert export_row["audit"]["file_before"] != export_row["audit"]["file_after"]

    saved = load_project(Path(seeded_clip_project))
    assert [c.id for c in saved.social_clip_candidates] == [first_id, second_id]
    assert saved.social_clip_candidates[0].exported_path is not None
    assert saved.social_clip_candidates[1].exported_path is None
    assert len(saved.history.entries) == history_before_export


def test_named_cli_proposes_and_approves_social_clips(seeded_clip_project: str) -> None:
    runner = CliRunner()

    def invoke(*args: str):
        result = runner.invoke(app, ["clips", *args, "--project", seeded_clip_project])
        assert result.exit_code == 0, result.output
        return result

    history_before = len(load_project(Path(seeded_clip_project)).history.entries)
    proposed = invoke("propose", "--platform", "tiktok", "--max", "2")
    assert proposed.stdout == "Proposed 2 social clip(s).\n"
    saved = load_project(Path(seeded_clip_project))
    ids = [c.id for c in saved.social_clip_candidates]
    assert len(ids) == 2
    assert all(not c.approved and c.review_required for c in saved.social_clip_candidates)
    history_after_propose = len(saved.history.entries)
    assert [entry.label for entry in saved.history.entries[history_before:]] == [
        "before propose social clips",
        "after propose social clips",
    ]

    approved = invoke("approve", "--ids", f" {ids[0]}, ,{ids[1]} ")
    assert approved.stdout == "Approved 2 clip(s).\n"
    for command in ("approve", "export"):
        typo = runner.invoke(
            app, ["clips", command, "--ids", f"{ids[0]},nope", "--project", seeded_clip_project]
        )
        assert (typo.exit_code, typo.stderr) == (1, "No clip has the id nope.\n")
    saved = load_project(Path(seeded_clip_project))
    assert [c.id for c in saved.social_clip_candidates] == ids
    assert all(c.approved and not c.review_required for c in saved.social_clip_candidates)
    assert len(saved.history.entries) == history_after_propose + 1
    listed = json.loads(invoke("list", "--approved").stdout)
    assert [row["id"] for row in listed] == ids
    assert "Social clip" in invoke("report").stdout

    rerun = invoke("propose", "--max", "0")
    assert rerun.stdout == "Proposed 1 social clip(s).\n"
    saved = load_project(Path(seeded_clip_project))
    assert [c.id for c in saved.social_clip_candidates[:2]] == ids
    assert all(c.approved for c in saved.social_clip_candidates[:2])
    assert not saved.social_clip_candidates[2].approved

    rows = _journal_rows(seeded_clip_project)
    assert [row["type"] for row in rows] == [
        "ProposeSocialClips",
        "ApproveSocialClips",
        "ProposeSocialClips",
    ]
    assert all(row["role"] == "cli" for row in rows)
    assert all(row["audit"]["actor_kind"] == "host_person" for row in rows)
    assert rows[0]["payload"]["platform"] == "tiktok"
    assert rows[0]["payload"]["max_clips"] == 2
    assert rows[1]["payload"]["ids"] == ids
    assert rows[2]["payload"]["max_clips"] is None

    before = Path(seeded_clip_project).read_bytes()
    rejected = runner.invoke(
        app, ["clips", "propose", "--project", seeded_clip_project, "--max", "-1"]
    )
    assert rejected.exit_code != 0
    assert Path(seeded_clip_project).read_bytes() == before
    assert _journal_rows(seeded_clip_project) == rows


def test_approve_and_reject_social_clips_tools_preserve_single_undo_step_batch_behavior(
    seeded_clip_project: str,
) -> None:
    proposed = json.loads(mcp_server.propose_social_clips_tool(seeded_clip_project, max_clips=3))
    ids = [c["id"] for c in proposed]
    assert len(ids) == 3

    history_before = len(load_project(Path(seeded_clip_project)).history.entries)
    assert (
        mcp_server.approve_social_clips_tool(seeded_clip_project, ids[:2]) == "Approved 2 clip(s)"
    )
    after_approve = load_project(Path(seeded_clip_project))
    assert len(after_approve.history.entries) == history_before + 1
    assert [c.approved for c in after_approve.social_clip_candidates] == [True, True, False]

    ws = ProjectWorkspace.open(seeded_clip_project)
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()
    ws.reload()
    assert [c.approved for c in ws.project.social_clip_candidates] == [False, False, False]

    cursor_after_undo = ws.project.history.cursor
    assert mcp_server.reject_social_clips_tool(seeded_clip_project, ids[:2]) == "Rejected 2 clip(s)"
    after_reject = load_project(Path(seeded_clip_project))
    assert after_reject.history.cursor == cursor_after_undo + 1
    assert len(after_reject.history.entries) == cursor_after_undo + 2
    assert [c.id for c in after_reject.social_clip_candidates] == [ids[2]]

    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()
    ws.reload()
    assert [c.id for c in ws.project.social_clip_candidates] == ids


def test_propose_empty_and_batch_empty_lists_keep_return_shapes(seeded_clip_project: str) -> None:
    assert mcp_server.approve_social_clips_tool(seeded_clip_project, []) == "Approved 0 clip(s)"
    assert mcp_server.reject_social_clips_tool(seeded_clip_project, []) == "Rejected 0 clip(s)"

    # Exhaust proposals by approving all of them, then re-propose with no new spans left.
    first = json.loads(mcp_server.propose_social_clips_tool(seeded_clip_project))
    assert first
    mcp_server.approve_social_clips_tool(seeded_clip_project, [c["id"] for c in first])
    reset_write_counts_for_tests()
    empty_rerun = json.loads(mcp_server.propose_social_clips_tool(seeded_clip_project))
    assert empty_rerun == []
    assert write_counts() == {WriteGrantKind.DISPATCHER.value: 1}


def test_export_social_clips_failure_leaves_no_write_or_journal_row(tmp_path: Path) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        path = mcp_server.episode_create(str(tmp_path / "empty_ws"))
    project = load_project(Path(path))
    project.social_clip_candidates = [
        SocialClipCandidate(id="c1", track_id="host", start=0.0, end=2.0, approved=True)
    ]
    save_project(project, Path(path))
    reset_write_counts_for_tests()
    with pytest.raises(CodedValueError, match="no audible track to mix"):
        mcp_server.export_social_clips_tool(path)
    assert write_counts() == {}
    assert _journal_rows(path) == []


def test_export_social_clips_noop_commits_no_write_journal_or_empty_db(
    seeded_clip_project: str,
) -> None:
    project = load_project(Path(seeded_clip_project))
    project.social_clip_candidates = [
        SocialClipCandidate(
            id="unapproved_1",
            track_id="host",
            start=1.0,
            end=5.0,
            title_suggestion="Pending",
            review_required=True,
            approved=False,
        )
    ]
    save_project(project, Path(seeded_clip_project))
    db_path = document_db_path(project)
    assert not db_path.exists()

    for ids in (None, [], ["missing_clip_id"]):
        reset_write_counts_for_tests()
        assert json.loads(mcp_server.export_social_clips_tool(seeded_clip_project, ids=ids)) == []
        assert write_counts() == {}
        assert not db_path.exists()

    assert _journal_rows(seeded_clip_project) == []


def test_export_social_clips_reexport_to_same_path_skips_redundant_project_write(
    seeded_clip_project: str,
) -> None:
    ws = ProjectWorkspace.open(seeded_clip_project)
    with write_grant(WriteGrantKind.DISPATCHER):
        clip = ClipService(ws).add_manual(track_id="host", start=1.0, end=3.0, title="Manual")
        ClipService(ws).approve([clip.id])

    writes = 0

    def fake_extract(_src: Path, dst: Path, _start: float, _end: float) -> Path:
        nonlocal writes
        writes += 1
        dst.write_bytes(f"RIFF-{writes}".encode())
        return dst

    with patch("podcast_mcp.clips.social.FFmpegEngine.extract_segment", side_effect=fake_extract):
        reset_write_counts_for_tests()
        first = json.loads(mcp_server.export_social_clips_tool(seeded_clip_project, ids=[clip.id]))
        assert len(first) == 1
        assert write_counts() == {WriteGrantKind.DISPATCHER.value: 2}
        assert len(_journal_rows(seeded_clip_project)) == 2

        reset_write_counts_for_tests()
        with acting_as(HOST_PERSON):
            second = json.loads(
                mcp_server.export_social_clips_tool(seeded_clip_project, ids=[clip.id])
            )
        assert second == first
        assert Path(second[0]["wav"]).read_bytes() == b"RIFF-2"
        assert write_counts() == {}
        assert len(_journal_rows(seeded_clip_project)) == 2


def test_batch_social_clip_commands_validation_and_guest_gates() -> None:
    assert "ApproveSocialClips" in HOST_ONLY_DOCUMENT_COMMANDS
    assert "RejectSocialClips" in EDIT_COMMANDS

    for role in ("editor", "commenter", "viewer"):
        with pytest.raises(PermissionError):
            authorize_document_command(capabilities_for_role(role), "ApproveSocialClips")

    authorize_document_command(capabilities_for_role("editor"), "RejectSocialClips")
    for role in ("commenter", "viewer"):
        with pytest.raises(PermissionError):
            authorize_document_command(capabilities_for_role(role), "RejectSocialClips")

    for cmd in ("ApproveSocialClips", "RejectSocialClips"):
        with pytest.raises(CodedValueError) as exc:
            validate_payload(cmd, {"ids": "not-a-list"})
        assert exc.value.code == "invalid_payload"


def test_clip_service_and_gui_schemas_import_without_starlette() -> None:
    code = (
        "import sys; "
        "sys.modules['starlette'] = None; "
        "import podcast_mcp.gui.schemas; "
        "import podcast_mcp.services.document.clip; "
        "print('ok')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "ok"


def test_clip_service_export_uses_submit_system_directly(seeded_clip_project: str) -> None:
    ws = ProjectWorkspace.open(seeded_clip_project)
    with write_grant(WriteGrantKind.DISPATCHER):
        clip = ClipService(ws).add_manual(track_id="host", start=1.0, end=3.0, title="Manual")
        ClipService(ws).approve([clip.id])
    reset_write_counts_for_tests()

    with patch(
        "podcast_mcp.clips.social.FFmpegEngine.extract_segment",
        side_effect=lambda src, dst, start, end: dst.write_bytes(b"RIFF") or dst,
    ):
        exported = ClipService(ws).export([clip.id])

    assert len(exported) == 1
    assert write_counts() == {WriteGrantKind.DISPATCHER.value: 2}
    rows = _journal_rows(seeded_clip_project)
    assert [row["type"] for row in rows] == [SYSTEM_MUTATION, SYSTEM_MUTATION]
    assert rows[1]["client_id"] == "system:clips"
