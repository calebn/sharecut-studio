"""A pipeline run saves its steps through ``submit_system`` under the dispatcher grant (#3115).

``align_tracks`` flags word starts its own track clips and leaves an "Align tracks" comment on
each; those comments reach ``episode.sharecut`` through the run's step saves, which journal
``SystemMutation`` rows with ``CommandAudit(actor_kind="system")`` under
``WriteGrantKind.DISPATCHER``. ``WriteGrantKind.LEGACY_PIPELINE_RUN`` has been deleted.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.project import store
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import SYSTEM_MUTATION, DocumentSyncService
from test_clipped_onsets import _align, _gated_ws, _onset_comments


@pytest.fixture
def gated(tmp_path: Path) -> ProjectWorkspace:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws, _clipped = _gated_ws(tmp_path)
    store.reset_write_counts_for_tests()
    return ws


def test_legacy_pipeline_run_grant_is_removed() -> None:
    assert not hasattr(WriteGrantKind, "LEGACY_PIPELINE_RUN")


def test_an_align_run_with_no_grant_saves_its_clipped_start_comments(
    gated: ProjectWorkspace,
) -> None:
    assert store.active_write_grant() is None

    _align(gated)

    assert len(_onset_comments(gated)) == 1
    saved = ProjectWorkspace.open(gated.path)
    assert _onset_comments(saved) == _onset_comments(gated)
    counts = store.write_counts()
    assert counts.get(WriteGrantKind.DISPATCHER.value, 0) > 0
    assert set(counts) == {WriteGrantKind.DISPATCHER.value}
    assert "unscoped" not in counts

    rows = DocumentSyncService.open(gated.path).store.commands_after(0)
    assert rows
    assert all(row["type"] == SYSTEM_MUTATION for row in rows)
    assert all(row["client_id"] == "system:pipeline" for row in rows)
    assert all(row["audit"]["actor_kind"] == "system" for row in rows)
    assert all(row["audit"]["outcome"] == "applied" for row in rows)


def test_an_align_run_inside_legacy_grant_routes_writes_through_dispatcher_and_restores_grant(
    gated: ProjectWorkspace,
) -> None:
    with write_grant(WriteGrantKind.LEGACY_MCP):
        _align(gated)
        active = store.active_write_grant()
        assert active is not None
        assert active.kind is WriteGrantKind.LEGACY_MCP

    assert len(_onset_comments(ProjectWorkspace.open(gated.path))) == 1
    counts = store.write_counts()
    assert counts.get(WriteGrantKind.DISPATCHER.value, 0) > 0
    assert WriteGrantKind.LEGACY_MCP.value not in counts
    assert "unscoped" not in counts
