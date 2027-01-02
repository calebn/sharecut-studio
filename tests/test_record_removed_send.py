"""A removed guest may send the audio recorded before the removal, and gains nothing else."""

from __future__ import annotations

import time
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.test_record_upload import (
    _drain_until,
    _guest_consent,
    _guest_join,
    _host_cmd,
    _room,
)
from tests.test_record_upload_direct import _FakeMemoryStore
from tests.test_record_video_upload_routes import PAYLOAD, calls
from tests.video_guest_fixtures import VideoRoom, consent, video_room

import podcast_mcp.gui.routes.record_upload_direct as upload_direct_route
import podcast_mcp.gui.routes.record_upload_http as upload_http
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import (
    RecordControlService,
    RecordUploadService,
    unsaved_takes,
)
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.preflight import UPLOAD_GRACE_MS
from podcast_mcp.services.record.removed_refusal import refuse_removed_audio
from podcast_mcp.services.record.service import RecordSessionService, next_record_client_seq
from podcast_mcp.services.record.state import (
    REMOVED_SEND_MS,
    REMOVED_SEND_SLACK_MS,
    RemovedCut,
    find_participant,
)
from podcast_mcp.services.record.upload import RecordUploadError, UploadPartOptions, sha256_hex
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests
from podcast_mcp.util.wav import pcm_wav_header

_BYTES_PER_MS = 96
_CODE = "X-Sharecut-Error-Code"
_REFUSED = "Your recording access is no longer valid. Ask the host to reconnect you."


def _now() -> int:
    return time.time_ns() // 1_000_000


def _pcm(ms: int, seed: int = 0) -> bytes:
    return bytes((i + seed) % 251 for i in range(ms * _BYTES_PER_MS))


@dataclass
class _Send:
    ws: ProjectWorkspace
    room: Mapping[str, Any]
    client: TestClient
    svc: RecordSessionService
    pid: str
    lease: str
    other_pid: str
    other_lease: str

    @property
    def token(self) -> str:
        return self.room["guest"]["token"]

    @property
    def sid(self) -> str:
        return self.room["session_id"]

    def headers(self, pid: str | None = None, lease: str | None = None) -> dict[str, str]:
        return {"X-Record-Participant": pid or self.pid, "X-Record-Lease": lease or self.lease}

    def remove(self, at: int) -> None:
        _host_cmd(self.svc, "RemoveParticipant", now=at, payload={"participant_id": self.pid})

    def post(
        self,
        data: bytes,
        *,
        take: int = 0,
        segment: int = 0,
        seq: int = 0,
        offset: int | None = 0,
        final: bool = False,
        parts: int | None = None,
        file_sha: str | None = None,
        kind: str | None = None,
        headers: dict[str, str] | None = None,
        token: str | None = None,
    ):
        params: dict[str, Any] = {
            "take_index": take,
            "segment_index": segment,
            "part_seq": seq,
            "sha256": sha256_hex(data),
            "final": final,
        }
        if final:
            params["file_sha256"] = file_sha or sha256_hex(pcm_wav_header(len(data)) + data)
            params["expected_parts"] = parts or seq + 1
        elif parts:
            params["expected_parts"] = parts
        if offset is not None:
            params["join_offset_ms"] = offset
        if kind:
            params["kind"] = kind
        return self.client.post(
            f"/api/rec/{token or self.token}/upload",
            params=params,
            headers=headers or self.headers(),
            content=data,
        )

    def status(self, headers: dict[str, str] | None = None):
        return self.client.get(f"/api/rec/{self.token}/upload", headers=headers or self.headers())

    def stored(self) -> list[tuple[int, int, list[int]]]:
        uploader = RecordUploadService(self.ws.project)
        rows = uploader.status(session_id=self.sid, participant_id=self.pid)["segments"]
        return sorted((r["take_index"], r["segment_index"], r["acked_parts"]) for r in rows)


@pytest.fixture
def send(minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch) -> _Send:
    ws, room, client = _room(minimal_project, sample_wav, tmp_workspace, monkeypatch)
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    svc.join(role="host", display_name="Host", client_id="host", connection_id="h1")
    pid, lease = _guest_join(svc, room, name="Ava", conn="a1")
    _guest_consent(svc, pid, name="Ava", accepted=True, seq=2)
    other_pid, other_lease = _guest_join(svc, room, name="Bea", conn="b1")
    _guest_consent(svc, other_pid, name="Bea", accepted=True, seq=3)
    return _Send(ws, room, client, svc, pid, lease, other_pid, other_lease)


def _cut_at(send: _Send, limit_ms: int) -> int:
    removed_at = _now() - 100
    _host_cmd(send.svc, "Start", now=removed_at - limit_ms)
    send.remove(removed_at)
    return removed_at


def test_a_guest_who_left_and_is_then_removed_can_still_send(send: _Send) -> None:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - 3_100)
    first, second = _pcm(1_000), _pcm(1_000, 7)
    assert send.post(first, parts=2).status_code == 200
    _host_cmd(send.svc, "Stop", now=now - 1_000)
    send.svc.disconnect(send.pid, connection_id="a1")
    left = find_participant(send.svc._model(), send.pid)
    assert left is not None and not left.connected and not left.removed
    send.remove(now - 100)
    whole = first + second
    res = send.post(
        second,
        seq=1,
        final=True,
        file_sha=sha256_hex(pcm_wav_header(len(whole)) + whole),
    )
    assert res.status_code == 200, res.text
    assert res.json()["file_ack"] is True
    assert res.json()["landed"] is True


