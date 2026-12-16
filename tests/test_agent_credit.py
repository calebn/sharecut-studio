from __future__ import annotations

import unicodedata
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.client import Client
from mcp.types import Implementation
from tests.test_host_mcp_http import _post_mcp, _rpc_payload
from typer.testing import CliRunner

from actors import HOST_AGENT, HOST_PERSON
from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.edits.tighten_hits import why_line
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.actor_boundary import AGENT_HEADER, agent_slug_from_context
from podcast_mcp.models import EditDecision, HistoryEntry, load_project
from podcast_mcp.models.actor import (
    HostAgent,
    HostPerson,
    acting_as,
    agent_slug_of,
    author_of,
    parse_agent_slug,
    without_actor,
)
from podcast_mcp.project.history.author import current_history_author
from podcast_mcp.services.document.history import _group_history_entries
from podcast_mcp.services.document_sync import DocumentCommand, DocumentSyncService
from podcast_mcp.services.session_sync import guest_display_name, sanitize_display_name
from test_propose_tighten_tool_pin import _decisions, _path, _run

CLAUDE = Implementation(name="claude-code", version="1")


def _context(*, header: str | None = None, client: str | None = None) -> Any:
    info = None if client is None else SimpleNamespace(client_info=SimpleNamespace(name=client))
    return SimpleNamespace(
        headers=None if header is None else {AGENT_HEADER: header},
        session=SimpleNamespace(client_params=info),
    )


@pytest.mark.parametrize(
    ("context", "slug"),
    [
        (_context(header="cursor", client="claude-code"), "cursor"),
        (_context(client="claude-code"), "claude-code"),
        (_context(client="Claude Desktop"), "claude-desktop"),
        (_context(client="agent:root"), "agent-root"),
        (_context(client="a" * 80), "a" * 40),
        (_context(header="  "), "agent"),
        (_context(), "agent"),
        (None, "agent"),
    ],
)
def test_the_agent_slug_comes_from_the_header_then_the_client_name(context: Any, slug: str) -> None:
    assert agent_slug_from_context(context) == slug


def test_the_agent_author_is_one_namespace() -> None:
    assert author_of(HostAgent(parse_agent_slug("claude-code"), "c")) == "agent:claude-code"
    assert author_of(HostPerson("studio", "c")) == "host"
    assert current_history_author() == "agent:agent"
    with acting_as(HostAgent(parse_agent_slug("cursor"), "c")):
        assert current_history_author() == "agent:cursor"


@pytest.mark.parametrize(
    ("author", "slug"),
    [
        ("agent", "agent"),
        ("agent:claude-code", "claude-code"),
        ("host", None),
        (None, None),
        ("share:abc", None),
        ("system", None),
    ],
)
def test_an_old_or_new_agent_history_author_reads_as_an_agent(
    author: str | None, slug: str | None
) -> None:
    assert agent_slug_of(author) == slug


def test_old_agent_history_author_displays_as_agent() -> None:
    entries = [
        HistoryEntry(id="e0", label="before cut", snapshot_file="0", author="agent"),
        HistoryEntry(id="e1", label="after cut", snapshot_file="1", author="agent"),
        HistoryEntry(id="e2", label="note", snapshot_file="2", author="agent:claude-code"),
        HistoryEntry(id="e3", label="mine", snapshot_file="3", author="host"),
    ]
    assert [g.agent for g in _group_history_entries(entries)] == ["agent", "claude-code", None]


def _audit_authors(project: Path) -> list[tuple[str, str | None]]:
    rows = DocumentSyncService.open(project).store.commands_after(0)
    return [(r["type"], r["audit"]["actor_author"]) for r in rows if "audit" in r]


def _stage_cut(project: Path) -> dict[str, Any]:
    return {
        "project_path": str(project),
        "track_id": "host",
        "start": 1.0,
        "end": 1.5,
        "use_inaudible_opt": False,
    }


@pytest.fixture
def cut_project(minimal_project: Path) -> Path:
    from podcast_mcp.models import Clip, MediaAsset, Track, load_project, save_project

    project = load_project(minimal_project)
    project.tracks = [Track(id="host", label="host", media=MediaAsset(path="raw/host.wav"))]
    project.clips = [Clip(id="c1", track_id="host", source_start=0, source_end=5, timeline_start=0)]
    save_project(project)
    return minimal_project


def _credit(project: Path) -> tuple[list[str | None], list[str | None]]:
    loaded = load_project(project)
    return [e.author for e in loaded.edit_decisions], [h.author for h in loaded.history.entries]


@pytest.mark.asyncio
async def test_mcp_proposal_and_history_carry_agent_slug(cut_project: Path) -> None:
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            cut = await client.call_tool("cut_time_range_tool", _stage_cut(cut_project))
            assert cut.is_error is not True
    edits, history = _credit(cut_project)
    assert edits == ["agent:claude-code"]
    assert history[-1] == "agent:claude-code"
    assert set(history) <= {"agent:claude-code", "system"}
    assert _audit_authors(cut_project) == [("StageTimeRangeCut", "agent:claude-code")]


