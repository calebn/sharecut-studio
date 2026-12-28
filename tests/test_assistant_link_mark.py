"""The registry marks a link an assistant made, and the mark stays with it (#3125)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from tests.test_deliver_listen_pin import _record_current_export, _seed_dialogue

from actors import CLI_PERSON, HOST_AGENT, HOST_PERSON
from podcast_mcp.cli.handoff import execute_command
from podcast_mcp.mcp.tools.review import create_record_room_tool, create_review_share_tool
from podcast_mcp.models.actor import acting_as, author_of
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    ReviewService,
    ShareService,
    capabilities_for_role,
    default_share_registry_db_path,
    get_share_registry,
    lookup_share,
)
from podcast_mcp.services.collaboration.review_shares import shares_path
from podcast_mcp.services.collaboration.share_registry import reset_share_registry_for_tests

MADE_BY = author_of(HOST_AGENT)


@pytest.fixture
def episode(minimal_project: Path, sample_wav: Path) -> ProjectWorkspace:
    ws = ProjectWorkspace.open(minimal_project)
    _seed_dialogue(ws, sample_wav)
    ReviewService(ws).publish(label="v1")
    ws.reload()
    return ws


def _mint(ws: ProjectWorkspace) -> str:
    service = ShareService(ws)
    return service.create(
        review_version_id=service.resolve_start_version(None),
        capabilities=capabilities_for_role("editor"),
        follow_latest=True,
    )["token"]


def _assistant_link(ws: ProjectWorkspace) -> str:
    with acting_as(HOST_AGENT):
        return _mint(ws)


def _mark(token: str) -> Any:
    return lookup_share(token).get("minted_by")


def _run_sql(sql: str) -> None:
    reset_share_registry_for_tests()
    with closing(sqlite3.connect(default_share_registry_db_path(), isolation_level=None)) as db:
        db.execute(sql)


@pytest.mark.parametrize("actor", [None, HOST_PERSON, CLI_PERSON], ids=["none", "studio", "cli"])
def test_a_persons_link_carries_no_mark(episode: ProjectWorkspace, actor: Any) -> None:
    if actor is None:
        token = _mint(episode)
    else:
        with acting_as(actor):
            token = _mint(episode)

    assert _mark(token) is None


def test_the_mcp_tool_marks_its_link(episode: ProjectWorkspace) -> None:
    with acting_as(HOST_AGENT):
        made = json.loads(create_review_share_tool(str(episode.path), role="editor"))

    assert made["minted_by"] == MADE_BY
    assert _mark(made["token"]) == MADE_BY


@pytest.mark.parametrize("how", ["direct", "handed_off"])
def test_an_assistants_terminal_marks_its_link(
    episode: ProjectWorkspace, how: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = ["review", "share", "--project", str(episode.path)]
    out: list[str] = []
    if how == "handed_off":
        assert (
            execute_command(
                argv,
                actor=HOST_AGENT,
                cancel=lambda: False,
                stdout=out.append,
                stderr=lambda _line: None,
            )
            == 0
        )
        printed = "".join(out)
    else:
        from typer.testing import CliRunner

        from podcast_mcp.cli.main import app

        monkeypatch.setenv("PODCAST_NO_STUDIO_HANDOFF", "1")
        monkeypatch.setenv("PODCAST_ACTOR", "agent")
        result = CliRunner().invoke(app, argv)
        assert result.exit_code == 0, result.output
        printed = result.stdout
    token = json.loads(printed[: printed.rindex("}") + 1])["token"]

    assert _mark(token) == MADE_BY


def test_a_record_room_an_assistant_makes_is_marked(episode: ProjectWorkspace) -> None:
    with acting_as(HOST_AGENT):
        room = json.loads(create_record_room_tool(str(episode.path)))

    for seat in ("guest", "producer"):
        assert lookup_share(room[seat]["token"], kind="record")["minted_by"] == MADE_BY


def test_a_listen_link_an_assistant_makes_is_marked(
    episode: ProjectWorkspace, sample_wav: Path
) -> None:
    _record_current_export(episode, sample_wav)
    with acting_as(HOST_AGENT):
        made = ShareService(episode).create_for_host(listen=True)

    assert _mark(made["token"]) == MADE_BY


def test_the_mark_survives_a_lost_sidecar_row_and_file(episode: ProjectWorkspace) -> None:
    token = _assistant_link(episode)
    path = shares_path(episode.project)

    path.write_text("[]", encoding="utf-8")
    assert _mark(token) == MADE_BY

    path.unlink()
    assert _mark(token) == MADE_BY


def test_the_mark_survives_pause_resume_revoke_restore_and_move(
    episode: ProjectWorkspace,
) -> None:
    token = _assistant_link(episode)
    service = ShareService(episode)

    service.set_paused(token, paused=True)
    assert _mark(token) == MADE_BY
    service.set_paused(token, paused=False)
    assert _mark(token) == MADE_BY

    assert service.revoke(token, restorable_for=10.0)["revoked"]
    assert service.restore(token)["restored"]
    assert _mark(token) == MADE_BY

    workspace = str(episode.project.workspace_path().resolve())
    registry = get_share_registry()
    assert registry.rebase_workspace(workspace, f"{workspace}-moved") >= 1
    moved = registry.get_active(token)
    assert moved is not None and moved["minted_by"] == MADE_BY


def test_the_mark_survives_a_listen_repin(episode: ProjectWorkspace, sample_wav: Path) -> None:
    _record_current_export(episode, sample_wav)
    with acting_as(HOST_AGENT):
        token = ShareService(episode).create_for_host(listen=True)["token"]
    episode.reload()
    second = ReviewService(episode).publish(label="v2")["id"]

    ShareService(episode).update_listen_link(token, version_id=second)

    assert _mark(token) == MADE_BY


def test_a_restore_whose_snapshot_lacks_the_mark_keeps_the_sidecars(
    episode: ProjectWorkspace,
) -> None:
    """An older build parks and restores without the column."""
    token = _assistant_link(episode)
    service = ShareService(episode)
    service.revoke(token, restorable_for=10.0)
    _run_sql("UPDATE pending_revokes SET snapshot_json = json_remove(snapshot_json, '$.minted_by')")

    service.restore(token)

    active = get_share_registry().get_active(token)
    assert active is not None and "minted_by" not in active
    assert _mark(token) == MADE_BY


def test_an_older_database_gains_the_column(episode: ProjectWorkspace) -> None:
    old = _mint(episode)
    _run_sql("ALTER TABLE active_shares DROP COLUMN minted_by")

    new = _assistant_link(episode)

    assert _mark(old) is None
    assert _mark(new) == MADE_BY


def test_a_healed_listen_row_carries_the_mark(episode: ProjectWorkspace, sample_wav: Path) -> None:
    _record_current_export(episode, sample_wav)
    with acting_as(HOST_AGENT):
        made = ShareService(episode).create_for_host(listen=True)
    path = shares_path(episode.project)
    path.write_text("[]", encoding="utf-8")

    ShareService(episode).sweep_pending()

    assert [(r["id"], r["minted_by"]) for r in json.loads(path.read_text(encoding="utf-8"))] == [
        (made["id"], MADE_BY)
    ]