def test_restoring_an_ended_room_reopens_the_send(send: _Send) -> None:
    _cut_at(send, 3_000)
    _host_cmd(send.svc, "Stop", now=_now())
    share = ShareService(send.ws)
    share.revoke_room(send.sid, restorable_for=600)
    assert send.post(_pcm(100), final=True).status_code in (403, 404)
    assert send.stored() == []
    share.restore_room(send.sid)
    res = send.post(_pcm(100), final=True)
    assert res.status_code == 200, res.text


def test_a_segment_ending_at_the_cut_is_accepted(send: _Send) -> None:
    _cut_at(send, 3_000)
    res = send.post(_pcm(2_000), offset=1_000, final=True)
    assert res.status_code == 200, res.text
    assert res.json()["file_ack"] is True
    assert "clips" not in res.json()


def test_an_earlier_stopped_take_and_the_removal_take_are_accepted(send: _Send) -> None:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - 9_000)
    _host_cmd(send.svc, "Stop", now=now - 7_000)
    _host_cmd(send.svc, "Start", now=now - 5_000)
    send.remove(now - 4_000)
    for take, ms in ((0, 2_000 + REMOVED_SEND_SLACK_MS), (1, 1_000)):
        res = send.post(_pcm(ms), take=take, final=True)
        assert res.status_code == 200, res.text


def test_an_upload_started_before_the_removal_resumes(send: _Send) -> None:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - 3_100)
    first, second = _pcm(1_000), _pcm(2_000, 7)
    assert send.post(first, parts=2).status_code == 200
    send.remove(now - 100)
    whole = first + second
    res = send.post(
        second,
        seq=1,
        final=True,
        file_sha=sha256_hex(pcm_wav_header(len(whole)) + whole),
    )
    assert res.status_code == 200, res.text
    assert res.json()["file_ack"] is True


@pytest.mark.parametrize(
    ("ms", "offset", "segment"),
    [
        pytest.param(3_002, 0, 0, id="part_past_the_cut"),
        pytest.param(2_000, 1_002, 0, id="offset_past_the_cut"),
        pytest.param(100, None, 0, id="no_offset"),
        pytest.param(100, 0, 5_000, id="segment_index_over_cap"),
    ],
)
def test_what_crosses_the_cut_is_refused_with_nothing_written(
    send: _Send, ms: int, offset: int | None, segment: int
) -> None:
    _cut_at(send, 3_000)
    res = send.post(_pcm(ms), offset=offset, segment=segment, final=True)
    assert res.status_code == 400, res.text
    assert send.stored() == []


def test_a_segment_cannot_grow_past_the_cut(send: _Send) -> None:
    _cut_at(send, 3_000)
    assert send.post(_pcm(2_000), parts=2).status_code == 200
    res = send.post(_pcm(1_002, 3), seq=1, parts=2)
    assert res.status_code == 400, res.text
    assert send.stored() == [(0, 0, [0])]


def test_false_low_offsets_cannot_add_up_past_the_agreed_length(send: _Send) -> None:
    _cut_at(send, 3_000)
    assert send.post(_pcm(3_000), final=True).status_code == 200
    assert send.post(_pcm(400, 1), segment=1, final=True).status_code == 200
    res = send.post(_pcm(101, 2), segment=2, final=True)
    assert res.status_code == 400, res.text
    assert [row[1] for row in send.stored()] == [0, 1]


def test_sent_bytes_and_position_cannot_change(send: _Send) -> None:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - 3_100)
    assert send.post(_pcm(500), offset=200, parts=2).status_code == 200
    send.remove(now - 100)
    changed = send.post(_pcm(500, 9), offset=200, parts=2)
    assert changed.status_code == 400, changed.text
    moved = send.post(_pcm(500), offset=0, parts=2)
    assert moved.status_code == 400, moved.text
    recounted = send.post(_pcm(100, 2), offset=200, seq=1, parts=3)
    assert recounted.status_code == 400, recounted.text
    assert send.stored() == [(0, 0, [0])]


@pytest.mark.parametrize(("ms", "offset", "status"), [(1_000, 2_000, 200), (1_501, 0, 400)])
def test_a_late_accepter_sends_no_more_than_the_agreed_time(
    send: _Send, ms: int, offset: int, status: int
) -> None:
    now = _now()
    _guest_consent(send.svc, send.pid, name="Ava", accepted=False, seq=4)
    _host_cmd(send.svc, "Start", now=now - 3_100)
    send.svc.submit(
        RecordCommand.parse(
            command_type="Consent",
            payload={"accepted": True, "display_name": "Ava"},
            client_id="Ava",
            role="guest",
            participant_id=send.pid,
            client_seq=5,
        ),
        capabilities=["join", "monitor"],
        now_wall_ms=now - 1_100,
    )
    send.remove(now - 100)
    res = send.post(_pcm(ms), offset=offset, final=True)
    assert res.status_code == status, res.text
    assert len(send.stored()) == (1 if status == 200 else 0)


def test_an_empty_final_for_a_segment_that_holds_nothing_writes_no_row(send: _Send) -> None:
    _cut_at(send, 3_000)
    _host_cmd(send.svc, "Stop", now=_now())
    stalled = unsaved_takes(send.ws.project).stalled
    for segment in (0, 7):
        res = send.post(b"", segment=segment, final=True)
        assert res.status_code == 400, res.text
    assert send.stored() == []
    assert unsaved_takes(send.ws.project).stalled == stalled


