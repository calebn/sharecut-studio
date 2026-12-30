"""What a share link costs a long episode: made at once, and read once per change (#1449)."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from actors import HOST_PERSON
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    ChapterMarker,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import acting_as
from podcast_mcp.services import media
from podcast_mcp.services.app import ProjectWorkspace, workspace
from podcast_mcp.services.app.move_project import move_episode_folder
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.media import guest_proxy, proxy_media
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import render_lock_held
from podcast_mcp.util.workspace_admission import project_ref


@pytest.fixture
def episode(minimal_project: Path) -> Path:
    project = load_project(minimal_project)
    track = Track(id="host", label="Host", role=TrackRole.DIALOGUE)
    track.media = MediaAsset(path="raw/host.wav", duration_sec=2.0)
    project.tracks = [track]
    save_project(project, minimal_project)
    return minimal_project


@pytest.fixture
def encoded(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What a new link had encoded: ``uploaded`` while it was made, ``prepared`` after it."""
    done: list[str] = []
    monkeypatch.setattr(
        media, "ensure_and_upload_all_proxies", lambda ws: done.append("uploaded"), raising=False
    )
    monkeypatch.setattr(
        media,
        "prepare_guest_manifest",
        lambda path, project: done.append("prepared"),
        raising=False,
    )
    return done


def _link(ws: ProjectWorkspace, version: str, role: str, *, live: bool, prepare: bool) -> None:
    ShareService(ws).create(
        review_version_id=version,
        capabilities=capabilities_for_role(role),
        follow_latest=live,
        prepare=prepare,
    )


@pytest.mark.parametrize(
    ("bucket", "prepare", "live", "expected"),
    [
        (False, True, True, ["prepared"]),
        (False, False, True, []),
        (True, True, True, ["uploaded"]),
        # A published version is all its guest plays.
        (True, True, False, []),
        (False, True, False, []),
    ],
)
def test_a_new_link_encodes_only_what_its_guest_can_play(
    episode: Path, published_share, encoded, monkeypatch, bucket, prepare, live, expected
) -> None:
    ws, version, _ = published_share()
    monkeypatch.setattr(media, "has_object_store", lambda: bucket, raising=False)
    encoded.clear()
    _link(ws, version["id"], "viewer", live=live, prepare=prepare)
    assert encoded == expected


def test_studio_encodes_a_live_link_after_it_is_made(
    episode: Path, published_share, monkeypatch
) -> None:
    monkeypatch.setattr(proxy_media, "load_object_store_config", lambda config_path=None: None)
    published_share()
    host = TestClient(create_app(), client=("127.0.0.1", 50000))
    res = host.post("/api/shares", json={"path": str(episode), "role": "commenter"})
    assert res.status_code == 200, res.text
    guest_proxy._preparing[episode].join(30)
    project = load_project(episode)
    plan = guest_proxy.plan_guest(project, project.render.proxy_manifests[0])
    assert plan.all()
    for item in plan.all():
        assert guest_proxy.guest_chunk_file(project, item, 0).is_file()


def _guest(published_share, role: str) -> tuple[TestClient, str]:
    with acting_as(HOST_PERSON):
        _, _, share = published_share(capabilities=capabilities_for_role(role))
    return TestClient(create_app(), client=("203.0.113.9", 50000)), f"/api/review/{share['token']}"


@pytest.mark.parametrize("role", ["viewer", "editor"])
def test_a_guest_reads_the_project_once_while_it_stays_as_it_is(
    episode: Path, published_share, monkeypatch, role: str
) -> None:
    guest, link = _guest(published_share, role)
    opened: list[Path] = []
    real = workspace.open_project

    def open_project(path: Path):
        opened.append(path)
        return real(path)

    monkeypatch.setattr(workspace, "open_project", open_project)
    for _ in range(3):
        for tail in ("daw/meta", "approval", "daw/project", "project", "daw/document/state"):
            assert guest.get(f"{link}/{tail}").status_code == 200, tail
    assert len(opened) == 1

    changed = load_project(episode)
    changed.meta.name = "A new name"
    save_project(changed, episode)
    assert guest.get(f"{link}/project").json()["meta"]["name"] == "A new name"
    assert len(opened) == 2


