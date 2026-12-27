"""``shares.json`` is there but refuses to open: busy, never an empty list (#1449).

Windows refuses a file for the moment another program holds it. Read as an empty list, it
once dropped every other link, showed a room as ended while its links still opened, let
anyone into a restricted link and called shared media unused.
"""

from __future__ import annotations

import multiprocessing
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from filelock import Timeout

from podcast_mcp.gui.routes.review_share import GuestWsClose, _recheck_review_ws
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project
from podcast_mcp.services.collaboration import review_shares, share_rows
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_shares import (
    create_share,
    drop_share,
    end_registry_only_share,
    list_shares,
    registry_only_shares,
    repair_listen_sidecar,
    revoke_share,
    shares_path,
    sidecar_share,
    touch_share_last_used,
    update_sidecar_share_pause,
)
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_access import lookup_share
from podcast_mcp.services.collaboration.share_record_mint import RecordStaleLinksError
from podcast_mcp.services.collaboration.share_registry import (
    get_share_registry,
    reset_share_registry_for_tests,
)
from podcast_mcp.services.collaboration.share_rows import ShareSidecarCorruptError
from podcast_mcp.services.media.review_media import delete_object_store_object_if_unused
from podcast_mcp.util.coded_error import guest_message_for_code
from podcast_mcp.util.file_locks import hold_shared_file_lock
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


@pytest.mark.parametrize(
    "corrupt_payload",
    [
        b"",
        b"{bad",
        b"[",
        b"{}",
        b'"not-a-list"',
        b"null",
        b"[123]",
        b'[{"id": "1", "note": "\xe2\x80',
        b"\xff\xfe",
    ],
)
def test_corrupt_sidecar_fails_closed_without_clobbering_or_deleting_media(
    minimal_project, sample_wav, corrupt_payload, monkeypatch
):
    ws = _seed(minimal_project, sample_wav)
    link = _review_share(ws)
    ws.reload()
    version = ws.project.review.versions[0]
    version.object_store_key = "review/mix.mp3"
    monkeypatch.setattr(get_share_registry(), "touch_last_used", lambda _token: "2026-12-27")

    path = shares_path(ws.project)
    rows = [
        {**row, "general_access": "restricted", "require_sign_in": True}
        for row in share_rows.read_rows(path)
    ]
    share_rows.save_rows(path, rows)
    valid_bytes = path.read_bytes()
    path.write_bytes(corrupt_payload)
    workspace = ws.project.workspace_path()
    reg_row = get_share_registry().get_active(link["token"])
    assert reg_row is not None

    with pytest.raises(ShareSidecarCorruptError) as raised:
        share_rows.read_rows(path)
    assert raised.value.code == "share_sidecar_corrupt"
    assert isinstance(raised.value, ValueError)

    with pytest.raises(ShareSidecarCorruptError):
        list_shares(ws.project)
    with pytest.raises(ShareSidecarCorruptError):
        sidecar_share(workspace, str(link["id"]))
    with pytest.raises(ShareSidecarCorruptError):
        registry_only_shares(workspace)
    with pytest.raises(ShareSidecarCorruptError):
        end_registry_only_share(workspace, link["token"])
    with pytest.raises(ShareSidecarCorruptError):
        create_share(ws.project, review_version_id=version.id)
    with pytest.raises(ShareSidecarCorruptError):
        revoke_share(ws.project, link["token"])
    with pytest.raises(ShareSidecarCorruptError):
        repair_listen_sidecar(workspace, cast(Any, [{**reg_row, "deliver_listen": True}]))
    with pytest.raises(ShareSidecarCorruptError):
        touch_share_last_used(ws.project, link["token"])
    with pytest.raises(ShareSidecarCorruptError):
        update_sidecar_share_pause(workspace, str(link["id"]), paused=True, paused_at="2026-12-27")

    deleted: list[str] = []
    store = SimpleNamespace(delete_object=deleted.append)
    with pytest.raises(ShareSidecarCorruptError):
        delete_object_store_object_if_unused(ws, version.id, object_store=cast(Any, store))
    assert deleted == []

    # Restricted review share lookup, HTTP boundary, and live WS recheck must all fail closed.
    with pytest.raises(ShareSidecarCorruptError):
        lookup_share(link["token"], kind="review")
    answer = TestClient(create_app()).get(f"/api/review/{link['token']}/project")
    assert answer.status_code != 200
    assert answer.headers["X-Sharecut-Error-Code"] == "share_sidecar_corrupt"
    assert answer.json() == {"detail": guest_message_for_code("share_sidecar_corrupt")}

    ws_conn = cast(Any, SimpleNamespace(headers={}))
    ws_result = _recheck_review_ws(ws_conn, link["token"])
    assert ws_result == GuestWsClose(4403, guest_message_for_code("share_sidecar_corrupt"))

    # Corrupt bytes stay untouched so a human repair recovers the existing rows.
    assert path.read_bytes() == corrupt_payload
    path.write_bytes(valid_bytes)
    assert [r["token"] for r in list_shares(load_project(ws.path))] == [link["token"]]


def test_drop_share_still_releases_claim_when_sidecar_is_corrupt(minimal_project, sample_wav):
    ws = _seed(minimal_project, sample_wav)
    room = _room(ws)
    guest_token = room["guest"]["token"]
    path = shares_path(ws.project)
    corrupt_bytes = b'[{"id": "1", "note": "\xe2\x80'
    path.write_bytes(corrupt_bytes)

    assert drop_share(ws.project, guest_token) is True
    assert get_share_registry().get_active(guest_token) is None
    assert path.read_bytes() == corrupt_bytes