def test_an_empty_final_completes_a_held_segment(send: _Send) -> None:
    _cut_at(send, 3_000)
    data = _pcm(500)
    assert send.post(data, parts=1).status_code == 200
    res = send.post(b"", final=True, file_sha=sha256_hex(pcm_wav_header(len(data)) + data))
    assert res.status_code == 200, res.text
    assert res.json()["file_ack"] is True


def test_a_refused_persons_next_part_is_refused_and_end_room_is_not_told_to_wait(
    send: _Send,
) -> None:
    removed_at = _cut_at(send, 2_000)
    _host_cmd(send.svc, "Stop", now=removed_at + 50)
    first = send.post(_pcm(100), parts=2)
    assert first.status_code == 200, first.text
    assert unsaved_takes(send.ws.project).stalled == 0

    refuse_removed_audio(send.ws.project, send.sid, send.pid)

    reply = send.post(_pcm(100, 1), seq=1, final=True)
    assert reply.status_code == 403, reply.text
    assert unsaved_takes(send.ws.project).stalled == 1


def test_room_tone_is_refused(send: _Send) -> None:
    _cut_at(send, 3_000)
    res = send.post(_pcm(100), offset=None, final=True, kind="room_tone")
    assert res.status_code == 403, res.text
    deleted = send.client.delete(
        f"/api/rec/{send.token}/upload", params={"kind": "room_tone"}, headers=send.headers()
    )
    assert deleted.status_code == 403
    assert deleted.json()["detail"] == _REFUSED
    assert send.status().json()["room_tone_status"] == []


def test_takes_the_guest_was_not_in_are_refused(send: _Send) -> None:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - 9_000)
    _guest_consent(send.svc, send.pid, name="Ava", accepted=False, seq=4)
    _host_cmd(send.svc, "Stop", now=now + 1)
    _guest_consent(send.svc, send.pid, name="Ava", accepted=True, seq=5)
    _host_cmd(send.svc, "Start", now=now + 2)
    send.remove(now + 3)
    _host_cmd(send.svc, "Stop", now=now + 4)
    _host_cmd(send.svc, "Start", now=now + 5)
    for take in (0, 2, 7):
        res = send.post(_pcm(1), take=take, final=True)
        assert res.status_code == 403, (take, res.text)
    assert send.stored() == []
    assert [t["take_index"] for t in send.status().json()["removed_send"]["takes"]] == [1]


def test_a_discarded_take_is_refused(send: _Send) -> None:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - 3_000)
    _host_cmd(send.svc, "Stop", now=now - 2_000)
    send.remove(now - 100)
    assert send.status().status_code == 200
    RecordControlService(send.ws).discard_take(0)
    res = send.post(_pcm(100), final=True)
    assert res.status_code == 403, res.text
    status = send.status()
    assert status.status_code == 403
    assert status.json()["detail"] == _REFUSED


def test_the_status_reply_names_a_discarded_take(send: _Send) -> None:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - 9_000)
    _host_cmd(send.svc, "Stop", now=now - 7_000)
    _host_cmd(send.svc, "Start", now=now - 3_000)
    send.remove(now - 100)
    RecordControlService(send.ws).discard_take(0)
    body = send.status().json()["removed_send"]
    assert [take["take_index"] for take in body["takes"]] == [1]
    assert body["discarded_takes"] == [0]


def test_the_host_can_discard_a_take_a_removed_guest_left_unfinished(send: _Send) -> None:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - 3_100)
    assert send.post(_pcm(200), parts=2).status_code == 200
    _host_cmd(send.svc, "Stop", now=now - 2_000)
    send.remove(now - 100)
    RecordControlService(send.ws).discard_take(0)
    assert send.stored() == []
    assert send.post(_pcm(200, 3), seq=1, parts=2).status_code == 403
    assert send.status().status_code == 403


@pytest.mark.parametrize(("lease", "status"), [("nope", 403), (None, 200)])
def test_an_upload_does_not_wait_for_a_room_command(
    send: _Send, lease: str | None, status: int
) -> None:
    _cut_at(send, 3_000)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with send.svc._authority_lock:
            posted = pool.submit(send.post, _pcm(100), parts=2, headers=send.headers(lease=lease))
            res = posted.result(timeout=5)
    assert res.status_code == status, res.text


def test_two_parallel_parts_that_only_fit_alone_store_one(send: _Send) -> None:
    _cut_at(send, 3_000)
    uploader = RecordUploadService(send.ws.project)

    def store(segment: int) -> bool:
        data = _pcm(2_000, segment)
        try:
            uploader.ingest_part(
                session_id=send.sid,
                take_index=0,
                participant_id=send.pid,
                segment_index=segment,
                part_seq=0,
                data=data,
                digest=sha256_hex(data),
                options=UploadPartOptions(
                    join_offset_ms=0, removed_cut=RemovedCut(3_000, 3_500, True)
                ),
            )
        except RecordUploadError:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(store, (0, 1)))
    assert results == [False, True]
    assert len(send.stored()) == 1


