from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.fake_s3_server import put_url
from tests.test_record_landing import _cmd
from tests.video_guest_fixtures import (
    MIB,
    VideoRoom,
    consent,
    pieces,
    sha,
    small_mp4,
    video_room,
)

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import (
    GuestVideoPresign,
    RecordUploadService,
    VideoLandingWorker,
    VideoPartsMissingError,
    complete_guest_video,
    presign_guest_video,
)
from podcast_mcp.services.record.video_segment_store import VideoSegmentState
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_PARTICIPANT_MAX_ROWS,
    VIDEO_SESSION_MAX_ROWS,
    VideoObjectRejectedError,
    VideoQuotaExceededError,
    VideoSegmentConflictError,
    VideoStoreUnavailableError,
)
from podcast_mcp.util.object_store import MultipartPartSizeError, part_checksum_b64

_S = VideoSegmentState
PAYLOAD = b"v" * 4096
OTHER = b"o" * 4096


@pytest.fixture
def room(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[VideoRoom]:
    with video_room(minimal_project, sample_wav, monkeypatch) as built:
        yield built


class Hooked:
    def __init__(self, client: Any) -> None:
        self.client = client
        self.calls: list[str] = []
        self.before: dict[str, Callable[..., None]] = {}
        self.after: dict[str, Callable[..., None]] = {}

    def __getattr__(self, name: str) -> Any:
        target = getattr(self.client, name)
        if not callable(target):
            return target

        def call(*args: Any, **kwargs: Any) -> Any:
            self.calls.append(name)
            before = self.before.pop(name, None)
            if before is not None:
                before(*args)
            result = target(*args, **kwargs)
            after = self.after.pop(name, None)
            if after is not None:
                after(*args)
            return result

        return call


def request(payload: bytes, *, parts: bool = False, **over: Any) -> GuestVideoPresign:
    fields: dict[str, Any] = {
        "take_index": 0,
        "segment_index": 0,
        "sha256": sha(payload),
        "declared_bytes": len(payload),
        "start_session_sec": 0.0,
        "duration_sec": 2.0,
        "rung_id": "720p30",
        "parts": tuple(
            (n, part_checksum_b64("sha256", piece))
            for n, piece in enumerate(pieces(payload), start=1)
        )
        if parts
        else (),
    }
    return GuestVideoPresign(**{**fields, **over})


def presign(room: VideoRoom, client: Any, payload: bytes = PAYLOAD, **over: Any) -> Any:
    return presign_guest_video(
        ProjectWorkspace.open(room.ws.path),
        client,
        session_id=room.sid,
        participant_id=room.guests[0].pid,
        request=request(payload, **over),
        put_allowed=lambda _url, _header: "ok",
        host_takes_it=False,
    )


def complete(
    room: VideoRoom,
    client: Any,
    payload: bytes = PAYLOAD,
    recheck: Callable[[], None] = lambda: None,
    segment: int = 0,
) -> Any:
    return complete_guest_video(
        ProjectWorkspace.open(room.ws.path),
        client,
        session_id=room.sid,
        participant_id=room.guests[0].pid,
        take_index=0,
        segment_index=segment,
        sha256=sha(payload),
        recheck=recheck,
    )


def uploaded(room: VideoRoom, client: Any, payload: bytes = PAYLOAD) -> None:
    target = presign(room, client, payload, parts=True)
    for part in target.parts:
        piece = pieces(payload)[part.n - 1]
        assert put_url(part.url, piece, part.headers) == 200


def test_two_first_presigns_leave_one_live_upload(room: VideoRoom) -> None:
    hooked = Hooked(room.client)
    hooked.before["create_multipart"] = lambda *_a: presign(room, room.client)
    result = presign(room, hooked)
    assert result.state == "open"
    assert [u.upload_id for u in room.server.open_uploads()] == [room.row().upload_id]
    assert "abort" in hooked.calls


def test_a_loser_that_resumed_the_winners_upload_aborts_nothing(room: VideoRoom) -> None:
    hooked = Hooked(room.client)
    hooked.before["list_multipart_uploads"] = lambda *_a: presign(room, room.client)
    assert presign(room, hooked).state == "open"
    assert "abort" not in hooked.calls
    assert [u.upload_id for u in room.server.open_uploads()] == [room.row().upload_id]


@pytest.mark.parametrize("seam", ["create_multipart", "list_parts"])
def test_a_parallel_replacement_of_the_same_bytes_at_another_size_conflicts(
    room: VideoRoom, seam: str
) -> None:
    hooked = Hooked(room.client)

    def replace(*_a: Any) -> None:
        presign(room, room.client, declared_bytes=len(PAYLOAD) + 1)

    hooked.before[seam] = replace
    with pytest.raises(VideoSegmentConflictError):
        presign(room, hooked)
    assert room.row().declared_bytes == len(PAYLOAD) + 1
    assert [u.upload_id for u in room.server.open_uploads()] == [room.row().upload_id]


@pytest.mark.parametrize("over", [{}, {"declared_bytes": len(PAYLOAD) + 1}], ids=["sha", "size"])
def test_a_replacement_aborts_the_old_upload_before_the_row_changes(
    room: VideoRoom, over: dict[str, Any]
) -> None:
    presign(room, room.client)
    old = room.row()
    payload = PAYLOAD if over else OTHER
    hooked = Hooked(room.client)
    at_abort: list[Any] = []
    hooked.before["abort"] = lambda *_a: at_abort.append(room.row())
    presign(room, hooked, payload, **over)
    assert at_abort == [old]
    assert ("delete_object" in hooked.calls) is (payload is OTHER)
    assert room.row().upload_id != old.upload_id
    assert [u.upload_id for u in room.server.open_uploads()] == [room.row().upload_id]


@pytest.mark.parametrize("fails", [False, True], ids=["deleted", "delete_fails"])
def test_replacing_a_reopened_segment_deletes_the_object_a_parallel_complete_finished(
    room: VideoRoom, fails: bool
) -> None:
    uploaded(room, room.client)
    old_key = room.row().object_key
    finishing = Hooked(room.client)

    def lost(*_a: Any) -> None:
        raise OSError("answer lost")

    finishing.after["complete"] = lost

    def refuse_after_the_other_complete() -> None:
        with pytest.raises(VideoStoreUnavailableError):
            complete(room, finishing)
        raise PermissionError("refused")

    with pytest.raises(PermissionError):
        complete(room, room.client, recheck=refuse_after_the_other_complete)
    assert room.row().state is _S.OPEN
    assert room.client.head_object(old_key) is not None
    hooked = Hooked(room.client)
    at_delete: list[str] = []

    def deleting(*_a: Any) -> None:
        at_delete.append(room.row().sha256)
        if fails:
            lost()

    hooked.before["delete_object"] = deleting
    target = presign(room, hooked, OTHER, parts=True)
    assert (target.state, len(target.parts)) == ("open", 1)
    _discard(room)
    room.store().mark_take_discarded(room.sid, 0)
    worker = VideoLandingWorker(lambda: room.ws.path, client_factory=lambda: room.client)
    while worker.process_once():
        pass
    assert (room.client.head_object(old_key) is not None) is fails
    assert at_delete == [sha(OTHER)]


def test_a_failed_abort_leaves_the_row_and_a_retry_works(room: VideoRoom) -> None:
    presign(room, room.client)
    old = room.row()
    hooked = Hooked(room.client)

    def down(*_a: Any) -> None:
        raise OSError("down")

    hooked.before["abort"] = down
    with pytest.raises(VideoStoreUnavailableError):
        presign(room, hooked, OTHER)
    assert room.row() == old
    assert presign(room, hooked, OTHER).state == "open"
    assert room.row().sha256 == sha(OTHER)


def test_a_replacement_over_quota_aborts_nothing(room: VideoRoom) -> None:
    presign(room, room.client, segment_index=0, duration_sec=900.0)
    presign(room, room.client, segment_index=4)
    hooked = Hooked(room.client)
    with pytest.raises(VideoQuotaExceededError):
        presign(room, hooked, OTHER, segment_index=4, duration_sec=21.0)
    assert "abort" not in hooked.calls
    assert room.row(segment=4).sha256 == sha(PAYLOAD)


@pytest.mark.parametrize(
    ("limit", "name"),
    [("participant", "VIDEO_PARTICIPANT_MAX_ROWS"), ("session", "VIDEO_SESSION_MAX_ROWS")],
)
def test_a_new_row_is_refused_at_the_row_cap_but_old_rows_still_resume(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch, limit: str, name: str
) -> None:
    from podcast_mcp.services.record import video_segment_store

    assert (VIDEO_PARTICIPANT_MAX_ROWS, VIDEO_SESSION_MAX_ROWS) == (512, 4096)
    monkeypatch.setattr(video_segment_store, name, 2)
    presign(room, room.client, segment_index=0)
    presign(room, room.client, segment_index=1)
    with pytest.raises(VideoQuotaExceededError):
        presign(room, room.client, segment_index=2)
    assert room.row(segment=2) is None
    assert presign(room, room.client, segment_index=1).state == "open"
    assert presign(room, room.client, OTHER, segment_index=1).state == "open"


def _revoke(room: VideoRoom) -> None:
    ShareService(room.ws).revoke(room.token)


def _decline(room: VideoRoom) -> None:
    consent(room.service(), room.guests[0], False, at_ms=1_000)


def _remove(room: VideoRoom) -> None:
    room.service().submit(
        _cmd("RemoveParticipant", payload={"participant_id": room.guests[0].pid}),
        now_wall_ms=30_000,
    )


def _discard(room: VideoRoom) -> None:
    RecordUploadService(ProjectWorkspace.open(room.ws.path).project).tombstone_take(room.sid, 0)


@pytest.mark.parametrize(
    ("change", "stop", "code"),
    [
        (_revoke, True, "share_not_found"),
        (_decline, False, "record_consent_required"),
        (_remove, True, "invalid_lease"),
        (_discard, True, "take_discarded"),
    ],
    ids=["revoke", "decline", "remove", "discard"],
)
def test_authority_lost_before_complete_stops_the_call(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[VideoRoom], None],
    stop: bool,
    code: str,
) -> None:
    with video_room(minimal_project, sample_wav, monkeypatch, stop=stop) as built:
        built.upload(PAYLOAD)
        hooked = Hooked(built.client)
        hooked.after["list_parts"] = lambda *_a: change(built)
        monkeypatch.setattr(
            "podcast_mcp.gui.routes.record_video_upload._store_client", lambda: hooked
        )
        response = built.complete(PAYLOAD)
        assert response.headers["x-sharecut-error-code"] == code, response.text
        assert "complete" not in hooked.calls
        assert built.row().state is _S.OPEN


