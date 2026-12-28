"""Edits of the talk around segments inserted from the library (#1449)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from actors import HOST_PERSON
from podcast_mcp.models.episode import load_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.service import DocumentSyncService
from test_segments_insert import _insert, _save
from test_segments_insert import project as project  # the ten second host with a cut at 4 s


@pytest.fixture(autouse=True)
def _granted() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _starts(path: str) -> dict[str, list[tuple[float, float]]]:
    lanes: dict[str, list[tuple[float, float]]] = {}
    for clip in sorted(load_project(Path(path)).clips, key=lambda c: c.timeline_start):
        lanes.setdefault(clip.track_id, []).append((clip.timeline_start, clip.timeline_end))
    return lanes


def _send(sync: DocumentSyncService, seq: int, name: str, **payload: object) -> dict:
    command = DocumentCommand(
        type=name, payload=payload, client_id="web", client_seq=seq, role="viewer"
    )
    return sync.submit(command, actor=HOST_PERSON)


def _cut(start: float, end: float, **payload: object) -> dict[str, object]:
    return {
        "start": start,
        "end": end,
        "mode": "ripple",
        "track_ids": ["host"],
        "use_inaudible_opt": False,
        **payload,
    }


def test_a_cut_across_an_inserted_read_asks_before_it_goes(tmp_path: Path, project: str) -> None:
    read = _save(tmp_path, "Read", role="dialogue")
    assert _insert(project, read.id, 4.0).exit_code == 0
    sync = DocumentSyncService(ProjectWorkspace.open(project))

    asked = _send(sync, 1, "CutRange", **_cut(3.5, 5.5))
    assert "Read" in str(asked)
    assert _starts(project)["read"] == [(4, 6)]

    _send(sync, 2, "CutRange", **_cut(3.5, 5.5, override_audio_checks=True))
    assert _starts(project)["read"] == [(3.5, 4)]