@pytest.mark.parametrize(("ms", "status"), [(3_002, 400), (2_000, 200)])
def test_a_removal_during_the_body_read_applies_the_cut(
    send: _Send, monkeypatch: pytest.MonkeyPatch, ms: int, status: int
) -> None:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - 3_100)
    real_read = upload_http.read_body_capped

    async def _read_then_remove(request, limit):
        data = await real_read(request, limit)
        send.remove(now - 100)
        return data

    monkeypatch.setattr(upload_http, "read_body_capped", _read_then_remove)
    res = send.post(_pcm(ms), final=True)
    assert res.status_code == status, res.text
    assert len(send.stored()) == (1 if status == 200 else 0)


def _direct_body(send: _Send, data: bytes) -> dict[str, Any]:
    return {
        "take_index": 0,
        "segment_index": 0,
        "part_seq": 0,
        "sha256": sha256_hex(data),
        "join_offset_ms": 0,
    }


def _store_client(monkeypatch: pytest.MonkeyPatch) -> _FakeMemoryStore:
    store = _FakeMemoryStore()
    monkeypatch.setattr(upload_direct_route, "_resolve_store_client", lambda: store)
    monkeypatch.setattr(upload_direct_route, "cached_guest_put_cors", lambda _u, _o: "ok")
    return store


def _presign(send: _Send, data: bytes):
    body = {**_direct_body(send, data), "byte_length": len(data)}
    del body["join_offset_ms"]
    return send.client.post(
        f"/api/rec/{send.token}/upload/presign", json=body, headers=send.headers()
    )


def _commit(send: _Send, data: bytes, key: str):
    body = {**_direct_body(send, data), "object_key": key}
    return send.client.post(
        f"/api/rec/{send.token}/upload/commit", json=body, headers=send.headers()
    )


def test_direct_upload_is_not_offered_or_accepted_after_removal(
    send: _Send, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store_client(monkeypatch)
    _host_cmd(send.svc, "Start", now=_now() - 3_100)
    data = _pcm(100)
    key = _presign(send, data).json()["object_key"]
    store.objects[key] = data
    send.remove(_now() - 100)

    assert _presign(send, data).json() == {"mode": "relay"}
    res = _commit(send, data, key)
    assert res.status_code == 409, res.text
    assert res.headers["x-sharecut-error-code"] == "direct_upload_unavailable"
    assert key not in store.objects
    assert send.stored() == []


def test_a_removal_during_commit_stores_nothing(
    send: _Send, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store_client(monkeypatch)
    _host_cmd(send.svc, "Start", now=_now() - 3_100)
    data = _pcm(100)
    key = _presign(send, data).json()["object_key"]
    store.objects[key] = data
    real_head = store.head_object

    def _head_then_remove(object_key: str):
        head = real_head(object_key)
        send.remove(_now() - 100)
        return head

    monkeypatch.setattr(store, "head_object", _head_then_remove)
    res = _commit(send, data, key)
    assert res.status_code == 409, res.text
    assert key not in store.objects
    assert send.stored() == []


def test_removed_send_timing_stops_at_stop_or_removal_without_upload_slack(send: _Send) -> None:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - 6000)
    _host_cmd(send.svc, "Stop", now=now - 5000)
    _host_cmd(send.svc, "Start", now=now - 4000)
    _host_cmd(send.svc, "Pause", now=now - 3000)
    send.remove(now - 2000)
    _host_cmd(send.svc, "Resume", now=now - 1000)
    _host_cmd(send.svc, "Pause", now=now - 500)
    first, paused = send.status().json()["removed_send"]["takes"]
    assert first["limit_ms"] == paused["limit_ms"] == 1000 + REMOVED_SEND_SLACK_MS
    assert first["timing"]["stopped_wall_ms"] == now - 5000
    assert first["timing"]["consent_windows"] == {
        send.pid: [{"start_wall_ms": now - 6000, "end_wall_ms": now - 5000}]
    }
    assert paused["timing"]["stopped_wall_ms"] == now - 2000
    assert paused["timing"]["pauses"] == [
        {"seq": 0, "pause_wall_ms": now - 3000, "resume_wall_ms": now - 2000}
    ]


def test_status_shows_only_the_callers_rows_and_the_limits(send: _Send) -> None:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - 3_100)
    other = send.post(_pcm(100), headers=send.headers(send.other_pid, send.other_lease))
    assert other.status_code == 200
    assert send.post(_pcm(200), parts=2).status_code == 200
    send.remove(now - 100)
    res = send.status()
    assert res.status_code == 200, res.text
    body = res.json()
    assert set(body) == {"session_id", "segments", "room_tone_status", "removed_send"}
    assert {row["participant_id"] for row in body["segments"]} == {send.pid}
    assert body["removed_send"] == {
        "expires_wall_ms": now - 100 + REMOVED_SEND_MS,
        "takes": [
            {
                "take_index": 0,
                "limit_ms": 3_000,
                "total_ms": 3_500,
                "cut_running": True,
                "pauses": [],
                "timing": {
                    "session_start_wall_ms": now - 3100,
                    "stopped_wall_ms": now - 100,
                    "pauses": [],
                    "consent_windows": {
                        send.pid: [{"start_wall_ms": now - 3100, "end_wall_ms": now - 100}]
                    },
                },
            }
        ],
        "discarded_takes": [],
    }
    present = send.status(send.headers(send.other_pid, send.other_lease)).json()
    assert "removed_send" not in present