def test_the_studio_mcp_route_reads_the_agent_header(cut_project: Path) -> None:
    with without_actor(), TestClient(create_app(served_project=cut_project)) as client:
        called = _post_mcp(
            client,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "cut_time_range_tool",
                    "arguments": {
                        k: v for k, v in _stage_cut(cut_project).items() if k != "project_path"
                    },
                },
            },
            extra_headers={AGENT_HEADER: "cursor"},
        )
        assert _rpc_payload(called)["result"].get("isError") is not True
    edits, history = _credit(cut_project)
    assert edits == ["agent:cursor"]
    assert history[-1] == "agent:cursor"
    assert set(history) <= {"agent:cursor", "system"}
    assert _audit_authors(cut_project) == [("StageTimeRangeCut", "agent:cursor")]


@pytest.mark.asyncio
async def test_agent_comment_is_credited_to_the_agent_whatever_the_payload_says(
    minimal_project: Path,
) -> None:
    path = str(minimal_project)
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            added = await client.call_tool(
                "add_comment_tool",
                {"project_path": path, "body": "b", "author": "host", "timeline_start": 1},
            )
            assert added.is_error is not True
            comment_id = load_project(minimal_project).review.comments[0].id
            replied = await client.call_tool(
                "add_comment_reply_tool",
                {"project_path": path, "comment_id": comment_id, "body": "r", "author": "share:s1"},
            )
            assert replied.is_error is not True
            resolved = await client.call_tool(
                "resolve_comment_tool",
                {"project_path": path, "comment_id": comment_id, "by": "host"},
            )
            assert resolved.is_error is not True
    (comment,) = load_project(minimal_project).review.comments
    assert comment.author == "agent:claude-code"
    assert [r.author for r in comment.replies] == ["agent:claude-code"]
    assert comment.resolved_by == "agent:claude-code"


def test_a_person_keeps_the_author_they_type(minimal_project: Path) -> None:
    result = CliRunner().invoke(
        cli_app,
        [
            "comment",
            "add",
            "--project",
            str(minimal_project),
            "--body",
            "b",
            "--author",
            "Ines",
            "--start",
            "1",
        ],
        env={"PODCAST_NO_STUDIO_HANDOFF": "1"},
    )
    assert result.exit_code == 0, result.output
    assert [c.author for c in load_project(minimal_project).review.comments] == ["Ines"]


def test_a_tighten_hit_carries_the_agent_and_keeps_its_why_line(
    tmp_path: Path, monkeypatch
) -> None:
    path = _path(tmp_path, monkeypatch)
    with acting_as(HostAgent(parse_agent_slug("claude-code"), "c")):
        _run(path)
    hits = _decisions(path)
    assert hits
    proposed = [h for h in hits if h.author == "agent:claude-code"]
    assert proposed
    assert all(
        why_line(h, speaker_name="Host") is not None for h in proposed if h.reason == "filler:um"
    )


def _decision(author: str | None) -> EditDecision:
    return EditDecision(id="d", start=1.0, end=1.4, reason="filler:um", author=author)


def test_agent_cut_keeps_its_why_line() -> None:
    assert why_line(_decision(None), speaker_name=None) == "Filler word"
    assert why_line(_decision("agent:claude-code"), speaker_name=None) == "Filler word"
    assert why_line(_decision("agent"), speaker_name=None) == "Filler word"
    assert why_line(_decision("share:s1"), speaker_name=None) is None


@pytest.mark.parametrize(
    "name",
    [
        "agent:claude-code",
        "Agent:Claude",
        "AGENT\uff1ax",
        "\uff41\uff47\uff45\uff4e\uff54:x",
        " agent: x",
    ],
)
def test_a_guest_cannot_name_itself_as_an_agent(name: str) -> None:
    for cleaned in (guest_display_name(name), sanitize_display_name(name, guest=True)):
        assert cleaned is not None
        folded = unicodedata.normalize("NFKC", cleaned).casefold()
        assert not folded.startswith("agent:")
        assert "agent" in folded


def test_a_guest_name_that_only_mentions_agent_is_unchanged() -> None:
    assert guest_display_name("Agent Smith") == "Agent Smith"
    assert guest_display_name("Ines") == "Ines"


def test_the_host_edits_without_an_author_and_the_agent_with_one(cut_project: Path) -> None:
    svc = DocumentSyncService.open(cut_project)
    payload = {"track_id": "host", "start": 1.0, "end": 1.5, "use_inaudible_opt": False}
    svc.submit(
        DocumentCommand(
            type="StageTimeRangeCut", payload=payload, client_id="c", client_seq=None, role="viewer"
        ),
        actor=HOST_PERSON,
        intent="apply",
    )
    svc.submit(
        DocumentCommand(
            type="StageTimeRangeCut",
            payload={**payload, "start": 3.0, "end": 3.4},
            client_id="c",
            client_seq=None,
            role="agent",
        ),
        actor=HOST_AGENT,
    )
    assert sorted(str(e.author) for e in load_project(cut_project).edit_decisions) == [
        "None",
        "agent:agent",
    ]
