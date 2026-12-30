from __future__ import annotations

import io
import json
import os
import re
import time
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.middleware_security_headers import SecurityHeadersMiddleware
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.util.coded_error import guest_message_for_code
from podcast_mcp.util.proxy_paths import RELAYED_REQUEST_HEADER
from test_stored_project import _workspace

LOOPBACK = ("127.0.0.1", 50000)
ROUTE = "/api/project/file"
DISPOSITION = re.compile(r'^attachment; filename="([A-Za-z0-9._-]+-\d{4}-\d{2}-\d{2}-\d{4}\.zip)"$')


def _host() -> TestClient:
    return TestClient(create_app(), client=LOOPBACK)


def test_the_route_sets_nosniff_itself_not_only_through_the_global_middleware(
    minimal_project: Path,
) -> None:
    app = create_app()
    app.user_middleware = [m for m in app.user_middleware if m.cls is not SecurityHeadersMiddleware]
    app.middleware_stack = None

    res = TestClient(app, client=LOOPBACK).get(ROUTE, params={"path": str(minimal_project)})

    assert res.status_code == 200
    assert res.headers["cache-control"] == "no-store"
    assert res.headers["x-content-type-options"] == "nosniff"


def test_the_host_gets_a_named_zip_holding_the_project_as_saved(minimal_project: Path) -> None:
    saved = json.loads(minimal_project.read_bytes())
    stamp = time.mktime((2026, 3, 9, 14, 5, 0, 0, 0, -1))
    os.utime(minimal_project, (stamp, stamp))

    res = _host().get(ROUTE, params={"path": str(minimal_project)})

    assert res.status_code == 200
    with zipfile.ZipFile(io.BytesIO(res.content)) as archive:
        assert json.loads(archive.read(EPISODE_PROJECT_FILENAME)) == saved
    assert res.headers["content-type"] == "application/zip"
    assert res.headers["cache-control"] == "no-store"
    assert res.headers["x-content-type-options"] == "nosniff"
    named = DISPOSITION.match(res.headers["content-disposition"])
    assert named is not None
    filename = named.group(1)
    assert filename != EPISODE_PROJECT_FILENAME
    assert filename.startswith(f"{minimal_project.parent.name}-")
    assert filename.endswith("-2026-03-09-1405.zip")


def test_a_folder_with_unsafe_characters_keeps_its_letters(
    tmp_path: Path, minimal_project: Path
) -> None:
    odd = tmp_path / "My show: ep 1 é"
    odd.mkdir()
    copy = odd / EPISODE_PROJECT_FILENAME
    copy.write_bytes(minimal_project.read_bytes())

    res = _host().get(ROUTE, params={"path": str(copy)})

    assert res.status_code == 200
    ascii_name, name = res.headers["content-disposition"].split("; filename*=utf-8''")
    assert DISPOSITION.match(ascii_name) is not None
    assert unquote(name).startswith("My-show-ep-1-é-")


def test_a_relayed_request_is_refused(minimal_project: Path) -> None:
    relayed = TestClient(create_app(), client=LOOPBACK, headers={RELAYED_REQUEST_HEADER: "1"})

    res = relayed.get(ROUTE, params={"path": str(minimal_project)})

    assert res.status_code == 403
    assert res.json() == {"detail": guest_message_for_code("authz_denied")}
    assert res.headers["X-Sharecut-Error-Code"] == "authz_denied"


def test_a_file_that_is_not_the_episode_file_is_refused(minimal_project: Path) -> None:
    notes = minimal_project.parent / "notes.json"
    notes.write_text('{"secret": true}')

    res = _host().get(ROUTE, params={"path": str(notes)})

    assert res.status_code == 400
    assert res.headers["X-Sharecut-Error-Code"] == "project_path_invalid"
    assert b"secret" not in res.content


def test_a_link_named_episode_sharecut_that_points_elsewhere_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / "private.txt"
    target.write_text("not a project")
    folder = tmp_path / "ep"
    folder.mkdir()
    link = folder / EPISODE_PROJECT_FILENAME
    try:
        link.symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")

    res = _host().get(ROUTE, params={"path": str(link)})

    assert res.status_code == 400
    assert b"not a project" not in res.content