@pytest.mark.parametrize("who", ["wrong_lease", "others_lease", "others_id", "no_lease"])
def test_only_the_removed_guests_own_lease_works(send: _Send, who: str) -> None:
    _cut_at(send, 3_000)
    headers = {
        "wrong_lease": send.headers(lease="nope"),
        "others_lease": send.headers(lease=send.other_lease),
        "others_id": send.headers(pid=send.other_pid),
        "no_lease": {"X-Record-Participant": send.pid},
    }[who]
    res = send.post(_pcm(100), final=True, headers=headers)
    assert res.status_code == 403, res.text
    if who != "others_id":
        assert send.status(headers).status_code == 403
    assert send.stored() == []


def test_another_link_of_the_room_does_not_carry_the_send(send: _Send) -> None:
    _cut_at(send, 3_000)
    replacement = ShareService(send.ws).replace_closed_record_invite(send.room["guest"]["token"])
    res = send.post(_pcm(100), final=True, token=replacement["token"])
    assert res.status_code == 403, res.text
    assert res.json()["detail"] == _REFUSED
    assert send.post(_pcm(100), final=True).status_code == 200


def test_the_send_ends_after_24_hours(send: _Send) -> None:
    removed_at = _now() - REMOVED_SEND_MS - 100
    _host_cmd(send.svc, "Start", now=removed_at - 3_000)
    send.remove(removed_at)
    assert send.post(_pcm(100), final=True).status_code == 403
    assert send.status().status_code == 403


@pytest.mark.parametrize("how", ["end_room", "new_room", "revoke_link"])
def test_the_send_ends_with_the_room_or_the_link(send: _Send, how: str) -> None:
    _cut_at(send, 3_000)
    _host_cmd(send.svc, "Stop", now=_now())
    share = ShareService(send.ws)
    if how == "end_room":
        share.revoke_room(send.sid)
    elif how == "new_room":
        share.create_record_room()
    else:
        share.revoke(send.token)
    res = send.post(_pcm(100), final=True)
    assert res.status_code in (403, 404), res.text
    assert send.status().status_code in (403, 404)
    assert send.stored() == []


def test_a_refused_guest_is_told_so_only_with_their_own_lease(send: _Send) -> None:
    _cut_at(send, 3_000)
    _host_cmd(send.svc, "Stop", now=_now())
    refuse_removed_audio(load_project(send.ws.path), send.sid, send.pid)

    for res in (send.status(), send.post(_pcm(100), final=True)):
        assert res.status_code == 403, res.text
        assert res.headers[_CODE] == "record_removed_refused"
        assert set(res.json()) == {"detail"}
    assert send.stored() == []
    for headers in (
        send.headers(lease="nope"),
        send.headers(lease=send.other_lease),
        send.headers(pid=send.other_pid),
        {"X-Record-Participant": send.pid},
    ):
        res = send.status(headers)
        assert res.status_code == 403, res.text
        assert res.headers[_CODE] == "invalid_lease"
    present = send.status(send.headers(send.other_pid, send.other_lease))
    assert present.status_code == 200

    ShareService(send.ws).revoke_room(send.sid)
    gone = send.status()
    assert gone.status_code in (403, 404)
    assert gone.headers[_CODE] != "record_removed_refused"


def _refused_command(send: _Send, ctype: str, payload: dict[str, Any]) -> None:
    cmd = RecordCommand.parse(
        command_type=ctype,
        payload=payload,
        client_id="Ava",
        role="guest",
        participant_id=send.pid,
        client_seq=next_record_client_seq(),
    )
    with pytest.raises(ValueError, match="participant removed"):
        send.svc.submit(cmd, capabilities=["join", "monitor", "comment"])


def test_the_grant_opens_no_room_door(send: _Send) -> None:
    _cut_at(send, 3_000)
    assert send.status().status_code == 200
    assert not send.svc.verify_lease(send.pid, send.lease, share_id=send.room["guest"]["id"])

    for payload, code in (
        ({"participant_id": send.pid, "lease": send.lease}, "participant_removed"),
        ({}, "invite_closed"),
    ):
        with send.client.websocket_connect(f"/api/rec/{send.token}/ws") as sock:
            sock.send_json(
                {
                    "type": "Record",
                    "command_type": "Join",
                    "payload": {"display_name": "Ava", **payload},
                    "client_seq": 1,
                }
            )
            msg = _drain_until(sock, lambda m: m.get("type") != "Keepalive")
            assert (msg["type"], msg["code"]) == ("Error", code)
    with send.client.websocket_connect(f"/api/rec/{send.token}/ws") as sock:
        sock.send_json({"type": "Record", "command_type": "Signal", "payload": {}})
        msg = _drain_until(sock, lambda m: m.get("type") != "Keepalive")
        assert msg["code"] == "join_first"

    _refused_command(send, "Comment", {"id": "live-1", "body": "hi"})
    _refused_command(send, "Consent", {"accepted": True})
    _refused_command(send, "SegmentReport", {"take_index": 0, "segments": 9})
    with pytest.raises(ValueError, match="participant removed"):
        send.svc.signal(
            participant_id=send.pid,
            connection_id=None,
            payload={},
            role="guest",
            capabilities=["join", "monitor"],
            fanout=lambda *a, **k: pytest.fail("signalled"),
        )
    echo = send.svc.live(
        participant_id=send.pid,
        connection_id=None,
        payload={"request_id": "r1"},
        role="guest",
        capabilities=["join", "monitor"],
    )
    assert "participant_removed" in str(echo)