def test_a_workspace_opened_to_read_changes_nothing_others_read(episode: Path) -> None:
    first, second = (ProjectWorkspace.open_to_read(episode) for _ in range(2))
    shared = first.project
    assert second.project is shared
    with pytest.raises(RuntimeError, match="opened to read"):
        first.save()

    changed = load_project(episode)
    changed.meta.name = "A new name"
    save_project(changed, episode)
    with first.transaction() as project:
        assert project.meta.name == "A new name"
    assert shared.meta.name != "A new name"
    assert second.project is shared


def test_a_folder_that_moved_away_and_back_is_read_again(
    episode: Path, published_share, tmp_path: Path
) -> None:
    guest, link = _guest(published_share, "editor")
    assert guest.get(f"{link}/daw/project").status_code == 200
    first = ProjectWorkspace.open_to_read(episode).project
    assert ProjectWorkspace.open_to_read(episode).project is first
    other = tmp_path / "other"
    other.mkdir()
    for project_file, parent in (
        (episode, other),
        (other / episode.parent.name / episode.name, episode.parent.parent),
    ):
        move_episode_folder(
            project_file, str(parent), jobs=None, caller_client_id=None, serve=lambda path: None
        )
    assert ProjectWorkspace.open_to_read(episode).project is not first
    assert guest.get(f"{link}/daw/project").status_code == 200
    assert guest.get(f"{link}/daw/meta").status_code == 200


@pytest.mark.parametrize("role", ["viewer", "commenter"])
def test_a_published_link_never_lists_the_live_chapters(
    episode: Path, published_share, role: str
) -> None:
    guest, link = _guest(published_share, role)
    project = load_project(episode)
    project.chapters = [ChapterMarker(title="Not published", time=0)]
    save_project(project, episode)
    assert "Not published" not in guest.get(f"{link}/feed").text
    assert load_project(episode).chapters


def test_the_background_preparation_lets_others_in(
    episode: Path, published_share, monkeypatch
) -> None:
    published_share()
    monkeypatch.setattr(guest_proxy, "_TURN_SEC", 0.0)
    monkeypatch.setattr(guest_proxy, "_YIELD_SEC", 0.0123)
    held: list[bool] = []

    def sleep(sec: float) -> None:
        if sec == guest_proxy._YIELD_SEC:
            held.append(render_lock_held(project))

    monkeypatch.setattr(guest_proxy.time, "sleep", sleep)
    project = load_project(episode)
    assert guest_proxy._prepare_in_turns(episode, project_ref(project))
    assert held and not any(held)


@pytest.mark.parametrize("code", ["proxy_inputs_changed", "bleed_restore_inputs_changed"])
def test_an_edit_during_the_preparation_starts_it_again(
    episode: Path, published_share, monkeypatch, code: str
) -> None:
    published_share()
    monkeypatch.setattr(guest_proxy, "_SETTLE_SEC", 0.0)
    plan = guest_proxy._current_plan
    tries: list[str] = []

    def edited_once(ws):
        tries.append(code)
        if len(tries) == 1:
            raise CodedValueError("Changed", code=code)
        return plan(ws)

    monkeypatch.setattr(guest_proxy, "_current_plan", edited_once)
    guest_proxy.prepare_guest_manifest(episode, load_project(episode))
    guest_proxy._preparing[episode].join(timeout=30)
    assert len(tries) == 2
    tries.clear()
    assert guest_proxy.guest_manifest(ProjectWorkspace.open(episode)).all()
    assert len(tries) == 2


def test_guests_of_another_episode_dont_wait_while_a_long_one_is_read(
    episode: Path, tmp_path: Path, monkeypatch
) -> None:
    other = tmp_path / "other" / episode.name
    other.parent.mkdir()
    other.write_bytes(episode.read_bytes())
    reading, go_on = threading.Event(), threading.Event()
    open_project = workspace.open_project

    def slow(path):
        if path == episode.resolve():
            reading.set()
            assert go_on.wait(30)
        return open_project(path)

    monkeypatch.setattr(workspace, "open_project", slow)
    with ThreadPoolExecutor(2) as pool:
        long_one = pool.submit(ProjectWorkspace.open_to_read, episode)
        assert reading.wait(30)
        try:
            pool.submit(ProjectWorkspace.open_to_read, other).result(timeout=20)
            assert not long_one.done()
        finally:
            go_on.set()
        long_one.result(timeout=30)