def _fail_opening_the_episode_file(monkeypatch: pytest.MonkeyPatch, error: OSError) -> None:
    real_open = Path.open

    def failing_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self.name == EPISODE_PROJECT_FILENAME:
            raise error
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", failing_open)


def test_a_file_that_cannot_be_read_is_a_coded_server_error(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _host()
    _fail_opening_the_episode_file(monkeypatch, PermissionError("denied"))

    res = client.get(ROUTE, params={"path": str(minimal_project)})

    assert res.status_code == 500
    assert res.headers["X-Sharecut-Error-Code"] == "project_file_unreadable"
    assert str(minimal_project) not in res.text


def test_a_file_that_vanishes_after_the_check_is_not_found(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _host()
    _fail_opening_the_episode_file(monkeypatch, FileNotFoundError("gone"))

    res = client.get(ROUTE, params={"path": str(minimal_project)})

    assert res.status_code == 404
    assert res.headers["X-Sharecut-Error-Code"] == "project_not_found"


def test_the_name_carries_the_time_of_the_bytes_that_were_read(minimal_project: Path) -> None:
    stamp = time.mktime((2026, 3, 9, 14, 5, 0, 0, 0, -1))
    os.utime(minimal_project, (stamp, stamp))

    res = _host().get(ROUTE, params={"path": str(minimal_project)})

    assert res.headers["content-disposition"].endswith('-2026-03-09-1405.zip"')


def test_a_missing_file_is_not_found(tmp_path: Path) -> None:
    res = _host().get(ROUTE, params={"path": str(tmp_path / EPISODE_PROJECT_FILENAME)})

    assert res.status_code == 404
    assert res.headers["X-Sharecut-Error-Code"] == "project_not_found"


def test_a_pinned_server_refuses_another_project(minimal_project: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    other_file = other / EPISODE_PROJECT_FILENAME
    other_file.write_bytes(minimal_project.read_bytes())
    pinned = TestClient(create_app(served_project=minimal_project), client=LOOPBACK)

    assert pinned.get(ROUTE, params={"path": str(minimal_project)}).status_code == 200
    res = pinned.get(ROUTE, params={"path": str(other_file)})

    assert res.status_code == 403
    assert res.headers["X-Sharecut-Error-Code"] == "project_path_not_allowed"


def test_the_get_renames_and_adopts_nothing(tmp_path: Path, minimal_project: Path) -> None:
    folder = tmp_path / "legacy"
    folder.mkdir()
    legacy = folder / ("episode.project" + ".json")
    legacy.write_bytes(minimal_project.read_bytes())
    before = sorted(p.name for p in folder.iterdir())

    res = _host().get(ROUTE, params={"path": str(legacy)})

    assert res.status_code == 400
    assert sorted(p.name for p in folder.iterdir()) == before
    assert legacy.read_bytes() == minimal_project.read_bytes()


def test_a_good_read_changes_nothing_on_disk(minimal_project: Path) -> None:
    folder = minimal_project.parent
    before = {p.name: p.stat().st_mtime_ns for p in folder.iterdir() if p.is_file()}

    res = _host().get(ROUTE, params={"path": str(minimal_project)})

    assert res.status_code == 200
    after = {p.name: p.stat().st_mtime_ns for p in folder.iterdir() if p.is_file()}
    assert after == before


@pytest.mark.unscoped_ok
def test_the_download_opens_from_an_empty_folder_with_every_word(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    words = ws.project.transcripts[0].words
    words[0].text = "Sweeper"
    ws.save()
    saved = load_project(ws.path)

    res = _host().get(ROUTE, params={"path": str(ws.path)})

    assert res.status_code == 200
    restored = tmp_path / "restored"
    with zipfile.ZipFile(io.BytesIO(res.content)) as archive:
        archive.extractall(restored)
    opened = load_project(restored / EPISODE_PROJECT_FILENAME)
    assert opened.transcripts[0].words[0].text == "Sweeper"
    assert opened.transcript_data == saved.transcript_data
    assert len(list((restored / "objects").iterdir())) == 3


@pytest.mark.unscoped_ok
def test_a_project_with_a_missing_blob_gives_no_download(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    next((ws.path.parent / "objects").iterdir()).unlink()

    res = _host().get(ROUTE, params={"path": str(ws.path)})

    assert res.status_code >= 400
    assert res.headers["X-Sharecut-Error-Code"] == "project_unreadable"
