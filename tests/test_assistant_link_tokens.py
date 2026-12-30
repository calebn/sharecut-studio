"""An assistant is handed no address of a link a person made (#3125)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import typer
from fastapi.testclient import TestClient
from tests.test_cli_agent_policy import GATED_ARGS, LEAVES, _waiting_argv
from tests.test_deliver_listen_pin import _record_current_export, _seed_dialogue
from tests.test_held_av_exports import _call, _review
from typer.testing import CliRunner

from actors import CLI_PERSON, HOST_AGENT
from podcast_mcp.cli.agent_policy import READS
from podcast_mcp.cli.main import app
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.actor_boundary import AGENT_HEADER
from podcast_mcp.models.actor import acting_as
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    ReviewService,
    ShareService,
    capabilities_for_role,
    listen_link,
)
from podcast_mcp.services.collaboration.assistant_link import LINK_HIDDEN

RUN = CliRunner()
#: These serve until stopped, or play on this computer's speakers.
_NOT_RUN = frozenset({"play", "tunnel", "gui"})


@dataclass(frozen=True)
class Links:
    project: Path
    tokens: dict[str, str]


@pytest.fixture
def links(minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Links:
    monkeypatch.setenv("PODCAST_NO_STUDIO_HANDOFF", "1")
    ws = ProjectWorkspace.open(minimal_project)
    _seed_dialogue(ws, sample_wav)
    version = ReviewService(ws).publish(label="v1")["id"]
    _record_current_export(ws, sample_wav)
    ws.reload()
    with acting_as(CLI_PERSON):
        service = ShareService(ws)
        room = service.create_record_room()
        tokens = {
            "review": service.create(
                review_version_id=version,
                capabilities=capabilities_for_role("editor", with_mcp=True),
            )["token"],
            "listen": service.create_for_host(listen=True)["token"],
            "guest": room["guest"]["token"],
            "producer": room["producer"]["token"],
        }
    return Links(minimal_project, tokens)


def _leaked(links: Links, printed: str) -> list[str]:
    return [kind for kind, token in links.tokens.items() if token in printed]


def _cli(links: Links, argv: list[str], actor: str, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("PODCAST_ACTOR", actor)
    result = RUN.invoke(app, argv)
    return result.output


def _argv(op: str, project: Path) -> list[str]:
    if op in GATED_ARGS:
        return [*op.split("."), *GATED_ARGS[op].split(), "--project", str(project)]
    return _waiting_argv(op, project)


def test_no_terminal_command_prints_a_persons_token(
    links: Links, monkeypatch: pytest.MonkeyPatch
) -> None:
    # CliRunner builds the whole command tree on every call, which over this many commands
    # outlasts the test timeout on a loaded runner. Build it once, as one CLI process does.
    command = typer.main.get_command(app)
    monkeypatch.setattr("typer.testing._get_command", lambda _app: command)
    ops = {op for op in LEAVES if op in READS or op.startswith(("review.", "record."))}
    listen = ["review", "share", "--listen", "--project", str(links.project)]
    runs = [_argv(op, links.project) for op in sorted(ops - _NOT_RUN)]

    leaked = {
        " ".join(argv[:3]): found
        for argv in [*runs, listen]
        if (found := _leaked(links, _cli(links, argv, "agent", monkeypatch)))
    }

    assert leaked == {}


@pytest.mark.asyncio
async def test_no_tool_returns_a_persons_token(links: Links) -> None:
    server = mcp_server.create_mcp_server(profile="full")
    tools = sorted(
        tool.name
        for tool in await server.list_tools()
        if re.search("review|record|share|deliver|episode|project", tool.name)
    )
    assert {"create_review_share_tool", "record_state_tool", "create_record_room_tool"} <= set(
        tools
    )
    tools.sort(key=lambda name: name == "create_record_room_tool")

    leaked = {}
    for name in tools:
        reply = await _call(links.project, name)
        if found := _leaked(links, str(reply)):
            leaked[name] = found
    listen = await _call(links.project, "create_review_share_tool", listen=True)

    assert leaked == {}
    assert LINK_HIDDEN in str(listen)
    assert _leaked(links, str(listen)) == []


def test_an_assistant_still_reads_its_own_links_and_a_person_reads_all(
    links: Links, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = ProjectWorkspace.open(links.project)
    with acting_as(HOST_AGENT):
        service = ShareService(ws)
        own = service.create(
            review_version_id=service.resolve_start_version(None),
            capabilities=capabilities_for_role("commenter"),
        )["token"]
        seen = {row.get("token") for row in service.list()}
        shown = list(service.list_presented())

    assert seen == {own, None}
    hidden = [row for row in shown if row.get("link_hidden")]
    assert len(hidden) == len(shown) - 1
    assert all(not {"token", "url", "mcp_url"} & set(row) for row in hidden)

    argv = ["review", "list-shares", "--project", str(links.project)]
    printed = _cli(links, argv, "host", monkeypatch)
    assert sorted(_leaked(links, printed)) == sorted(links.tokens)
    assert "link_hidden" not in printed
    assert own in {row["token"] for row in json.loads(printed)}


@pytest.mark.parametrize("review", ["required", "off"])
def test_an_assistant_copies_no_link_registry(
    links: Links, review: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _review(links.project, review)
    dest = tmp_path / "copy.sqlite"

    printed = _cli(links, ["review", "backup-registry", "--dest", str(dest)], "agent", monkeypatch)

    assert "It copies the private links you gave people" in printed
    assert not dest.exists()


def test_a_persons_listen_link_that_wins_the_race_is_hidden(
    links: Links, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first look finds no Listen link; the one under the lock finds the person's."""
    find = listen_link._live_listen_row
    looks: list[object] = []

    def first_look_misses(*args: Any) -> Any:
        looks.append(args)
        return None if len(looks) == 1 else find(*args)

    monkeypatch.setattr(listen_link, "_live_listen_row", first_look_misses)

    with acting_as(HOST_AGENT):
        made = ShareService(ProjectWorkspace.open(links.project)).create_for_host(listen=True)

    assert len(looks) > 1
    assert made["link_hidden"] == LINK_HIDDEN
    assert _leaked(links, json.dumps(made)) == []


def test_studio_answers_an_assistant_that_names_itself_without_a_persons_token(
    links: Links,
) -> None:
    client = TestClient(create_app())
    path = str(links.project)
    agent = {AGENT_HEADER: "claude-code"}

    listed = client.get("/api/shares", headers=agent, params={"path": path})
    repeated = client.post("/api/shares", headers=agent, json={"path": path, "listen": True})

    assert listed.status_code == 200, listed.text
    assert repeated.status_code == 200, repeated.text
    for text in (listed.text, repeated.text):
        assert LINK_HIDDEN in text
        assert _leaked(links, text) == []
