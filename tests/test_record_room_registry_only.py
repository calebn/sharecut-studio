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
from podcast_mcp.services.collaboration import share_room_revoke, share_service_base
from podcast_mcp.services.collaboration.review_shares import list_shares, shares_path
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_access import lookup_share
from podcast_mcp.services.collaboration.share_present import present_share
from podcast_mcp.services.collaboration.share_record_mint import RecordStaleLinksError
from podcast_mcp.util.project_state import ProjectBusyError, record_room_lock_path
from share_patches import patch_share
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

    end = share_room_revoke.end_registry_only_share
    patch_share(monkeypatch, "end_registry_only_share", refuse)

    with pytest.raises(RecordStaleLinksError) as raised:
        ShareService(ws).create_record_room()

    assert raised.value.stale_session_ids == [first["session_id"]]
    assert _opens(first["guest"]["token"], "record")
    patch_share(monkeypatch, "end_registry_only_share", end)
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
    patch_share(monkeypatch, "RECORD_ROOM_LOCK_TIMEOUT_SEC", SMALL_TIMEOUT)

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
    patch_share(monkeypatch, "RECORD_ROOM_LOCK_TIMEOUT_SEC", SMALL_TIMEOUT)

    with _subprocess_holds(lock_path, tmp_path) as release:
        with pytest.raises(ProjectBusyError):
            ShareService(ws).create_record_token(role="guest", session_id=room["session_id"])
        assert {r["id"] for r in list_shares(ws.project)} == before
        release()
        guest = ShareService(ws).create_record_token(role="guest", session_id=room["session_id"])

    assert lookup_share(guest["token"], kind="record")["session_id"] == room["session_id"]


def test_the_room_guard_waits_thirty_seconds_by_default():
    assert share_service_base.RECORD_ROOM_LOCK_TIMEOUT_SEC == 30.0


@pytest.mark.usefixtures("effects")
@pytest.mark.parametrize("restorable_for", [None, 60.0])
def test_ending_a_room_ends_its_link_that_only_the_registry_holds(
    minimal_project, sample_wav, tmp_workspace, restorable_for
):
    ws = _seed(minimal_project, sample_wav)
    room = _room(ws)
    _drop_sidecar_rows(ws, room["guest"]["token"])

    out = ShareService(ws).revoke_room(room["session_id"], restorable_for=restorable_for)

    assert set(out["revoked"]) == {room["guest"]["token"], room["producer"]["token"]}
    assert not _opens(room["guest"]["token"], "record")
    assert not _opens(room["producer"]["token"], "record")
    if restorable_for is not None:
        # The producer link comes back; the guest link had no row to restore it from.
        back = ShareService(ws).restore_room(room["session_id"])
        assert back["restored"] == [room["producer"]["token"]]
        assert _opens(room["producer"]["token"], "record")
        assert not _opens(room["guest"]["token"], "record")


@pytest.mark.parametrize("restorable_for", [None, 60.0])
def test_ending_a_room_whose_links_only_the_registry_holds(
    minimal_project,
    sample_wav,
    tmp_workspace,
    request,
    restorable_for,
):
    mocks = request.getfixturevalue("effects")
    ws = _seed(minimal_project, sample_wav)
    room = _room(ws)
    _drop_sidecar_rows(ws, room["guest"]["token"], room["producer"]["token"])

    out = ShareService(ws).revoke_room(room["session_id"], restorable_for=restorable_for)

    assert set(out["revoked"]) == {room["guest"]["token"], room["producer"]["token"]}
    assert "restorable_until" not in out
    assert not _opens(room["guest"]["token"], "record")
    assert not _opens(room["producer"]["token"], "record")
    mocks["summary"].assert_called_once()


@pytest.mark.usefixtures("effects")
def test_ending_an_unknown_room_still_raises(minimal_project, sample_wav, tmp_workspace):
    ws = _seed(minimal_project, sample_wav)
    _room(ws)
    for restorable_for in (None, 60.0):
        with pytest.raises(KeyError):
            ShareService(ws).revoke_room("000000000000", restorable_for=restorable_for)


@pytest.mark.usefixtures("effects")
def test_a_restorable_end_counts_the_links_undo_cannot_restore(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _seed(minimal_project, sample_wav)
    room = _room(ws)
    _drop_sidecar_rows(ws, room["guest"]["token"])

    out = ShareService(ws).revoke_room(room["session_id"], restorable_for=60.0)

    assert out["not_restorable"] == 1
    assert room["guest"]["token"] in out["revoked"]  # in revoked, never as a separate list


@pytest.mark.usefixtures("effects")
def test_a_normal_room_end_has_nothing_unrestorable(minimal_project, sample_wav, tmp_workspace):
    ws = _seed(minimal_project, sample_wav)
    room = _room(ws)

    out = ShareService(ws).revoke_room(room["session_id"], restorable_for=60.0)

    assert out["not_restorable"] == 0


@pytest.mark.usefixtures("effects")
def test_a_room_of_registry_only_links_reports_them_without_a_window(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _seed(minimal_project, sample_wav)
    room = _room(ws)
    _drop_sidecar_rows(ws, room["guest"]["token"], room["producer"]["token"])

    out = ShareService(ws).revoke_room(room["session_id"], restorable_for=60.0)

    assert "restorable_until" not in out
    assert out["not_restorable"] == 2


@pytest.mark.usefixtures("effects")
def test_a_retried_restorable_end_still_reports_the_count(
    minimal_project, sample_wav, tmp_workspace
):
    ws = _seed(minimal_project, sample_wav)
    room = _room(ws)
    _drop_sidecar_rows(ws, room["guest"]["token"])
    service = ShareService(ws)
    first = service.revoke_room(room["session_id"], restorable_for=60.0)

    again = service.revoke_room(room["session_id"], restorable_for=60.0)

    assert first["not_restorable"] == 1
    assert again["not_restorable"] == 1
    assert again["revoked"] == [room["producer"]["token"]]  # the parked tokens only
    rows = [r for r in list_shares(ws.project) if r.get("session_id") == room["session_id"]]
    assert rows and all("room_not_restorable" not in present_share(r) for r in rows)


@pytest.mark.usefixtures("effects")
def test_restoring_clears_the_stored_count(minimal_project, sample_wav, tmp_workspace):
    ws = _seed(minimal_project, sample_wav)
    room = _room(ws)
    _drop_sidecar_rows(ws, room["guest"]["token"])
    service = ShareService(ws)
    service.revoke_room(room["session_id"], restorable_for=60.0)
    assert any(r.get("room_not_restorable") == 1 for r in list_shares(ws.project))

    service.restore_room(room["session_id"])

    assert not any("room_not_restorable" in r for r in list_shares(ws.project))
    # An End after the Undo starts clean: the guest link is gone, the count is 0.
    again = service.revoke_room(room["session_id"], restorable_for=60.0)
    assert again["not_restorable"] == 0


@pytest.mark.usefixtures("effects")
def test_a_final_revoke_omits_the_count(minimal_project, sample_wav, tmp_workspace):
    ws = _seed(minimal_project, sample_wav)
    room = _room(ws)
    _drop_sidecar_rows(ws, room["guest"]["token"])

    out = ShareService(ws).revoke_room(room["session_id"])

    assert "not_restorable" not in out
    assert room["guest"]["token"] in out["revoked"]