def test_the_link_only_routes_answer_as_they_did(send: _Send) -> None:
    """ICE servers and bootstrap take no participant, so a lease and the grant change nothing."""
    url = f"/api/rec/{send.token}"
    before = [send.client.get(f"{url}/{name}").json() for name in ("ice-servers", "bootstrap")]
    _cut_at(send, 3_000)
    for headers in ({}, send.headers()):
        after = [
            send.client.get(f"{url}/{name}", headers=headers).json()
            for name in ("ice-servers", "bootstrap")
        ]
        assert after[0] == before[0]
        assert "removed_send" not in str(after)
        assert set(after[1]) == set(before[1])


def test_no_recovery_link_for_a_removed_guest(send: _Send) -> None:
    _cut_at(send, 3_000)
    _host_cmd(send.svc, "Stop", now=_now())
    share = ShareService(send.ws)
    with pytest.raises(PermissionError, match="removed participant"):
        share.create_record_recovery_link(session_id=send.sid, participant_id=send.pid)


def test_a_late_segment_lands_where_it_was_recorded(send: _Send) -> None:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - 3_100)
    send.remove(now - 100)
    _host_cmd(send.svc, "Stop", now=now)
    bea = send.headers(send.other_pid, send.other_lease)
    assert send.post(_pcm(500, 5), headers=bea, final=True).json()["landed"] is True
    res = send.post(_pcm(2_000), offset=1_000, final=True)
    assert res.status_code == 200, res.text
    assert res.json()["landed"] is True
    project = load_project(send.ws.path)

    def clip_of(pid: str):
        (clip,) = [c for c in project.clips if c.track_id == pid]
        return clip

    ava, bea_clip = clip_of(send.pid), clip_of(send.other_pid)
    assert ava.source_end - ava.source_start == pytest.approx(2.0, abs=0.01)
    assert ava.timeline_start - bea_clip.timeline_start == pytest.approx(1.0, abs=0.01)


def test_a_partial_upload_keeps_the_normal_window_while_the_send_is_open(send: _Send) -> None:
    now = _now()
    _guest_consent(send.svc, send.other_pid, name="Bea", accepted=False, seq=4)
    _host_cmd(send.svc, "Start", now=now - 3_100)
    assert send.post(_pcm(200), parts=2).status_code == 200
    _host_cmd(send.svc, "Stop", now=now - 2_000)
    send.remove(now - 100)
    assert send.status().json()["removed_send"]["takes"]
    unsaved = unsaved_takes(send.ws.project)
    assert (unsaved.saving, unsaved.stalled) == (1, 0)
    quiet = unsaved_takes(send.ws.project, now_wall_ms=_now() + UPLOAD_GRACE_MS + 1_000)
    assert (quiet.saving, quiet.stalled) == (0, 1)


def test_a_partial_upload_that_can_no_longer_be_sent_is_stalled_at_once(send: _Send) -> None:
    now = _now()
    _guest_consent(send.svc, send.other_pid, name="Bea", accepted=False, seq=4)
    _host_cmd(send.svc, "Start", now=now - 3_100)
    assert send.post(_pcm(200), parts=2).status_code == 200
    _guest_consent(send.svc, send.pid, name="Ava", accepted=False, seq=5)
    _host_cmd(send.svc, "Stop", now=now - 100)
    send.remove(now - 50)
    unsaved = unsaved_takes(send.ws.project)
    assert (unsaved.saving, unsaved.stalled) == (0, 1)