def test_complete_twice_in_parallel_is_one_uploaded_row(room: VideoRoom) -> None:
    uploaded(room, room.client)
    hooked = Hooked(room.client)
    inner: list[Any] = []
    hooked.before["complete"] = lambda *_a: inner.append(complete(room, room.client))
    outer = complete(room, hooked)
    assert (outer.state, inner[0].state) == ("uploaded", "uploaded")
    assert (outer.wake, inner[0].wake) == (False, True)
    assert room.row().state is _S.UPLOADED
    assert complete(room, room.client).state == "uploaded"


def test_a_lost_answer_is_completed_again(room: VideoRoom) -> None:
    uploaded(room, room.client)
    hooked = Hooked(room.client)

    def lost(*_a: Any) -> None:
        raise OSError("answer lost")

    hooked.after["complete"] = lost
    with pytest.raises(VideoStoreUnavailableError):
        complete(room, hooked)
    assert room.row().state is _S.COMPLETING
    assert complete(room, room.client).state == "uploaded"


def test_a_missing_part_reopens_the_row_until_it_is_sent(room: VideoRoom) -> None:
    payload = b"p" * (17 * MIB)
    presign(room, room.client, payload)
    with pytest.raises(VideoPartsMissingError):
        complete(room, room.client, payload)
    assert room.row().state is _S.OPEN
    uploaded(room, room.client, payload)
    assert complete(room, room.client, payload).state == "uploaded"


