"""GET /api/project/other-versions: the second project file that a synced folder can leave."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.project.object_sweep import other_project_files

URL = "/api/project/other-versions"
LOOPBACK = ("127.0.0.1", 50000)


@pytest.fixture
def episode(tmp_workspace: Path) -> Path:
    created = EpisodeProject.create("two_versions", str(tmp_workspace))
    created.ensure_dirs()
    return save_project(created)


def test_it_lists_the_other_project_files_newest_first(episode: Path) -> None:
    client = TestClient(create_app(served_project=episode), client=LOOPBACK)
    assert client.get(URL, params={"path": str(episode)}).json() == []

    older = episode.with_name("episode (Ana's conflicted copy).sharecut")
    moved_off = episode.with_name(".episode 2.sharecut.icloud")
    for file, saved in ((older, 1_700_000_000), (moved_off, 1_700_000_060)):
        file.write_text("{}", encoding="utf-8")
        os.utime(file, (saved, saved))
    episode.with_name("notes.txt").write_text("", encoding="utf-8")

    res = client.get(URL, params={"path": str(episode)})

    assert res.status_code == 200
    assert res.json() == [
        {"name": "episode 2.sharecut", "saved_at": "2023-11-14T22:14:20+00:00"},
        {"name": older.name, "saved_at": "2023-11-14T22:13:20+00:00"},
    ]


@pytest.mark.skipif(sys.platform != "linux", reason="other systems refuse the name")
def test_a_name_that_is_not_utf8_is_still_listed(episode: Path) -> None:
    os.close(os.open(os.fsencode(episode.parent) + b"/episode \xff.sharecut", os.O_CREAT))
    client = TestClient(create_app(served_project=episode), client=LOOPBACK)

    [row] = client.get(URL, params={"path": str(episode)}).json()

    assert row["name"] == "episode \N{REPLACEMENT CHARACTER}.sharecut"


def test_the_project_itself_in_other_letter_case_is_no_other_version(episode: Path) -> None:
    shown = episode.with_name("Episode.sharecut")  # as macOS and Windows can list it
    shown.symlink_to(episode)
    assert other_project_files(episode) == []
    shown.unlink()
    shown.write_text("{}", encoding="utf-8")
    assert other_project_files(episode) == [shown]


def test_it_answers_only_for_the_served_episode(episode: Path, tmp_path: Path) -> None:
    client = TestClient(create_app(served_project=episode), client=LOOPBACK)
    other = tmp_path / "elsewhere" / "episode.sharecut"
    other.parent.mkdir()
    other.write_text("{}", encoding="utf-8")

    assert client.get(URL, params={"path": str(other)}).status_code == 403