def _spawn_create_share_worker(
    project_file: str,
    version_id: str,
    registry_path: str,
    ready: Any,
    go: Any,
    out_queue: Any,
) -> None:
    os.environ["PODCAST_SHARE_REGISTRY"] = registry_path
    reset_share_registry_for_tests()
    proj = load_project(Path(project_file))
    ready.set()
    if not go.wait(20):
        raise TimeoutError("parent did not release barrier")
    row = create_share(proj, review_version_id=version_id)
    out_queue.put((str(row["id"]), str(row["token"])))


def _spawn_hold_lock_worker(lock_path: str, ready: Any, release: Any) -> None:
    with hold_shared_file_lock(Path(lock_path), timeout=5):
        ready.set()
        if not release.wait(20):
            raise TimeoutError("parent did not release lock")


def test_sidecar_mutations_respect_cross_process_lock_and_timeout(
    minimal_project, sample_wav, monkeypatch
):
    ws = _seed(minimal_project, sample_wav)
    link = _review_share(ws)
    version_id = ws.project.review.versions[0].id
    workspace = ws.project.workspace_path()
    sidecar = shares_path(ws.project)
    lock_file = sidecar.with_name("shares.json.lock")
    before = sidecar.read_bytes()
    reg_row = get_share_registry().get_active(link["token"])
    assert reg_row is not None

    monkeypatch.setattr(share_rows, "_SIDECAR_LOCK_TIMEOUT_SEC", 0.05)
    monkeypatch.setattr(get_share_registry(), "touch_last_used", lambda _token: "2026-12-27")

    ctx = multiprocessing.get_context("spawn")
    ready, release = ctx.Event(), ctx.Event()
    holder = ctx.Process(
        target=_spawn_hold_lock_worker,
        args=(str(lock_file), ready, release),
    )
    holder.start()
    try:
        assert ready.wait(20)
        with pytest.raises(Timeout):
            create_share(ws.project, review_version_id=version_id)
        with pytest.raises(Timeout):
            revoke_share(ws.project, link["token"])
        with pytest.raises(Timeout):
            repair_listen_sidecar(workspace, cast(Any, [{**reg_row, "deliver_listen": True}]))
        with pytest.raises(Timeout):
            end_registry_only_share(workspace, link["token"])
        with pytest.raises(Timeout):
            update_sidecar_share_pause(workspace, str(link["id"]), paused=True, paused_at="2026")
        with pytest.raises(Timeout):
            touch_share_last_used(ws.project, link["token"])
        # drop_share logs and still releases the registry claim without clobbering shares.json.
        assert drop_share(ws.project, link["token"]) is True
        assert sidecar.read_bytes() == before
    finally:
        release.set()
        holder.join(20)
        if holder.is_alive():
            holder.kill()
    assert holder.exitcode == 0


def _spawn_nonblocking_lock_probe(lock_path: str, out_queue: Any) -> None:
    try:
        with hold_shared_file_lock(Path(lock_path), timeout=0):
            out_queue.put("acquired")
    except Timeout:
        out_queue.put("timeout")


def test_sidecar_lock_serializes_concurrent_processes_without_dropping_rows(
    minimal_project, sample_wav
):
    ws = _seed(minimal_project, sample_wav)
    version_id = str(ReviewService(ws).publish(label="v1")["id"])
    registry_path = os.environ["PODCAST_SHARE_REGISTRY"]
    ctx = multiprocessing.get_context("spawn")
    sidecar = shares_path(ws.project)
    lock_file = sidecar.with_name("shares.json.lock")

    # 1. Cross-process lock blocks external writers while a sidecar RMW is in progress.
    with hold_shared_file_lock(lock_file, timeout=5):
        probe_queue = ctx.Queue()
        probe = ctx.Process(
            target=_spawn_nonblocking_lock_probe,
            args=(str(lock_file), probe_queue),
        )
        probe.start()
        try:
            probe.join(20)
            assert probe.exitcode == 0
            assert probe_queue.get(timeout=5) == "timeout"
        finally:
            if probe.is_alive():
                probe.kill()

    # 2. Simultaneous multi-process share creation preserves every row in shares.json.
    worker_count = 3
    ready_events = [ctx.Event() for _ in range(worker_count)]
    go = ctx.Event()
    out_queue = ctx.Queue()
    workers = [
        ctx.Process(
            target=_spawn_create_share_worker,
            args=(str(ws.path), version_id, registry_path, ready_events[i], go, out_queue),
        )
        for i in range(worker_count)
    ]
    for w in workers:
        w.start()
    try:
        for ev in ready_events:
            assert ev.wait(20)
        go.set()
        for w in workers:
            w.join(20)
            assert w.exitcode == 0
    finally:
        go.set()
        for w in workers:
            if w.is_alive():
                w.kill()

    created = [out_queue.get(timeout=5) for _ in range(worker_count)]
    expected_ids = {share_id for share_id, _ in created}
    expected_tokens = {token for _, token in created}
    assert len(expected_ids) == worker_count

    persisted = share_rows.read_rows(sidecar)
    assert {str(r["id"]) for r in persisted} == expected_ids
    listed = list_shares(load_project(ws.path))
    assert {str(r["id"]) for r in listed} == expected_ids
    assert {str(r["token"]) for r in listed} == expected_tokens
