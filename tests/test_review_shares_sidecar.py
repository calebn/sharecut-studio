"""The project ``shares.json`` sidecar: exact bytes, token stripping, no leftover temp files."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest

from expired_links import let_expire
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.collaboration import review_shares
from podcast_mcp.services.collaboration.review_shares import (
    RecordShareTarget,
    create_share,
    list_shares,
    revoke_share,
    usable_share_tokens,
)
from podcast_mcp.services.collaboration.share_registry import (
    RECORD_REVIEW_VERSION_SENTINEL,
    SHARE_KIND_RECORD,
)
from podcast_mcp.services.collaboration.share_results import ShareRegistryRow
from podcast_mcp.services.collaboration.share_rows import read_rows, save_rows
from podcast_mcp.util.workspace_admission import WorkspaceBusyError

ROWS: list[dict[str, Any]] = [
    {"id": "s1", "token": "secret-token", "label": "Café review", "capabilities": ["view"]},
    {"id": "s2", "revoked": True},
]


def test_save_writes_indented_utf8_without_tokens(tmp_path: Path) -> None:
    path = tmp_path / "artifacts" / "review" / "shares.json"
    save_rows(path, ROWS)
    assert path.read_text(encoding="utf-8") == (
        "[\n"
        "  {\n"
        '    "id": "s1",\n'
        '    "label": "Café review",\n'
        '    "capabilities": [\n'
        '      "view"\n'
        "    ]\n"
        "  },\n"
        "  {\n"
        '    "id": "s2",\n'
        '    "revoked": true\n'
        "  }\n"
        "]\n"
    )
    assert read_rows(path) == [
        {"id": "s1", "label": "Café review", "capabilities": ["view"]},
        {"id": "s2", "revoked": True},
    ]


def test_save_replaces_the_file_and_leaves_no_temp_files(tmp_path: Path) -> None:
    path = tmp_path / "shares.json"
    save_rows(path, ROWS)
    save_rows(path, [])
    assert path.read_text(encoding="utf-8") == "[]\n"
    assert [p.name for p in tmp_path.iterdir()] == ["shares.json"]


def test_save_follows_the_process_umask(tmp_path: Path) -> None:
    previous = os.umask(0o022)
    try:
        path = tmp_path / "shares.json"
        save_rows(path, ROWS)
    finally:
        os.umask(previous)
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


def test_usable_share_tokens_skips_revoked_and_expired(tmp_workspace: Path) -> None:
    project = EpisodeProject.create("usable_tokens", str(tmp_workspace))
    project.ensure_dirs()
    save_project(project)

    def mint() -> ShareRegistryRow:
        return create_share(
            project,
            review_version_id=RECORD_REVIEW_VERSION_SENTINEL,
            kind=SHARE_KIND_RECORD,
            record=RecordShareTarget(role="guest", session_id="s1"),
        )

    live = mint()["token"]
    revoked = mint()["token"]
    let_expire(project, mint())
    assert revoke_share(project, revoked)

    assert usable_share_tokens(project) == frozenset({live})


def test_a_list_that_refuses_to_open_keeps_its_links(
    tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = EpisodeProject.create("refused_list", str(tmp_workspace))
    project.ensure_dirs()
    save_project(project)

    def make() -> str:
        return str(
            create_share(
                project,
                review_version_id=RECORD_REVIEW_VERSION_SENTINEL,
                kind=SHARE_KIND_RECORD,
                record=RecordShareTarget(role="guest", session_id="room"),
            )["token"]
        )

    tokens = [make(), make()]
    path = review_shares.shares_path(project)
    before = path.read_bytes()

    def refuse(refused: Path, **_kwargs: float) -> str:
        raise PermissionError(13, "Permission denied", str(refused))

    with monkeypatch.context() as patch:
        patch.setattr("podcast_mcp.services.collaboration.share_rows.read_text_shared", refuse)
        with pytest.raises(WorkspaceBusyError):
            list_shares(project)
        with pytest.raises(WorkspaceBusyError):
            make()
        # Ending a link never reads as done, or as already gone, while it still opens.
        with pytest.raises(WorkspaceBusyError):
            revoke_share(project, tokens[0])
    assert path.read_bytes() == before
    assert usable_share_tokens(project) == set(tokens)
    assert revoke_share(project, tokens[0])
