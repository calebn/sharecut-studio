"""A guest's video that comes straight to the host, with no bucket (#6041)."""

from __future__ import annotations

import errno
import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import anyio
import pytest
from fastapi.testclient import TestClient
from tests.fake_s3_server import put_url
from tests.test_record_landing import _ack_pcm, _cmd, _noise_pcm
from tests.video_guest_fixtures import (
    MIB,
    VideoRoom,
    padded_mp4,
    pieces,
    presign_body,
    video_room,
)

from podcast_mcp.gui.routes import record_video_upload as route
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import record_artifacts_dir
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record import (
    RecordUploadService,
    VideoLandingWorker,
    open_peer_part,
    video_part_ticket,
    video_peer_part,
)
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.video_peer_store import STORE_DIR_NAME
from podcast_mcp.services.record.video_segment_store import VideoSegmentState
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_OPEN_EXPIRY_S,
    VideoUploadGoneError,
)
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests

_S = VideoSegmentState
PAYLOAD = b"v" * 4096
OTHER = b"o" * 4096


class Forbidden:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"bucket call {name}")


STORE_CLIENT = route._store_client


@pytest.fixture
def room(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[VideoRoom]:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch) as built:
        monkeypatch.setattr(route, "_store_client", lambda: None)
        yield built


def folders(room: VideoRoom) -> list[Path]:
    root = record_artifacts_dir(ProjectWorkspace.open(room.ws.path).project.workspace_dir)
    return sorted((root / STORE_DIR_NAME).glob("*"))


def files(room: VideoRoom) -> list[str]:
    return [path.name for folder in folders(room) for path in folder.rglob("*") if path.is_file()]


def tickets(response: Any) -> dict[int, str]:
    assert response.status_code == 200, response.text
    assert response.json()["mode"] == "peer", response.json()
    return {part["n"]: part["ticket"] for part in response.json()["parts"]}


def ticket_for(room: VideoRoom, payload: bytes = PAYLOAD, **over: Any) -> str:
    return tickets(room.presign(payload, parts=True, **over))[1]


def put(room: VideoRoom, ticket: str | None, body: Any, **headers: str) -> Any:
    named = {} if ticket is None else {"X-Record-Video-Ticket": ticket}
    return room.http.put(
        "/api/record/video/part",
        params={"path": str(room.ws.path)},
        content=body,
        headers={**named, **headers},
    )


def assert_code(response: Any, status: int, code: str) -> None:
    assert (response.status_code, response.headers["x-sharecut-error-code"]) == (status, code)
    assert response.headers["cache-control"] == "no-store"


def run_worker(room: VideoRoom, bucket: Any = None, **over: Any) -> None:
    worker = VideoLandingWorker(lambda: room.ws.path, client_factory=lambda: bucket, **over)
    while worker.process_once():
        pass