def test_the_worker_settling_first_leaves_complete_with_its_answer(
    room: VideoRoom, tmp_workspace: Path
) -> None:
    payload = small_mp4(tmp_workspace)
    uploaded(room, room.client, payload)
    worker = VideoLandingWorker(lambda: room.ws.path, client_factory=lambda: room.client)
    while worker.process_once():
        pass
    state = room.row().state.value
    assert state == "staged"
    outcome = complete(room, room.client, payload)
    assert (outcome.state, outcome.wake) == (state, False)


def test_a_rejected_object_is_aborted_deleted_and_counted_once(room: VideoRoom) -> None:
    uploaded(room, room.client)
    key = room.row().object_key
    hooked = Hooked(room.client)

    def reject(*_a: Any) -> None:
        raise MultipartPartSizeError("sizes")

    hooked.before["complete"] = reject
    with pytest.raises(VideoObjectRejectedError):
        complete(room, hooked)
    row = room.row()
    assert (row.state, row.reason, row.attempts) == (_S.FAILED, "object_rejected", 1)
    assert room.server.open_uploads() == []
    assert room.client.head_object(key) is None
    with pytest.raises(VideoObjectRejectedError):
        complete(room, room.client)


def test_a_late_rejection_of_an_old_upload_does_not_fail_the_new_one(room: VideoRoom) -> None:
    uploaded(room, room.client)
    old = room.row()
    hooked = Hooked(room.client)

    def replaced(*_a: Any) -> None:
        store = room.store()
        store.transition(room.key(), old.sha256, _S.COMPLETING, _S.OPEN)
        store.set_upload_id(room.key(), old.sha256, "another-upload", expected=old.upload_id)
        store.transition(room.key(), old.sha256, _S.OPEN, _S.COMPLETING)
        raise MultipartPartSizeError("sizes")

    hooked.before["complete"] = replaced
    with pytest.raises(VideoStoreUnavailableError):
        complete(room, hooked)
    row = room.row()
    assert (row.state, row.upload_id, row.attempts) == (_S.COMPLETING, "another-upload", 0)


