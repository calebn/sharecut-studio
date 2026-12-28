"""Focused unit tests for review_editor service extraction (#7049)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    GuestRefusal,
    guest_export_files_view,
    guest_start_render_preview,
)
from podcast_mcp.services.jobs import GUEST_RENDER_KINDS, JobManager


def _workspace(tmp_path: Path, *, share_author: str | None = "s1") -> ProjectWorkspace:
    path = save_project(EpisodeProject.create("review-editor-svc", str(tmp_path)))
    ws = ProjectWorkspace.open(path)
    if share_author is not None:
        ws.share_author = share_author
    return ws


def test_guest_start_render_preview_projects_job_or_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path, share_author="share-1")
    fake_job = SimpleNamespace(id="job-render-1")
    recorded: list[tuple[Path, str | None]] = []

    class _FakeJobs:
        def start_render_preview(
            self, path: Path, *, share_id: str | None = None
        ) -> SimpleNamespace:
            recorded.append((path, share_id))
            return fake_job

    projected_view: dict[str, Any] = {
        "id": "job-render-1",
        "kind": "render_preview",
        "status": "queued",
        "current": 0,
        "total": 1,
        "message": "",
        "error": None,
    }
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.guest_project_ops.guest_job_view",
        lambda job, path, kinds, share_id=None: (
            projected_view
            if job is fake_job
            and path == ws.path
            and kinds == GUEST_RENDER_KINDS
            and share_id == "share-1"
            else None
        ),
    )

    jobs = cast(JobManager, _FakeJobs())
    assert guest_start_render_preview(jobs, ws) == {"job": projected_view}
    assert recorded == [(ws.path, "share-1")]

    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.guest_project_ops.guest_job_view",
        lambda *_args, **_kwargs: None,
    )
    with pytest.raises(GuestRefusal) as exc_info:
        guest_start_render_preview(jobs, ws)
    assert exc_info.value.status == 500
    assert exc_info.value.code == "render_preview_job_unavailable"


def test_guest_export_files_view_revision_short_circuit_and_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path)
    sample_listing: Mapping[str, Any] = {
        "files": [
            {
                "id": "ep.mp3",
                "name": "ep.mp3",
                "kind": "audio",
                "label": "Episode MP3",
                "bytes": 1024,
                "current": True,
                "format": "mp3",
                "downloadable": True,
            }
        ],
        "archive": {"name": "review-editor-svc.zip", "count": 1, "bytes": 1024},
        "last_exported_at": "2026-12-28T00:00:00Z",
    }
    list_calls = 0

    def list_files() -> Mapping[str, Any]:
        nonlocal list_calls
        list_calls += 1
        return sample_listing

    class _FakeJobs:
        def export_running(self, project_ws: ProjectWorkspace) -> bool:
            assert project_ws is ws
            return True

    class _FakeExportFilesService:
        def __init__(self, project_ws: ProjectWorkspace) -> None:
            assert project_ws is ws

        def publication_stamp(self) -> tuple[int, int]:
            return (123, 456)

    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.guest_project_ops.ExportFilesService",
        _FakeExportFilesService,
    )
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.guest_project_ops.guest_render_enabled",
        lambda: False,
    )

    jobs = cast(JobManager, _FakeJobs())
    initial = guest_export_files_view(
        jobs, ws, token="tok-editor", after=None, list_files=list_files
    )
    assert list_calls == 1
    assert "revision" not in initial
    assert initial == {**sample_listing, "exporting": True, "guest_render": False}

    stale = guest_export_files_view(
        jobs, ws, token="tok-editor", after="outdated", list_files=list_files
    )
    assert list_calls == 2
    assert isinstance(stale.get("revision"), str)
    revision = stale["revision"]
    assert revision is not None
    assert stale == {
        **sample_listing,
        "exporting": True,
        "guest_render": False,
        "revision": revision,
    }

    unchanged = guest_export_files_view(
        jobs, ws, token="tok-editor", after=revision, list_files=list_files
    )
    assert list_calls == 2
    assert unchanged == {"revision": revision}