@pytest.mark.parametrize("why", ["loopback", "no_bucket", "half_set_up", "signing", "cors_blocked"])
def test_without_a_usable_bucket_the_parts_go_to_the_hosts_page(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    headers = dict(room.guests[0].headers)
    http = room.http
    if why == "loopback":
        del headers["X-ShareCut-Relayed"]
        http = TestClient(create_app(), base_url="http://127.0.0.1")
        monkeypatch.setattr(route, "_store_client", lambda: Forbidden())
    elif why == "half_set_up":
        monkeypatch.setattr(route, "_store_client", STORE_CLIENT)
        monkeypatch.setenv("PODCAST_OBJECT_STORE_BUCKET", "videos")
    elif why == "signing":

        def fail(*_a: Any, **_k: Any) -> str:
            raise RuntimeError("no signer")

        monkeypatch.setattr(room.client, "presign_upload_part", fail)
        monkeypatch.setattr(route, "_store_client", lambda: room.client)
    elif why == "cors_blocked":
        monkeypatch.setattr(route, "cached_guest_put_cors", lambda *_a, **_k: "blocked")
        monkeypatch.setattr(route, "_store_client", lambda: room.client)
    response = http.post(
        room.url("/presign"), json=presign_body(PAYLOAD, parts=True), headers=headers
    )
    assert response.status_code == 200, response.text
    body = response.json()
    [part] = body.pop("parts")
    assert body.pop("expires_at_ms") > 0
    assert body == {
        "mode": "peer",
        "state": "open",
        "checksum": "sha256",
        "part_bytes": 16 * MIB,
        "part_count": 1,
        "uploaded": [],
    }
    assert (set(part), part["n"], part["content_length"]) == (
        {"n", "content_length", "ticket"},
        1,
        len(PAYLOAD),
    )
    assert room.row().object_key.startswith("peer-uploads/")
    assert room.server.open_uploads() == []


def test_video_from_the_guests_page_lands_and_leaves_nothing_behind(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    reset_host_limiters_for_tests()
    caplog.set_level(logging.DEBUG)
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        monkeypatch.setattr(route, "_store_client", lambda: None)
        payload = padded_mp4(tmp_workspace, 36 * MIB)
        parts = dict(enumerate(pieces(payload), start=1))
        first = tickets(built.presign(payload, parts=True))
        assert set(first) == {1, 2, 3}
        assert put(built, first[3], parts[3]).json() == {"stored": True}
        assert put(built, first[1], parts[1]).json() == {"stored": True}
        assert put(built, first[1], parts[1]).json() == {"stored": True}

        # The Studio stops while part 2 comes in: its bytes stay beside, and a new one starts.
        half = open_peer_part(ProjectWorkspace.open(built.ws.path), first[2], body_bytes=None)
        half.write(parts[2][:MIB])
        half._handle.flush()
        run_worker(built)
        assert len(files(built)) == 3
        assert_code(built.complete(payload), 409, "video_parts_missing")
        monkeypatch.setattr(video_part_ticket, "_KEY", b"another process")
        assert_code(put(built, first[2], parts[2]), 400, "video_ticket_invalid")
        again = built.presign(payload, parts=True)
        assert again.json()["uploaded"] == [1, 3]
        second = tickets(again)
        assert set(second) == {2}
        assert put(built, second[2], parts[2]).status_code == 200
        assert built.complete(payload).status_code == 202
        assert built.complete(payload).json() == {"state": "uploaded"}

        built.service().submit(_cmd("Stop"), now_wall_ms=20_000)
        run_worker(built)
        assert built.row().state is _S.STAGED
        assert folders(built) == []
        project = ProjectWorkspace.open(built.ws.path).project
        assert (project.workspace_path() / built.row().relpath).read_bytes() == payload
        _ack_pcm(
            RecordUploadService(project),
            session_id=built.sid,
            take=0,
            pid=built.guests[0].pid,
            segment=0,
            join_offset_ms=0,
            pcm=_noise_pcm(duration_s=4.0),
        )
        RecordLandingService(ProjectWorkspace.open(built.ws.path)).land(align=lambda _p: None)
        run_worker(built)
        [item] = built.status().json()["segments"]
        assert (item["state"], item["landed"], item["kept"]) == ("landed", True, True)
        assert not any(ticket in caplog.text for ticket in [*first.values(), *second.values()])


def _flip(text: str) -> str:
    return ("A" if text[0] != "A" else "B") + text[1:]


@pytest.mark.parametrize(
    "spoil",
    [
        lambda _ticket: None,
        lambda _ticket: "",
        lambda _ticket: "\xe9.\xe9",
        lambda ticket: _flip(ticket),
        lambda ticket: ticket.partition(".")[0] + "." + _flip(ticket.partition(".")[2]),
        lambda ticket: ticket.partition(".")[0],
    ],
    ids=["none", "empty", "not_ascii", "other_part", "other_signature", "no_signature"],
)
def test_a_ticket_this_studio_did_not_make_is_refused(
    room: VideoRoom, spoil: Callable[[str], str | None]
) -> None:
    spoiled = spoil(ticket_for(room))
    header: Any = None if spoiled is None else spoiled.encode("latin-1")
    assert_code(put(room, header, PAYLOAD), 400, "video_ticket_invalid")
    assert files(room) == []


def test_an_expired_ticket_is_refused(room: VideoRoom, monkeypatch: pytest.MonkeyPatch) -> None:
    ticket = ticket_for(room)
    now = video_part_ticket._now()
    monkeypatch.setattr(video_part_ticket, "_now", lambda: now + 15 * 60 - 5)
    assert put(room, ticket, PAYLOAD).status_code == 200
    monkeypatch.setattr(video_part_ticket, "_now", lambda: now + 15 * 60 + 5)
    assert_code(put(room, ticket, PAYLOAD), 400, "video_ticket_invalid")


def test_a_ticket_for_another_project_is_refused(room: VideoRoom, tmp_path: Path) -> None:
    part = video_part_ticket.read_part_ticket(
        ProjectWorkspace.open(room.ws.path).project.workspace_path(), ticket_for(room)
    )
    elsewhere = video_part_ticket.mint_part_ticket(
        tmp_path,
        object_key=part.object_key,
        upload_id=part.upload_id,
        part_number=part.part_number,
        digest_b64=part.digest_b64,
        byte_length=part.byte_length,
        expires_in=60,
    )
    assert_code(put(room, elsewhere, PAYLOAD), 400, "video_ticket_invalid")


def test_the_guest_cannot_read_the_hosts_folder_from_a_ticket(room: VideoRoom) -> None:
    import base64

    fields = base64.urlsafe_b64decode(ticket_for(room).partition(".")[0]).decode()
    assert str(room.ws.path.parent) not in fields


@pytest.mark.parametrize(
    "body",
    [OTHER, PAYLOAD[:-1], PAYLOAD + b"v", iter([PAYLOAD, b"v"]), iter([PAYLOAD[:-1]]), b""],
    ids=["other_bytes", "short", "long", "long_unannounced", "short_unannounced", "empty"],
)
def test_other_bytes_than_the_tickets_are_refused_and_dropped(room: VideoRoom, body: Any) -> None:
    ticket = ticket_for(room)
    assert_code(put(room, ticket, body), 400, "video_ticket_invalid")
    assert files(room) == []
    assert put(room, ticket, iter([PAYLOAD[:9], PAYLOAD[9:]])).status_code == 200
    assert files(room) == ["00001.part"]


def test_a_part_never_comes_in_through_the_relay(room: VideoRoom) -> None:
    refused = put(room, ticket_for(room), PAYLOAD, **{"X-ShareCut-Relayed": "1"})
    assert refused.status_code in {401, 403}
    guest = room.http.put(room.url("/part"), content=PAYLOAD, headers=room.guests[0].headers)
    assert guest.status_code in {404, 405}
    assert files(room) == []


def test_a_part_for_an_upload_that_is_over_is_refused(room: VideoRoom) -> None:
    replaced = ticket_for(room)
    current = ticket_for(room, OTHER)
    assert len(folders(room)) == 1
    assert_code(put(room, replaced, PAYLOAD), 409, "video_upload_gone")
    assert put(room, current, OTHER).status_code == 200
    assert room.complete(OTHER).status_code == 202
    assert_code(put(room, current, OTHER), 409, "video_upload_gone")
    project = ProjectWorkspace.open(room.ws.path).project
    RecordUploadService(project).tombstone_take(room.sid, 0)
    assert_code(put(room, current, OTHER), 409, "take_discarded")


@pytest.mark.parametrize("folder_too", [False, True], ids=["ledger", "folder"])
def test_an_upload_that_ends_while_its_part_comes_in_takes_nothing(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch, folder_too: bool
) -> None:
    ticket = ticket_for(room)
    with open_peer_part(ProjectWorkspace.open(room.ws.path), ticket, body_bytes=4096) as part:
        part.write(PAYLOAD)
        if folder_too:
            monkeypatch.setattr(part, "_require_open", lambda: None)
        room.store().mark_take_discarded(room.sid, 0)
        run_worker(room)
        with pytest.raises(VideoUploadGoneError):
            part.finish()
    assert folders(room) == []


def test_too_little_room_is_disk_full_before_the_body_is_read(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket = ticket_for(room)
    # The part, the segment's copy as it lands, and what is always kept free.
    enough = 2 * len(PAYLOAD) + 2 * 1024**3
    monkeypatch.setattr(video_peer_part, "free_disk_bytes", lambda _path: enough - 1)
    assert_code(put(room, ticket, PAYLOAD), 507, "disk_full")
    monkeypatch.setattr(video_peer_part, "free_disk_bytes", lambda _path: enough)
    assert put(room, ticket, PAYLOAD).status_code == 200


@pytest.mark.parametrize(
    ("number", "status", "code"),
    [(errno.ENOSPC, 507, "disk_full"), (errno.EIO, 503, "video_store_error")],
)
def test_a_write_that_fails_keeps_nothing_and_can_be_tried_again(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch, number: int, status: int, code: str
) -> None:
    ticket = ticket_for(room)

    def fail(*_a: Any) -> None:
        raise OSError(number, "no")

    with monkeypatch.context() as patched:
        patched.setattr(video_peer_part, "publish_completed_file", fail)
        refused = put(room, ticket, PAYLOAD)
    assert_code(refused, status, code)
    assert refused.headers.get("retry-after") == ("15" if status == 503 else None)
    assert files(room) == []
    assert put(room, ticket, PAYLOAD).status_code == 200


def test_a_part_that_the_page_leaves_halfway_keeps_nothing_and_is_no_fault(
    room: VideoRoom,
) -> None:
    ticket = ticket_for(room)
    received = [
        {"type": "http.request", "body": PAYLOAD[:100], "more_body": True},
        {"type": "http.disconnect"},
    ]
    sent: list[Any] = []

    async def receive() -> Any:
        return received.pop(0)

    async def send(message: Any) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "PUT",
        "scheme": "http",
        "path": "/api/record/video/part",
        "raw_path": b"/api/record/video/part",
        "query_string": urlencode({"path": str(room.ws.path)}).encode(),
        "headers": [(b"host", b"127.0.0.1"), (b"x-record-video-ticket", ticket.encode())],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 80),
    }
    # An exception that left the app would be logged as a crash of the server.
    anyio.run(create_app(), scope, receive, send)
    assert received == []
    assert sent[0]["status"] == 400
    assert files(room) == []


def test_an_open_upload_moves_to_a_bucket_that_is_set_up_later(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert put(room, ticket_for(room), PAYLOAD).status_code == 200
    assert room.presign(PAYLOAD).json()["uploaded"] == [1]
    monkeypatch.setattr(route, "_store_client", lambda: room.client)
    moved = room.presign(PAYLOAD, parts=True).json()
    assert (moved["mode"], moved["uploaded"]) == ("direct", [])
    assert room.row().object_key.startswith("rec-uploads/")
    assert folders(room) == []


@pytest.mark.parametrize("host_there", [True, False])
@pytest.mark.parametrize("bucket", ["none", "md5", "unknown"])
def test_video_that_is_here_whole_is_told_whatever_the_bucket_says(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    host_there: bool,
    bucket: str,
) -> None:
    reset_host_limiters_for_tests()
    profile = "minio" if bucket == "md5" else "s3"
    with video_room(minimal_project, sample_wav, monkeypatch, profile=profile) as built:
        monkeypatch.setattr(route, "_store_client", lambda: None)
        body = presign_body(PAYLOAD, parts=True)
        first = built.http.post(built.url("/presign"), json=body, headers=built.guests[0].headers)
        assert put(built, tickets(first)[1], PAYLOAD).status_code == 200
        assert built.complete(PAYLOAD).status_code == 202
        if not host_there:
            built.host_leaves()
        if bucket != "none":
            monkeypatch.setattr(route, "_store_client", lambda: built.client)
        if bucket == "unknown":
            monkeypatch.setattr(route, "cached_guest_put_cors", lambda *_a, **_k: "unknown")
        again = built.presign(PAYLOAD)
        assert again.status_code == 200, again.text
        told = again.json()
        assert (told["mode"], told["state"], told["checksum"]) == ("peer", "uploaded", "sha256")


def test_a_store_with_another_checksum_asks_the_guest_to_come_back(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, profile="minio") as built:
        body = presign_body(PAYLOAD, parts=True)
        refused = built.http.post(built.url("/presign"), json=body, headers=built.guests[0].headers)
        assert_code(refused, 503, "video_store_error")


def test_a_host_who_declined_their_own_recording_takes_no_video_this_way(room: VideoRoom) -> None:
    room.service().submit(_cmd("Consent", payload={"accepted": False}))
    assert room.presign(PAYLOAD).json() == {"mode": "unavailable"}
    room.service().submit(_cmd("Consent", payload={"accepted": True}))
    assert room.presign(PAYLOAD).json()["mode"] == "peer"


@pytest.mark.parametrize("bucket", ["gone", "failing"])
def test_an_upload_leaves_a_bucket_that_can_no_longer_take_it(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch, bucket: str
) -> None:
    monkeypatch.setattr(route, "_store_client", lambda: room.client)
    direct = room.presign(PAYLOAD, parts=True)
    assert direct.json()["mode"] == "direct"
    room.put(direct, PAYLOAD)
    if bucket == "gone":
        monkeypatch.setattr(route, "_store_client", lambda: None)
    else:

        def fail(*_a: Any) -> None:
            raise OSError("down")

        monkeypatch.setattr(room.client, "abort", fail)
        monkeypatch.setattr(route, "cached_guest_put_cors", lambda *_a, **_k: "blocked")
    before = room.row()
    moved = room.presign(PAYLOAD, parts=True)
    assert put(room, tickets(moved)[1], PAYLOAD).status_code == 200
    assert moved.json()["uploaded"] == []
    assert (room.row().created_ns, room.row().attempts) == (before.created_ns, 0)
    assert room.complete(PAYLOAD).status_code == 202


def test_a_bucket_upload_is_ended_when_its_segment_moves_to_the_hosts_page(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(route, "_store_client", lambda: room.client)
    assert room.presign(PAYLOAD).json()["mode"] == "direct"
    assert len(room.server.open_uploads()) == 1
    monkeypatch.setattr(route, "cached_guest_put_cors", lambda *_a, **_k: "blocked")
    assert room.presign(PAYLOAD).json()["mode"] == "peer"
    assert room.server.open_uploads() == []


def test_what_was_sent_over_the_channel_completes_with_the_hosts_page_away(
    room: VideoRoom,
) -> None:
    assert put(room, ticket_for(room), PAYLOAD).status_code == 200
    room.host_leaves()
    assert room.presign(PAYLOAD).json() == {"mode": "unavailable"}
    assert room.complete(PAYLOAD).status_code == 202


def test_a_new_rooms_host_page_does_not_count_for_the_old_room(room: VideoRoom) -> None:
    assert room.service().host_takes_direct_video()
    from podcast_mcp.services.collaboration.share import ShareService
    from podcast_mcp.services.record import RecordSessionService

    old = room.service()
    built = ShareService(room.ws).create_record_room(with_video=True)
    new = RecordSessionService(room.ws.project, session_id=built["session_id"])
    assert not new.host_takes_direct_video()
    new.join(role="host", display_name="Host", client_id="host", connection_id="h2")
    assert (new.host_takes_direct_video(), old.host_takes_direct_video()) == (True, False)


def test_a_part_that_waits_is_landed_from_the_folder_when_a_bucket_is_set_up(
    room: VideoRoom, tmp_path: Path
) -> None:
    payload = padded_mp4(tmp_path, 17 * MIB)
    named = tickets(room.presign(payload, parts=True))
    for n, piece in enumerate(pieces(payload), start=1):
        assert put(room, named[n], piece).status_code == 200
    # Nobody calls complete: the worker finds every part stored.
    run_worker(room, Forbidden())
    assert room.row().state is _S.STAGED
    assert folders(room) == []


@pytest.mark.parametrize("why", ["discarded", "expired", "not_video"])
def test_the_folder_is_cleared_without_a_bucket(room: VideoRoom, why: str) -> None:
    named = tickets(room.presign(PAYLOAD * 5000, parts=True))
    assert put(room, named[1], (PAYLOAD * 5000)[: 16 * MIB]).status_code == 200
    clock = [room.row().updated_ns]
    if why == "discarded":
        project = ProjectWorkspace.open(room.ws.path).project
        RecordUploadService(project).tombstone_take(room.sid, 0)
    elif why == "expired":
        clock[0] += (VIDEO_OPEN_EXPIRY_S + 60) * 10**9
    else:
        assert put(room, named[2], (PAYLOAD * 5000)[16 * MIB :]).status_code == 200
    run_worker(room, clock=lambda: clock[0])
    row = room.row()
    assert row.state is {"not_video": _S.FAILED, "discarded": _S.DISCARDED}.get(why, _S.EXPIRED)
    assert (row.purge_owed, folders(room)) == (False, [])


def test_a_leftover_folder_goes_when_the_studio_starts(room: VideoRoom) -> None:
    ticket_for(room)
    [live] = folders(room)
    lost = live.with_name("s-p_gone-t0-s0-0123456789abcdef")
    (lost / "object-1").mkdir(parents=True)
    (lost / "object-1" / "00001.part").write_bytes(PAYLOAD)
    run_worker(room)
    assert folders(room) == [live]


def test_a_bucket_upload_beside_the_folder_does_not_stop_the_worker_at_the_start(
    room: VideoRoom, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket_for(room, segment_index=1)
    monkeypatch.setattr(route, "_store_client", lambda: room.client)
    payload = padded_mp4(tmp_path, MIB)
    room.put(room.presign(payload, parts=True), payload)
    assert room.complete(payload).status_code == 202
    assert len(folders(room)) == 1
    run_worker(room, room.client)
    assert room.row().state is _S.STAGED


def test_a_part_sent_to_the_bucket_still_goes_there(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(route, "_store_client", lambda: room.client)
    [part] = room.presign(PAYLOAD, parts=True).json()["parts"]
    assert put_url(part["url"], PAYLOAD, part["headers"]) == 200
    assert folders(room) == []