@pytest.mark.parametrize("fails", [False, True], ids=["success", "transport_error"])
def test_a_discard_purged_while_complete_runs_leaves_no_object(
    room: VideoRoom, fails: bool
) -> None:
    uploaded(room, room.client)
    key = room.row().object_key
    hooked = Hooked(room.client)
    worker = VideoLandingWorker(lambda: room.ws.path, client_factory=lambda: room.client)

    def discard(*_a: Any) -> None:
        _discard(room)
        room.store().mark_take_discarded(room.sid, 0)
        row = room.row()
        room.store().mark_purged(room.key(), row.sha256, _S.DISCARDED)

    def lost(*_a: Any) -> None:
        raise OSError("answer lost")

    hooked.before["complete"] = discard
    if fails:
        hooked.after["complete"] = lost
    outcome = complete(room, hooked)
    assert (outcome.state, outcome.wake) == ("discarded", True)
    assert room.row().purge_owed is True
    while worker.process_once():
        pass
    assert room.client.head_object(key) is None
    assert room.row().purge_owed is False


def _put_peer_tickets(room: VideoRoom, target: Any, payload: bytes) -> list[int]:
    from podcast_mcp.services.record.video_peer_part import open_peer_part
    from podcast_mcp.services.record.video_upload_caps import VIDEO_PART_BYTES

    sent: list[int] = []
    for part in target.parts:
        start = (part.n - 1) * VIDEO_PART_BYTES
        piece = payload[start : start + part.content_length]
        assert len(piece) == part.content_length
        with open_peer_part(
            ProjectWorkspace.open(room.ws.path), part.ticket, body_bytes=len(piece)
        ) as writer:
            writer.write(piece)
            writer.finish()
        sent.append(part.n)
    return sent


