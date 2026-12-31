from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from actors import CLI_PERSON, HOST_PERSON
from fixtures.command_samples import build_fixture_project
from podcast_mcp.gui.assembler import build_project_view
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view
from podcast_mcp.services.document_sync import DocumentCommand, DocumentSyncService
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.session_sync import SyncStore


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("notice") / "template")


@pytest.fixture
def cell(template: Path, tmp_path: Path) -> Callable[[AgentReview], DocumentSyncService]:
    def make(review: AgentReview = "required") -> DocumentSyncService:
        shutil.copytree(template.parent, tmp_path / "cell")
        path = tmp_path / "cell" / template.name
        project = load_project(path)
        project.meta.agent_review = review
        with write_grant(WriteGrantKind.DISPATCHER):
            save_project(project)
        return DocumentSyncService.open(path)

    return make


def _set(svc: DocumentSyncService, mode: str, actor: Any, role: str) -> None:
    command = DocumentCommand(
        type="SetAgentReview",
        payload=dict(validate_payload("SetAgentReview", {"mode": mode})),
        client_id="test",
        client_seq=None,
        role=role,  # type: ignore[arg-type]
    )
    svc.submit(command, actor=actor)


def _meta(svc: DocumentSyncService, audience: str = "host") -> dict[str, Any]:
    view = build_project_view(svc.ws, audience=audience)  # type: ignore[arg-type]
    return view.model_dump(mode="json")["meta"]


def _write_file_value(svc: DocumentSyncService, mode: AgentReview) -> None:
    project = load_project(svc.ws.path)
    project.meta.agent_review = mode
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)
    svc.ws.reload()


def test_the_default_value_has_no_notice(cell: Callable[..., DocumentSyncService]) -> None:
    assert "agent_review_changed" not in _meta(cell("off"))


def test_a_required_value_with_no_row_has_no_notice(
    cell: Callable[..., DocumentSyncService],
) -> None:
    # An older episode, or a copy of one, holds "required" with no journal to name who chose it.
    assert "agent_review_changed" not in _meta(cell("required"))


@pytest.mark.parametrize(
    ("actor", "role", "surface"), [(HOST_PERSON, "viewer", "studio"), (CLI_PERSON, "cli", "cli")]
)
def test_a_switch_by_the_host_names_the_surface_and_time(
    cell: Callable[..., DocumentSyncService], actor: Any, role: str, surface: str
) -> None:
    svc = cell("required")
    _set(svc, "off", actor, role)
    notice = _meta(svc)["agent_review_changed"]
    assert notice["actor_kind"] == "host_person"
    assert notice["surface"] == surface
    assert datetime.fromisoformat(notice["at"]).tzinfo is not None


def test_the_notice_is_host_only(cell: Callable[..., DocumentSyncService]) -> None:
    svc = cell("required")
    _set(svc, "off", HOST_PERSON, "viewer")
    assert "agent_review_changed" not in _meta(svc, "guest")
    host_view = build_project_view(svc.ws, audience="host").model_dump(mode="json")
    assert "agent_review_changed" not in sanitize_guest_project_view(host_view)["meta"]


def test_a_value_adopted_from_the_file_reads_unknown_from_the_file(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("off")
    _set(svc, "required", HOST_PERSON, "viewer")
    _write_file_value(svc, "off")
    assert _meta(svc)["agent_review_changed"] == {
        "at": None,
        "actor_kind": "unknown",
        "surface": "file",
    }
    assert "agent_review_changed" not in _meta(svc, "guest")
    assert "agent_review" not in _meta(svc, "guest")


def test_a_file_rewrite_after_a_switch_is_not_credited_to_the_switch(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("required")
    _set(svc, "off", HOST_PERSON, "viewer")
    _write_file_value(svc, "required")
    assert _meta(svc)["agent_review_changed"]["surface"] == "file"
    _set(svc, "off", CLI_PERSON, "cli")
    assert _meta(svc)["agent_review_changed"]["surface"] == "cli"


def test_the_notice_query_is_indexed(cell: Callable[..., DocumentSyncService]) -> None:
    svc = cell("required")
    _set(svc, "off", HOST_PERSON, "viewer")
    store = svc._existing_store()
    assert store is not None
    plan = store._conn.execute(
        "EXPLAIN QUERY PLAN " + store._sql.last_of_type, ("SetAgentReview",)
    ).fetchall()
    assert "USING INDEX" in str([tuple(r) for r in plan])


def test_an_unchanged_repeat_keeps_the_first_switch(
    cell: Callable[..., DocumentSyncService],
) -> None:
    svc = cell("required")
    _set(svc, "off", HOST_PERSON, "viewer")
    _set(svc, "off", CLI_PERSON, "cli")
    assert _meta(svc)["agent_review_changed"]["surface"] == "studio"


@pytest.mark.parametrize(("review", "notice"), [("off", None), ("required", "unknown")])
def test_an_unreadable_journal_still_builds_the_host_view(
    cell: Callable[..., DocumentSyncService],
    monkeypatch: pytest.MonkeyPatch,
    review: AgentReview,
    notice: str | None,
) -> None:
    svc = cell(review)

    def locked(*_: Any, **__: Any) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(SyncStore, "last_command_of_type", locked)
    assert (_meta(svc).get("agent_review_changed") or {}).get("surface") == notice
