"""Undo and Redo keep what was saved without a step of its own."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from unittest.mock import Mock

import pytest
from mcp.client import Client
from mcp.types import Implementation

from fixtures.command_samples import build_fixture_project
from hold_support import host, open_cell
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import FeedService, HistoryService, TimelineService
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.util.coded_error import CodedValueError

CLAUDE = Implementation(name="claude-code", version="1")


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("facts") / "template")


@pytest.fixture
def svc(template: Path, tmp_path: Path) -> DocumentSyncService:
    return open_cell(template, tmp_path)


async def _suggest(svc: DocumentSyncService) -> str:
    """A held file export: approving it writes a file and no History step."""
    asked = {"project_path": str(svc.ws.path), "formats": ["md"]}
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            for _replacing in (False, True):
                await client.call_tool("export_transcript", asked)
    svc.ws.reload()
    return _waiting(svc)[0]


def _waiting(svc: DocumentSyncService) -> list[str]:
    return [d.id for d in svc.ws.project.edit_decisions if d.command_proposal]


def _chapter(svc: DocumentSyncService, at: float, title: str) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        TimelineService(svc.ws).add_chapter(at, title)
    svc.ws.reload()


def _move(svc: DocumentSyncService, command: str) -> list[str]:
    svc.ws.reload()
    host(svc, command, expected_head_id=svc.ws.project.history.head_id())
    svc.ws.reload()
    return [chapter.title for chapter in svc.ws.project.chapters]


def _approved(svc: DocumentSyncService, item: str) -> int:
    return sum(item in record.decision_ids for record in svc.ws.project.editorial.edit_log)


@pytest.mark.asyncio
async def test_an_approved_suggestion_stays_done_when_another_edit_is_undone(
    svc: DocumentSyncService,
) -> None:
    item = await _suggest(svc)
    _chapter(svc, 1.5, "Mine")
    host(svc, "ApproveEdits", ids=[item])
    svc.ws.reload()
    assert _waiting(svc) == []

    assert "Mine" not in _move(svc, "UndoHistory")
    assert _waiting(svc) == []
    assert _approved(svc, item) == 1

    assert "Mine" in _move(svc, "RedoHistory")
    assert _waiting(svc) == []
    assert _approved(svc, item) == 1


@pytest.mark.asyncio
async def test_undoing_the_edit_after_an_approval_and_then_the_suggestion_keeps_it_done(
    svc: DocumentSyncService,
) -> None:
    item = await _suggest(svc)
    host(svc, "ApproveEdits", ids=[item])
    svc.ws.reload()
    _chapter(svc, 1.2, "Mine")
    assert "Mine" not in _move(svc, "UndoHistory")
    assert _waiting(svc) == []
    _move(svc, "UndoHistory")
    assert _waiting(svc) == []
    assert _approved(svc, item) == 1
    _move(svc, "RedoHistory")
    assert _waiting(svc) == []
    assert "Mine" in _move(svc, "RedoHistory")


@pytest.mark.asyncio
async def test_a_change_that_does_nothing_after_an_undo_leaves_the_redo(
    svc: DocumentSyncService,
) -> None:
    item = await _suggest(svc)
    _chapter(svc, 1.5, "Mine")
    host(svc, "ApproveEdits", ids=[item])
    _move(svc, "UndoHistory")
    with write_grant(WriteGrantKind.DISPATCHER):
        svc.ws.mutate("before nothing", "after nothing", lambda project: None, operation="x")
    assert "Mine" in _move(svc, "RedoHistory")


def _add_clip(project: EpisodeProject) -> None:
    project.social_clip_candidates.append(
        SocialClipCandidate(id="c1", track_id="host", start=0.0, end=1.0, score=1.0)
    )


def _end_clip_at(end: float) -> Callable[[EpisodeProject], None]:
    def resize(project: EpisodeProject) -> None:
        clip = project.social_clip_candidates[-1]
        clip.end, clip.exported_path = end, None

    return resize


def _export_clip(svc: DocumentSyncService, name: str) -> None:
    with write_grant(WriteGrantKind.DISPATCHER), svc.ws.transaction() as project:
        project.social_clip_candidates[-1].exported_path = name
        svc.ws.save()


def _clip_file(svc: DocumentSyncService) -> str | None:
    return svc.ws.project.social_clip_candidates[-1].exported_path


def test_an_exported_clip_keeps_its_file_when_another_edit_is_undone(
    svc: DocumentSyncService,
) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        svc.ws.mutate("before clip", "after clip", _add_clip)
        _chapter(svc, 1.5, "Mine")
        _export_clip(svc, "export/clips/c1.wav")
    _move(svc, "UndoHistory")
    assert _clip_file(svc) == "export/clips/c1.wav"
    _move(svc, "RedoHistory")
    assert _clip_file(svc) == "export/clips/c1.wav"

    with write_grant(WriteGrantKind.DISPATCHER):
        svc.ws.mutate("before resize", "after resize", _end_clip_at(0.8))
        _export_clip(svc, "export/clips/c1-short.wav")
    _move(svc, "UndoHistory")
    assert _clip_file(svc) == "export/clips/c1.wav"
    _move(svc, "RedoHistory")
    assert _clip_file(svc) == "export/clips/c1-short.wav"


def test_redo_gives_a_clip_its_newest_file_wherever_it_was_exported(
    svc: DocumentSyncService,
) -> None:
    """The first and the third step hold the clip the same; it was exported again at the first."""
    with write_grant(WriteGrantKind.DISPATCHER):
        svc.ws.mutate("before clip", "after clip", _add_clip)
        svc.ws.mutate("before short", "after short", _end_clip_at(0.8))
        svc.ws.mutate("before long", "after long", _end_clip_at(1.0))
    _export_clip(svc, "old.wav")
    _move(svc, "UndoHistory")
    _move(svc, "UndoHistory")
    _export_clip(svc, "new.wav")
    _move(svc, "RedoHistory")
    assert _clip_file(svc) is None
    _move(svc, "RedoHistory")
    assert _clip_file(svc) == "new.wav"


def test_a_move_gives_no_clip_a_file_that_a_later_export_replaced(
    svc: DocumentSyncService,
) -> None:
    """Both steps export to one name: it says the title and the id, not the times."""
    with write_grant(WriteGrantKind.DISPATCHER):
        svc.ws.mutate("before clip", "after clip", _add_clip)
        _export_clip(svc, "c1.wav")
        svc.ws.mutate("before short", "after short", _end_clip_at(0.8))
    _export_clip(svc, "c1.wav")
    _move(svc, "UndoHistory")
    assert _clip_file(svc) is None
    _move(svc, "RedoHistory")
    assert _clip_file(svc) == "c1.wav"
    _move(svc, "UndoHistory")
    _export_clip(svc, "c1.wav")
    _move(svc, "RedoHistory")
    assert _clip_file(svc) is None
    _move(svc, "UndoHistory")
    assert _clip_file(svc) == "c1.wav"


def test_a_replaced_file_stays_away_after_a_new_edit_drops_the_step_that_has_it(
    svc: DocumentSyncService,
) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        svc.ws.mutate("before clip", "after clip", _add_clip)
        _export_clip(svc, "c1.wav")
        svc.ws.mutate("before short", "after short", _end_clip_at(0.8))
    _export_clip(svc, "c1.wav")
    _move(svc, "UndoHistory")
    _chapter(svc, 1.5, "Mine")
    for command in ("UndoHistory", "RedoHistory"):
        _move(svc, command)
        assert _clip_file(svc) is None
    _export_clip(svc, "c1.wav")
    for command in ("UndoHistory", "RedoHistory"):
        _move(svc, command)
        assert _clip_file(svc) == "c1.wav"


def test_a_show_linked_after_an_undo_is_a_step_of_its_own(
    svc: DocumentSyncService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FeedService, "_store", lambda _self: Mock())
    host(svc, "SetFeedShow", show_id="first")
    svc.ws.reload()
    _chapter(svc, 1.5, "Mine")
    _move(svc, "UndoHistory")
    host(svc, "SetFeedShow", show_id="second")
    svc.ws.reload()
    assert svc.ws.project.feed.show_id == "second"
    _move(svc, "UndoHistory")
    assert svc.ws.project.feed.show_id == "first"


def test_a_file_dropped_with_the_voice_that_left_stays_dropped_on_redo(
    svc: DocumentSyncService,
) -> None:
    def add(project: EpisodeProject) -> None:
        project.social_clip_candidates.append(
            SocialClipCandidate(
                id="c1", track_id="host", start=0.0, end=1.0, score=1.0, exported_path="c1.wav"
            )
        )

    def leave(project: EpisodeProject) -> None:
        clip = project.social_clip_candidates[-1]
        clip.track_id, clip.exported_path = "other", None

    with write_grant(WriteGrantKind.DISPATCHER):
        svc.ws.mutate("before clip", "after clip", add)
        svc.ws.mutate("before leave", "after leave", leave)
    _move(svc, "UndoHistory")
    assert svc.ws.project.social_clip_candidates[-1].exported_path == "c1.wav"
    _move(svc, "RedoHistory")
    assert svc.ws.project.social_clip_candidates[-1].exported_path is None


@pytest.mark.asyncio
async def test_going_back_to_before_an_approval_alone_is_already_here(
    svc: DocumentSyncService,
) -> None:
    item = await _suggest(svc)
    _chapter(svc, 1.5, "Mine")
    head = svc.ws.project.history.head_id()
    host(svc, "ApproveEdits", ids=[item])
    svc.ws.reload()
    was = svc.ws.project.model_dump(mode="json")
    preview = HistoryService(svc.ws).preview(entry_id=head, snapshot_id=None)
    assert preview.already_here
    first = svc.ws.project.history.entries[0].id
    assert not HistoryService(svc.ws).preview(entry_id=first, snapshot_id=None).already_here
    assert svc.ws.project.model_dump(mode="json") == was
    with pytest.raises(CodedValueError) as refused:
        host(svc, "RestoreHistory", target={"entry_id": head}, expected_head_id=head)
    assert refused.value.code == "history_already_here"