def test_open_presign_rejects_partial_parts_and_unsealed_complete(room: VideoRoom) -> None:
    from podcast_mcp.services.record.upload import RecordUploadError

    partial = b"p" * (12 * MIB)
    with pytest.raises(RecordUploadError, match="invalid parts"):
        presign(room, room.client, partial, sha256=None, parts=True)
    open_probe = presign(room, room.client, partial, sha256=None, parts=False)
    assert open_probe.state == "open"
    assert room.row().sha256 == ""
    assert room.row().object_key.endswith("/0-open.mp4")

    over_one = b"p" * (20 * MIB)
    with pytest.raises(RecordUploadError, match="invalid parts"):
        presign(
            room,
            room.client,
            over_one,
            sha256=None,
            parts=((2, part_checksum_b64("sha256", over_one[16 * MIB :])),),
        )
    with pytest.raises(VideoSegmentConflictError):
        complete(room, room.client, over_one)
    with pytest.raises(VideoSegmentConflictError):
        complete_guest_video(
            ProjectWorkspace.open(room.ws.path),
            room.client,
            session_id=room.sid,
            participant_id=room.guests[0].pid,
            take_index=0,
            segment_index=0,
            sha256="",
            recheck=lambda: None,
        )


@pytest.mark.parametrize("mode", ["direct", "peer"])
def test_open_progressive_upload_seals_in_place_and_stages(
    room: VideoRoom, tmp_workspace: Path, mode: str
) -> None:
    from tests.video_guest_fixtures import padded_mp4

    full = padded_mp4(tmp_workspace, 36 * MIB)
    part1, part2, part3 = pieces(full)
    client = room.client if mode == "direct" else None
    host_takes_it = mode == "peer"

    def call_presign(
        declared_bytes: int,
        *,
        sha_val: str | None,
        duration_sec: float,
        part_list: tuple[tuple[int, str], ...] = (),
    ) -> Any:
        req = GuestVideoPresign(
            take_index=0,
            segment_index=0,
            sha256=sha_val,
            declared_bytes=declared_bytes,
            start_session_sec=0.0,
            duration_sec=duration_sec,
            rung_id="720p30",
            parts=part_list,
        )
        return presign_guest_video(
            ProjectWorkspace.open(room.ws.path),
            client,
            session_id=room.sid,
            participant_id=room.guests[0].pid,
            request=req,
            put_allowed=lambda _u, _h: "ok",
            host_takes_it=host_takes_it,
        )

    def send(target: Any, data: bytes) -> list[int]:
        if mode == "peer":
            return _put_peer_tickets(room, target, data)
        sent = []
        for part in target.parts:
            start = (part.n - 1) * (16 * MIB)
            assert put_url(part.url, data[start : start + part.content_length], part.headers) == 200
            sent.append(part.n)
        return sent

    first = call_presign(
        16 * MIB,
        sha_val=None,
        duration_sec=10.0,
        part_list=((1, part_checksum_b64("sha256", part1)),),
    )
    assert (first.mode, first.uploaded) == (mode, ())
    assert send(first, full) == [1]
    upload_id = room.row().upload_id
    assert upload_id is not None and room.row().object_key.endswith("/0-open.mp4")

    # Landing worker must not auto-complete an unsealed open upload even when part 1 is uploaded.
    worker = VideoLandingWorker(lambda: room.ws.path, client_factory=lambda: client)
    assert worker.process_once() is False
    assert room.row().state is _S.OPEN and room.row().sha256 == ""

    second = call_presign(
        32 * MIB,
        sha_val=None,
        duration_sec=20.0,
        part_list=((2, part_checksum_b64("sha256", part2)),),
    )
    assert second.uploaded == (1,)
    assert room.row().upload_id == upload_id
    assert send(second, full) == [2]

    sealed = call_presign(
        len(full),
        sha_val=sha(full),
        duration_sec=22.0,
        part_list=(
            (1, part_checksum_b64("sha256", part1)),
            (2, part_checksum_b64("sha256", part2)),
            (3, part_checksum_b64("sha256", part3)),
        ),
    )
    assert sealed.uploaded == (1, 2)
    assert [p.n for p in sealed.parts] == [3]
    assert room.row().upload_id == upload_id
    assert room.row().sha256 == sha(full)

    # Retrying sealed presign keeps the same -open.mp4 upload_id and uploaded full parts.
    retried = call_presign(
        len(full),
        sha_val=sha(full),
        duration_sec=22.0,
        part_list=((3, part_checksum_b64("sha256", part3)),),
    )
    assert retried.uploaded == (1, 2)
    assert room.row().upload_id == upload_id
    assert send(retried, full) == [3]

    outcome = complete(room, client, full)
    assert outcome.state == "uploaded"
    while worker.process_once():
        pass
    assert room.row().state is _S.STAGED


