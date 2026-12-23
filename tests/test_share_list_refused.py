"""``shares.json`` is there but refuses to open: busy, never an empty list (#1449).

Windows refuses a file for the moment another program holds it. Read as an empty list, it
once dropped every other link, showed a room as ended while its links still opened, let
anyone into a restricted link and called shared media unused.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project
from podcast_mcp.services.collaboration import review_shares, share_rows
from podcast_mcp.services.collaboration.review_shares import (
    list_shares,
    repair_listen_sidecar,
    shares_path,
)
from podcast_mcp.services.collaboration.share import (
    RecordStaleLinksError,
    ShareService,
    lookup_share,
)
from podcast_mcp.services.collaboration.share_registry import get_share_registry
from podcast_mcp.services.media.review_media import delete_object_store_object_if_unused
from podcast_mcp.util.workspace_admission import WorkspaceBusyError
from test_record_room_registry_only import _drop_sidecar_rows, _opens
from test_share_restorable_revoke import (  # noqa: F401  (the autouse fixtures)
    _review_share,
    _room,
    _seed,
    effects,
    project_writes,
    timers,
)

pytestmark = pytest.mark.usefixtures("effects")


@contextmanager
def _refused(monkeypatch: pytest.MonkeyPatch, *, after: int = 0) -> Iterator[None]:
    """Refuse every read of the list but the first *after*."""
    real = share_rows.read_text_shared
    reads = 0

    def read(path: Path, **kwargs: float) -> str:
        nonlocal reads
        reads += 1
        if reads <= after:
            return real(path, **kwargs)
        raise PermissionError(13, "Permission denied", str(path))

    with monkeypatch.context() as patch:
        patch.setattr(share_rows, "read_text_shared", read)
        yield


@pytest.mark.parametrize("after", range(8))
@pytest.mark.parametrize("window", [None, 30.0])
@pytest.mark.parametrize("saved", [True, False])
def test_ending_a_room_never_reads_as_done_while_a_link_opens(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, window, saved, after
):
    ws = _seed(minimal_project, sample_wav)
    room = _room(ws)
    tokens = [room["guest"]["token"], room["producer"]["token"]]
    if not saved:
        _drop_sidecar_rows(ws, *tokens)

    def end() -> None:
        ShareService(ws).revoke_room(room["session_id"], restorable_for=window)

    with _refused(monkeypatch, after=after):
        try:
            end()
            busy = False
        except WorkspaceBusyError:
            busy = True
    if not busy:
        assert not any(_opens(token, "record") for token in tokens)
    if after == 0:
        assert busy
        assert all(_opens(token, "record") for token in tokens)
    if any(_opens(token, "record") for token in tokens):
        end()
    assert not any(_opens(token, "record") for token in tokens)


@contextmanager
def _unsaved(monkeypatch: pytest.MonkeyPatch, *, after: int = 0) -> Iterator[None]:
    """The list opens, but every save of it is refused but the first *after*."""
    real = share_rows.save_rows
    saves = 0

    def save(path: Path, rows: list[dict[str, Any]]) -> None:
        nonlocal saves
        saves += 1
        if saves > after:
            raise PermissionError(13, "Permission denied", str(path))
        real(path, rows)

    with monkeypatch.context() as patch:
        patch.setattr(review_shares, "save_rows", save)
        yield


def test_ending_a_room_whose_list_cannot_be_saved_says_so(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed(minimal_project, sample_wav)
    room = _room(ws)

    with _unsaved(monkeypatch), pytest.raises(PermissionError):
        ShareService(ws).revoke_room(room["session_id"])
    assert _opens(room["guest"]["token"], "record")


def test_a_room_whose_second_link_cannot_be_saved_leaves_no_open_link(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed(minimal_project, sample_wav)
    key = str(ws.project.workspace_path().resolve())
    with _unsaved(monkeypatch, after=1), pytest.raises(PermissionError):
        _room(ws)
    assert get_share_registry().list_active_for_workspace(key) == []


def test_a_restricted_link_asks_for_sign_in_when_the_list_cannot_be_saved(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed(minimal_project, sample_wav)
    token = _review_share(ws)["token"]
    path = shares_path(ws.project)
    rows = [{**row, "require_sign_in": True} for row in share_rows.read_rows(path)]
    share_rows.save_rows(path, rows)
    monkeypatch.setattr(get_share_registry(), "touch_last_used", lambda _token: "2026-12-23")
    with _unsaved(monkeypatch):
        assert lookup_share(token, kind="review")["require_sign_in"] is True


@pytest.mark.parametrize("after", range(1, 12))
def test_a_room_that_fails_half_way_leaves_no_open_link(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, after
):
    ws = _seed(minimal_project, sample_wav)
    key = str(ws.project.workspace_path().resolve())
    with _refused(monkeypatch, after=after):
        try:
            made = _room(ws)
        except WorkspaceBusyError:
            made = None
        except RecordStaleLinksError as exc:
            made = exc.room  # The room is ready; the check for earlier rooms was busy.
    active = {str(row["token"]) for row in get_share_registry().list_active_for_workspace(key)}
    assert active == ({made["guest"]["token"], made["producer"]["token"]} if made else set())


def test_a_restricted_link_stays_shut_and_the_guest_reads_busy(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed(minimal_project, sample_wav)
    link = _review_share(ws)
    token = link["token"]
    with _refused(monkeypatch):
        with pytest.raises(WorkspaceBusyError):
            lookup_share(token, kind="review")
        answer = TestClient(create_app()).get(f"/api/review/{token}/project")
    assert answer.status_code == 503
    assert answer.headers["X-Sharecut-Error-Code"] == "project_busy"
    assert TestClient(create_app()).get(f"/api/review/{token}/project").status_code == 200


def test_a_record_guest_stays_in_while_the_list_is_busy(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    """Nothing in the list decides who may open a record link."""
    room = _room(_seed(minimal_project, sample_wav))
    with _refused(monkeypatch):
        row = lookup_share(room["guest"]["token"], kind="record")
    assert row["role"] == "guest"


def test_media_that_a_link_may_still_use_is_kept(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed(minimal_project, sample_wav)
    _review_share(ws)
    ws.reload()
    version = ws.project.review.versions[0]
    version.object_store_key = "review/mix.mp3"

    deleted: list[str] = []
    store = SimpleNamespace(delete_object=deleted.append)

    with _refused(monkeypatch), pytest.raises(WorkspaceBusyError):
        delete_object_store_object_if_unused(ws, version.id, object_store=store)  # type: ignore[arg-type]
    assert deleted == []


def test_healing_a_listen_row_keeps_the_other_rows(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed(minimal_project, sample_wav)
    link = _review_share(ws)
    before = shares_path(ws.project).read_bytes()
    row = dict(
        get_share_registry().get_active(link["token"]) or {}, id="other", deliver_listen=True
    )
    with _refused(monkeypatch), pytest.raises(WorkspaceBusyError):
        repair_listen_sidecar(ws.project.workspace_path(), [row])  # type: ignore[list-item]
    assert shares_path(ws.project).read_bytes() == before
    assert [r["token"] for r in list_shares(load_project(ws.path))] == [link["token"]]
