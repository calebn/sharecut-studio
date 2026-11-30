"""Record links that only the share registry holds, and the room guard's leftovers (#2329).

A mint that stops between its registry claim and its ``shares.json`` write, or a sidecar
row lost since, leaves a link that still opens but that no host listing shows. Minting a
new room ends it with the earlier rooms. The room guard also covers a lone
``create_record_token`` (the CLI re-invite path), and a kind-less legacy row reads as a
review link, which neither waits for the guard nor counts as a record room.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import share as share_module
from podcast_mcp.services.collaboration.review_shares import list_shares, shares_path
from podcast_mcp.services.collaboration.share import (
    RecordStaleLinksError,
    ShareService,
    lookup_share,
)
from podcast_mcp.util.project_state import ProjectBusyError, record_room_lock_path
from test_record_room_cross_process import SMALL_TIMEOUT, _subprocess_holds
from test_share_restorable_revoke import (  # noqa: F401  (effects and the autouse fixtures)
    _review_share,
    _room,
    _seed,
    effects,
    project_writes,
    timers,
)


def _drop_sidecar_rows(ws: ProjectWorkspace, *tokens: str) -> None:
    """Remove the ``shares.json`` rows of ``tokens``, leaving their registry rows active."""
    ids = {str(row["id"]) for row in list_shares(ws.project) if row.get("token") in tokens}
    assert len(ids) == len(tokens)
    path = shares_path(ws.project)
    rows = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps([r for r in rows if r.get("id") not in ids]), encoding="utf-8")


def _strip_sidecar_kind(ws: ProjectWorkspace, token: str) -> None:
    """Make the ``shares.json`` row of ``token`` read like a legacy row written before kinds."""
    (share_id,) = [str(r["id"]) for r in list_shares(ws.project) if r.get("token") == token]
    path = shares_path(ws.project)
    rows = json.loads(path.read_text(encoding="utf-8"))
    for row in rows:
        if row.get("id") == share_id:
            row.pop("kind", None)
    path.write_text(json.dumps(rows), encoding="utf-8")


def _opens(token: str, kind: str) -> bool:
    try:
        lookup_share(token, kind=kind)
    except KeyError:
        return False
    return True


@pytest.mark.usefixtures("effects")
def test_a_new_room_ends_an_earlier_link_that_only_the_registry_holds(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _seed(minimal_project, sample_wav)
    first = _room(ws)
    _drop_sidecar_rows(ws, first["guest"]["token"])
    assert _opens(first["guest"]["token"], "record")

    second = ShareService(ws).create_record_room()

    assert not _opens(first["guest"]["token"], "record")
    assert not _opens(first["producer"]["token"], "record")
    assert _opens(second["guest"]["token"], "record")
    assert _opens(second["producer"]["token"], "record")


@pytest.mark.usefixtures("effects")
def test_a_room_whose_links_only_the_registry_holds_is_ended_by_a_new_room(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _seed(minimal_project, sample_wav)
    first = _room(ws)
    _drop_sidecar_rows(ws, first["guest"]["token"], first["producer"]["token"])

    second = ShareService(ws).create_record_room()

    assert not _opens(first["guest"]["token"], "record")
    assert not _opens(first["producer"]["token"], "record")
    assert _opens(second["guest"]["token"], "record")


@pytest.mark.usefixtures("effects")
def test_a_registry_only_link_that_cannot_be_ended_is_reported_stale(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    ws = _seed(minimal_project, sample_wav)
    first = _room(ws)
    _drop_sidecar_rows(ws, first["guest"]["token"], first["producer"]["token"])

    def refuse(workspace: Path, token: str) -> bool:
        raise OSError("registry is read-only")

    end = share_module.end_registry_only_share
    monkeypatch.setattr(share_module, "end_registry_only_share", refuse)

    with pytest.raises(RecordStaleLinksError) as raised:
        ShareService(ws).create_record_room()

    assert raised.value.stale_session_ids == [first["session_id"]]
    assert _opens(first["guest"]["token"], "record")
    monkeypatch.setattr(share_module, "end_registry_only_share", end)
    ShareService(ws).revoke_room(first["session_id"])
    assert not _opens(first["guest"]["token"], "record")


@pytest.mark.usefixtures("effects")
def test_a_new_room_leaves_a_review_link_that_only_the_registry_holds(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _seed(minimal_project, sample_wav)
    review = _review_share(ws)
    _drop_sidecar_rows(ws, review["token"])

    ShareService(ws).create_record_room()

    assert _opens(review["token"], "review")


@pytest.mark.usefixtures("effects")
def test_a_kind_less_legacy_row_is_a_review_link_to_the_room_guard(
    minimal_project, sample_wav, tmp_workspace, tmp_path, monkeypatch
):
    ws = _seed(minimal_project, sample_wav)
    legacy = _review_share(ws)
    _strip_sidecar_kind(ws, legacy["token"])
    monkeypatch.setattr(share_module, "RECORD_ROOM_LOCK_TIMEOUT_SEC", SMALL_TIMEOUT)

    room = ShareService(ws).create_record_room()
    assert _opens(legacy["token"], "review")
    assert _opens(room["guest"]["token"], "record")

    lock_path = record_room_lock_path(Path(ws.project.workspace_dir))
    with _subprocess_holds(lock_path, tmp_path):
        assert ShareService(ws).revoke(legacy["token"])["revoked"] is True
    assert not _opens(legacy["token"], "review")


@pytest.mark.usefixtures("effects")
def test_a_lone_record_token_mint_waits_for_the_room_guard(
    minimal_project, sample_wav, tmp_workspace, tmp_path, monkeypatch
):
    ws = _seed(minimal_project, sample_wav)
    room = _room(ws)
    before = {r["id"] for r in list_shares(ws.project)}
    lock_path = record_room_lock_path(Path(ws.project.workspace_dir))
    monkeypatch.setattr(share_module, "RECORD_ROOM_LOCK_TIMEOUT_SEC", SMALL_TIMEOUT)

    with _subprocess_holds(lock_path, tmp_path) as release:
        with pytest.raises(ProjectBusyError):
            ShareService(ws).create_record_token(role="guest", session_id=room["session_id"])
        assert {r["id"] for r in list_shares(ws.project)} == before
        release()
        guest = ShareService(ws).create_record_token(role="guest", session_id=room["session_id"])

    assert lookup_share(guest["token"], kind="record")["session_id"] == room["session_id"]


def test_the_room_guard_waits_thirty_seconds_by_default():
    assert share_module.RECORD_ROOM_LOCK_TIMEOUT_SEC == 30.0