@pytest.mark.parametrize("mode", ["direct", "peer"])
def test_cut_late_end_shrink_represigns_final_part_and_drops_stray_tail(
    room: VideoRoom, tmp_workspace: Path, mode: str
) -> None:
    from tests.video_guest_fixtures import padded_mp4

    from podcast_mcp.services.record.video_peer_store import PeerVideoStore

    full_open = b"x" * (48 * MIB)
    trimmed = padded_mp4(tmp_workspace, 24 * MIB)
    open_p1, open_p2, open_p3 = pieces(full_open)
    trim_p1, trim_p2 = pieces(trimmed)
    # Part 1 is identical prefix before the late cut; part 2 shrinks from 16 MiB to 8 MiB; part 3 is gone.
    open_p1 = trim_p1
    full_open = open_p1 + open_p2 + open_p3
    client = room.client if mode == "direct" else None
    host_takes_it = mode == "peer"

    def call_presign(
        declared_bytes: int,
        *,
        sha_val: str | None,
        duration_sec: float,
        part_list: tuple[tuple[int, str], ...] = (),
    ) -> Any:
        return presign_guest_video(
            ProjectWorkspace.open(room.ws.path),
            client,
            session_id=room.sid,
            participant_id=room.guests[0].pid,
            request=GuestVideoPresign(
                take_index=0,
                segment_index=0,
                sha256=sha_val,
                declared_bytes=declared_bytes,
                start_session_sec=0.0,
                duration_sec=duration_sec,
                rung_id="720p30",
                parts=part_list,
            ),
            put_allowed=lambda _u, _h: "ok",
            host_takes_it=host_takes_it,
        )

    def send(target: Any, data: bytes) -> list[int]:
        if mode == "peer":
            return _put_peer_tickets(room, target, data)
        sent = []
        for part in target.parts:
            start = (part.n - 1) * (16 * MIB)
            assert put_url(part.url, data[start : start + part.content_length], part.headers) == 200
            sent.append(part.n)
        return sent

    opened = call_presign(
        len(full_open),
        sha_val=None,
        duration_sec=30.0,
        part_list=(
            (1, part_checksum_b64("sha256", open_p1)),
            (2, part_checksum_b64("sha256", open_p2)),
            (3, part_checksum_b64("sha256", open_p3)),
        ),
    )
    assert send(opened, full_open) == [1, 2, 3]
    upload_id = room.row().upload_id

    # Seal after cutLateEnd shrunk 48 MiB -> 24 MiB: part 1 matches 16 MiB, part 2 (was 16 MiB, now 8 MiB) must be re-presigned, part 3 excluded.
    sealed = call_presign(
        len(trimmed),
        sha_val=sha(trimmed),
        duration_sec=15.0,
        part_list=(
            (1, part_checksum_b64("sha256", trim_p1)),
            (2, part_checksum_b64("sha256", trim_p2)),
        ),
    )
    assert room.row().upload_id == upload_id
    assert sealed.uploaded == (1,)
    assert [(p.n, p.content_length) for p in sealed.parts] == [(2, 8 * MIB)]

    # Probing with parts=[] also reports only part 1 as matching.
    probe = call_presign(len(trimmed), sha_val=sha(trimmed), duration_sec=15.0, part_list=())
    assert probe.uploaded == (1,)

    # Overwrite part 2 with the 8 MiB tail and complete: stray part 3 must be dropped.
    assert send(sealed, trimmed) == [2]
    assert complete(room, client, trimmed).state == "uploaded"
    part_store = room.client if mode == "direct" else PeerVideoStore(room.ws.path.parent)
    head = part_store.head_object(room.row().object_key)
    assert head is not None and head.size == len(trimmed)

    worker = VideoLandingWorker(lambda: room.ws.path, client_factory=lambda: client)
    while worker.process_once():
        pass
    assert room.row().state is _S.STAGED