@pytest.fixture
def videos(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[VideoRoom]:
    """A video room with two guests who accepted and no take yet started."""
    reset_host_limiters_for_tests()
    with video_room(
        minimal_project, sample_wav, monkeypatch, guests=2, stop=False, start_ms=_now() - 30_000
    ) as built:
        _host_cmd(built.service(), "Stop", now=_now() - 29_000)
        yield built


def _take(videos: VideoRoom, started_ago_ms: int, *commands: tuple[str, int]) -> int:
    """Start take 1 that long ago, then run ``commands`` at their offsets from its start."""
    started = _now() - started_ago_ms
    _host_cmd(videos.service(), "Start", now=started)
    for name, offset in commands:
        _host_cmd(videos.service(), name, now=started + offset)
    return started


def _remove(videos: VideoRoom, at: int | None = None) -> None:
    _host_cmd(
        videos.service(),
        "RemoveParticipant",
        now=_now() - 100 if at is None else at,
        payload={"participant_id": videos.guests[0].pid},
    )


def _span(videos: VideoRoom, start: float, duration: float, *, segment: int = 0, take: int = 1):
    return videos.presign(
        PAYLOAD,
        take_index=take,
        segment_index=segment,
        start_session_sec=start,
        duration_sec=duration,
    )


def _assert_taken(videos: VideoRoom, start: float, duration: float, **where: int) -> None:
    res = _span(videos, start, duration, **where)
    assert res.status_code == 200, res.text
    assert res.json()["state"] == "open"


def _assert_past(videos: VideoRoom, start: float, duration: float, **where: int) -> None:
    held = videos.store().rows_for_participant(videos.sid, videos.guests[0].pid)
    res = _span(videos, start, duration, **{"segment": 9, **where})
    assert res.status_code == 403, res.text
    assert res.headers["x-sharecut-error-code"] == "record_consent_required"
    assert videos.store().rows_for_participant(videos.sid, videos.guests[0].pid) == held


def test_a_removed_guest_sends_video_up_to_a_mid_take_removal(videos: VideoRoom) -> None:
    removed_at = _now() - 100
    _host_cmd(videos.service(), "Start", now=removed_at - 3_000)
    _remove(videos, removed_at)
    response = videos.upload(PAYLOAD, take_index=1, start_session_sec=1.0, duration_sec=2.0)
    assert response.json()["state"] == "open"
    done = videos.complete(PAYLOAD, take_index=1)
    assert done.status_code == 202, done.text
    assert videos.status().json()["segments"][0]["state"] == "uploaded"
    _assert_past(videos, 2.0, 2.0)
    _assert_past(videos, 4.0, 1.0)


def test_a_removal_after_stop_ends_video_at_the_takes_length(videos: VideoRoom) -> None:
    _take(videos, 21_000, ("Stop", 20_000))
    _remove(videos)
    _assert_taken(videos, 18.5, 2.0)
    _assert_past(videos, 21.0, 2.0)
    _assert_past(videos, 0.0, 300.0)
    _assert_past(videos, 600.0, 300.0)


def test_a_removal_during_a_pause_allows_the_recorder_overrun(videos: VideoRoom) -> None:
    started = _take(videos, 10_000, ("Pause", 3_000))
    _remove(videos, started + 9_900)
    _host_cmd(videos.service(), "Stop", now=started + 9_950)
    _assert_taken(videos, 1.0, 2.4)
    _assert_past(videos, 1.0, 2.6)


def test_video_reserved_before_the_removal_completes_past_the_takes_limit(
    videos: VideoRoom,
) -> None:
    _take(videos, 21_000, ("Stop", 20_000))
    span = {"take_index": 1, "start_session_sec": 18.0, "duration_sec": 3.5}
    assert videos.upload(PAYLOAD, **span).json()["state"] == "open"
    _remove(videos, _now())
    _assert_past(videos, 18.0, 3.5, segment=0)
    _assert_past(videos, 18.0, 3.5, segment=1)
    done = videos.complete(PAYLOAD, take_index=1)
    assert done.status_code == 202, done.text


def test_a_removal_during_a_pause_keeps_its_overrun_after_resume_and_stop(
    videos: VideoRoom,
) -> None:
    started = _take(videos, 10_000, ("Pause", 3_000))
    _remove(videos, started + 5_000)
    _assert_taken(videos, 0.0, 3.4)
    _assert_past(videos, 0.0, 3.6)
    _host_cmd(videos.service(), "Resume", now=started + 6_000)
    _assert_taken(videos, 0.0, 3.4, segment=1)
    _assert_past(videos, 4.0, 1.0)
    _host_cmd(videos.service(), "Stop", now=started + 9_950)
    _assert_taken(videos, 0.0, 3.4, segment=2)
    _assert_past(videos, 3.0, 1.0)


@pytest.mark.parametrize("why", ["declined", "started_after"])
def test_a_take_a_removed_guest_did_not_record_takes_no_video(videos: VideoRoom, why: str) -> None:
    if why == "declined":
        _take(videos, 5_000)
        consent(videos.service(), videos.guests[0], False)
        _host_cmd(videos.service(), "Stop", now=_now() - 200)
        _remove(videos)
    else:
        _remove(videos, _now() - 5_000)
        _take(videos, 3_000, ("Stop", 2_000))
    _assert_past(videos, 0.0, 1.0)
    _assert_taken(videos, 0.0, 1.0, take=0)


def test_a_discarded_take_answers_take_discarded_to_a_removed_guests_video(
    videos: VideoRoom,
) -> None:
    _take(videos, 5_000, ("Stop", 3_000))
    _remove(videos)
    RecordControlService(videos.ws).discard_take(1)
    res = _span(videos, 0.0, 1.0)
    assert res.status_code == 409, res.text
    assert res.headers["x-sharecut-error-code"] == "take_discarded"


@pytest.mark.parametrize(("duration", "status"), [(2.0, 202), (30.0, 403)])
def test_a_removal_during_video_complete_applies_the_cut(
    videos: VideoRoom, monkeypatch: pytest.MonkeyPatch, duration: float, status: int
) -> None:
    _take(videos, 5_000)
    span = {"take_index": 1, "start_session_sec": 0.0, "duration_sec": duration}
    videos.upload(PAYLOAD, **span)
    real = videos.client.list_parts

    def remove_then_list(*args: Any, **kwargs: Any) -> Any:
        monkeypatch.setattr(videos.client, "list_parts", real)
        _remove(videos)
        return real(*args, **kwargs)

    monkeypatch.setattr(videos.client, "list_parts", remove_then_list)
    res = videos.complete(PAYLOAD, take_index=1)
    assert res.status_code == status, res.text
    row = videos.row(take=1)
    assert row is not None
    assert row.state == ("uploaded" if status == 202 else "open")


@pytest.mark.parametrize("why", ["others_lease", "end_room", "other_link", "a_day_later"])
def test_a_removed_guests_video_send_closes_like_their_audio(videos: VideoRoom, why: str) -> None:
    removed_at = _now() - 100 - (REMOVED_SEND_MS if why == "a_day_later" else 0)
    _host_cmd(videos.service(), "Start", now=removed_at - 3_000)
    _remove(videos, removed_at)
    headers = dict(videos.guests[0].headers)
    token = videos.token
    if why == "others_lease":
        headers["X-Record-Lease"] = videos.guests[1].lease
    elif why == "end_room":
        ShareService(videos.ws).revoke_room(videos.sid)
    elif why == "other_link":
        token = ShareService(videos.ws).replace_closed_record_invite(token)["token"]
    responses = calls(videos, token, headers)
    for name, response in responses.items():
        assert response.status_code in (403, 404), (name, response.text)
    assert videos.store().rows_for_participant(videos.sid, videos.guests[0].pid) == []


def test_a_removed_guests_video_status_lists_only_their_rows(videos: VideoRoom) -> None:
    _take(videos, 5_000)
    assert _span(videos, 0.0, 1.0).status_code == 200
    other = videos.presign(PAYLOAD, guest=1, take_index=1, segment_index=4, duration_sec=1.0)
    assert other.status_code == 200, other.text
    _remove(videos)
    (row,) = videos.status().json()["segments"]
    assert (row["take_index"], row["segment_index"]) == (1, 0)


def _stopped_take(send: _Send, recorded_ms: int) -> int:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - recorded_ms - 1_000)
    _host_cmd(send.svc, "Stop", now=now - 1_000)
    return now