def test_open_upload_store_switch_aborts_prior_upload(room: VideoRoom) -> None:
    part1 = b"s" * (16 * MIB)
    d1 = part_checksum_b64("sha256", part1)
    direct = presign_guest_video(
        ProjectWorkspace.open(room.ws.path),
        room.client,
        session_id=room.sid,
        participant_id=room.guests[0].pid,
        request=GuestVideoPresign(0, 0, None, len(part1), 0.0, 10.0, "720p30", ((1, d1),)),
        put_allowed=lambda _u, _h: "ok",
        host_takes_it=True,
    )
    assert direct.mode == "direct"
    old_id = room.row().upload_id
    assert [u.upload_id for u in room.server.open_uploads()] == [old_id]

    # Bucket now blocked -> switches to peer and aborts old direct open upload.
    peer = presign_guest_video(
        ProjectWorkspace.open(room.ws.path),
        room.client,
        session_id=room.sid,
        participant_id=room.guests[0].pid,
        request=GuestVideoPresign(0, 0, None, len(part1), 0.0, 10.0, "720p30", ((1, d1),)),
        put_allowed=lambda _u, _h: "blocked",
        host_takes_it=True,
    )
    assert peer.mode == "peer"
    assert room.row().upload_id != old_id
    assert room.row().object_key.startswith("peer-uploads/")
    assert room.server.open_uploads() == []

    # Bucket becomes available again on seal -> aborts peer open upload and starts on sealed bucket key.
    from podcast_mcp.services.record.video_peer_store import PeerVideoStore

    peer_key = room.row().object_key
    sealed = presign_guest_video(
        ProjectWorkspace.open(room.ws.path),
        room.client,
        session_id=room.sid,
        participant_id=room.guests[0].pid,
        request=GuestVideoPresign(0, 0, sha(part1), len(part1), 0.0, 10.0, "720p30", ((1, d1),)),
        put_allowed=lambda _u, _h: "ok",
        host_takes_it=True,
    )
    assert sealed.mode == "direct"
    assert not room.row().object_key.endswith("-open.mp4")
    assert PeerVideoStore(room.ws.path.parent).list_multipart_uploads(peer_key) == []


def test_abandoned_unsealed_open_upload_expires_and_purges(room: VideoRoom) -> None:
    from podcast_mcp.services.record.video_upload_caps import VIDEO_OPEN_EXPIRY_S

    part1 = b"e" * (16 * MIB)
    presign(room, room.client, part1, sha256=None, parts=False)
    row = room.row()
    assert row is not None and row.sha256 == "" and row.upload_id is not None
    later = row.resumed_ns + (VIDEO_OPEN_EXPIRY_S + 60) * 10**9
    worker = VideoLandingWorker(
        lambda: room.ws.path, client_factory=lambda: room.client, clock=lambda: later
    )
    while worker.process_once():
        pass
    final = room.row()
    assert final is not None
    assert (final.state, final.purge_owed) == (_S.EXPIRED, False)
    assert room.server.open_uploads() == []