def test_a_recut_file_with_fewer_parts_replaces_an_unfinished_segment(send: _Send) -> None:
    now = _stopped_take(send, 10_000)
    assert send.post(_pcm(5_000), parts=3).status_code == 200
    send.remove(now - 100)
    cut = _pcm(10_500)
    whole = sha256_hex(pcm_wav_header(len(cut)) + cut)
    first, rest = cut[: 6_000 * _BYTES_PER_MS], cut[6_000 * _BYTES_PER_MS :]
    res = send.post(first, parts=2)
    assert res.status_code == 200, res.text
    res = send.post(rest, seq=1, final=True, file_sha=whole)
    assert res.status_code == 200, res.text
    assert res.json()["file_ack"] is True
    assert res.json()["landed"] is True
    (clip,) = [c for c in load_project(send.ws.path).clips if c.track_id == send.pid]
    assert clip.source_end - clip.source_start == pytest.approx(10.5, abs=0.01)


@pytest.mark.parametrize(
    ("ms", "seq", "parts"),
    [
        pytest.param(10_502, 0, 1, id="past-the-cut"),
        pytest.param(100, 1, 2, id="not-from-part-0"),
        pytest.param(100, 0, 4, id="more-parts"),
    ],
)
def test_a_refused_recut_keeps_what_is_held(send: _Send, ms: int, seq: int, parts: int) -> None:
    now = _stopped_take(send, 10_000)
    assert send.post(_pcm(5_000), parts=3).status_code == 200
    send.remove(now - 100)
    assert send.post(_pcm(ms, 3), seq=seq, parts=parts).status_code == 400
    assert send.stored() == [(0, 0, [0])]


def test_a_finished_segment_is_not_recut(send: _Send) -> None:
    now = _stopped_take(send, 3_000)
    whole = _pcm(2_000)
    assert send.post(whole[:96_000], parts=2).status_code == 200
    assert (
        send.post(
            whole[96_000:],
            seq=1,
            final=True,
            file_sha=sha256_hex(pcm_wav_header(len(whole)) + whole),
        ).status_code
        == 200
    )
    send.remove(now - 100)
    before = send.status().json()["segments"]
    assert send.post(_pcm(500, 9), parts=1).status_code == 400
    assert send.status().json()["segments"] == before
    assert before[0]["file_ack"] is True


def test_the_status_reply_lets_a_page_that_missed_a_pause_send_both_sides(send: _Send) -> None:
    now = _now()
    _host_cmd(send.svc, "Start", now=now - 15_100)
    _host_cmd(send.svc, "Pause", now=now - 12_100)
    _host_cmd(send.svc, "Resume", now=now - 2_100)
    send.remove(now - 100)
    (take,) = send.status().json()["removed_send"]["takes"]
    assert take == {
        "take_index": 0,
        "limit_ms": 5_000,
        "total_ms": 5_500,
        "cut_running": True,
        "pauses": [{"at_ms": 3_000, "length_ms": 10_000}],
        "timing": {
            "session_start_wall_ms": now - 15_100,
            "stopped_wall_ms": now - 100,
            "pauses": [{"seq": 0, "pause_wall_ms": now - 12_100, "resume_wall_ms": now - 2_100}],
            "consent_windows": {
                send.pid: [{"start_wall_ms": now - 15_100, "end_wall_ms": now - 100}]
            },
        },
    }
    (pause,) = take["pauses"]
    for segment, (offset, end) in enumerate(
        [(0, pause["at_ms"]), (pause["at_ms"], take["limit_ms"])]
    ):
        res = send.post(_pcm(end - offset, segment), segment=segment, offset=offset, final=True)
        assert res.status_code == 200, res.text
        assert res.json()["landed"] is True
    clips = sorted(
        (c for c in load_project(send.ws.path).clips if c.track_id == send.pid),
        key=lambda c: c.timeline_start,
    )
    assert [(c.source_start, c.source_end) for c in clips] == [
        (pytest.approx(0.0, abs=0.01), pytest.approx(3.0, abs=0.01)),
        (pytest.approx(0.0, abs=0.01), pytest.approx(2.0, abs=0.01)),
    ]
    assert clips[1].timeline_start - clips[0].timeline_start == pytest.approx(3.0, abs=0.01)
