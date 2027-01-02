"""A reported keeper index outside a take must not become a file or a debt."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.services.collaboration import ShareService
from podcast_mcp.services.record import (
    RecordSessionService,
    RecordUploadService,
    list_record_sessions,
)
from podcast_mcp.services.record.preflight import unsaved_takes
from podcast_mcp.services.record.state import TakeState
from podcast_mcp.services.record.video_landing_lead import AudioSpan, choose_lead
from test_record_landing import _ack, _cmd, _consent_guest, _isolate, _seed
from test_record_segment_report import _send


@pytest.fixture
def room(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    monkeypatch.delenv("PODCAST_SESSION_AUTHZ", raising=False)
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    info = ShareService(ws).create_record_room()
    svc, pid, lease = _consent_guest(ws, info)
    svc.submit(_cmd("Start"), now_wall_ms=1000)
    svc.submit(_cmd("Pause"), now_wall_ms=2000)
    svc.submit(_cmd("Resume"), now_wall_ms=3000)
    svc.submit(_cmd("Stop"), now_wall_ms=4000)
    headers = {"X-Record-Participant": pid, "X-Record-Lease": lease}
    url = f"/api/rec/{info['guest']['token']}/upload/exclude"
    _send(svc, pid, {"take_index": 0, "segments": 2})
    return ws, svc, pid, TestClient(create_app()), url, headers


def _index(svc, index=0, start=2000, end=2010):
    return {
        "session_id": svc.session_id,
        "take_index": 0,
        "segment_index": index,
        "start_wall_ms": start,
        "end_wall_ms": end,
    }


def _person(ws, pid):
    sessions = list_record_sessions(ws.project)
    return next(p for p in sessions[0]["participants"] if p["participant_id"] == pid)


def test_authentication_and_authoritative_bounds(room):
    ws, svc, pid, client, url, headers = room
    body = _index(svc)
    for hdr in [{"X-Record-Participant": pid}, {**headers, "X-Record-Participant": "p_host"}]:
        assert client.post(url, json=body, headers=hdr).status_code == 403
    for bad in [
        {"session_id": "wrong"},
        {"take_index": 1},
        {"segment_index": -1},
        {"segment_index": True},
        {"segment_index": 1000},
        {"start_wall_ms": 1999},
        {"end_wall_ms": 3001},
        {"end_wall_ms": 2000},
        {"start_wall_ms": 3999, "end_wall_ms": 4001},
        {"participant_id": "p_host"},
        {"end_wall_ms": 2**53 - 1},
    ]:
        r = client.post(url, json={**body, **bad}, headers=headers)
        assert 400 <= r.status_code < 500, r.text
    assert svc.snapshot()["takes"][0]["excluded_segments"] == {}
    assert unsaved_takes(ws.project, now_wall_ms=4001).saving == 1


def test_exclusions_are_durable_indexed_and_never_a_file_ack(room):
    ws, svc, pid, client, url, headers = room
    for body in [_index(svc, 1, 4000, 4010), _index(svc, 1, 4000, 4010)]:
        r = client.post(url, json=body, headers=headers)
        assert r.json() == {"excluded": True}, r.text
        assert _person(ws, pid)["missing_takes"] == [0]
    _send(svc, pid, {"take_index": 0, "segments": 1}, seq=11)
    assert client.post(url, json=_index(svc, end=3000), headers=headers).json() == {
        "excluded": True
    }
    take = RecordSessionService(ws.project, session_id=svc.session_id).snapshot()["takes"][0]
    assert take["excluded_segments"] == {pid: [0, 1]}
    assert take["segment_reports"][pid] == 2
    assert RecordUploadService(ws.project).status(session_id=svc.session_id)["segments"] == []
    assert unsaved_takes(ws.project, now_wall_ms=4001).takes == 0
    assert unsaved_takes(ws.project, now_wall_ms=9999999).stalled == 0
    person = _person(ws, pid)
    assert person["missing_takes"] == person["landed_takes"] == []
    assert person["not_recorded_takes"] == [0]
    del take["excluded_segments"]
    assert TakeState.model_validate(take).excluded_segments == {}


def test_verified_audio_wins_before_or_after_an_exclusion(room):
    ws, svc, pid, client, url, headers = room
    uploader = RecordUploadService(ws.project)
    assert client.post(url, json=_index(svc), headers=headers).status_code == 200
    for idx in [0, 1]:
        _ack(
            uploader,
            session_id=svc.session_id,
            take=0,
            pid=pid,
            segment=idx,
            join_offset_ms=idx * 100,
        )
        assert client.post(url, json=_index(svc, idx), headers=headers).status_code == 400
    assert svc.snapshot()["takes"][0]["excluded_segments"] == {}
    rows = uploader.status(session_id=svc.session_id)["segments"]
    assert len(rows) == 2 and all(row["file_ack"] for row in rows)


def test_host_and_bound_recovery_can_settle_an_index_after_room_replacement(room):
    ws, svc, pid, client, _url, _headers = room
    path = {"path": str(ws.path)}
    r = client.post("/api/record/upload/exclude", params=path, json=_index(svc))
    assert r.json() == {"excluded": True}, r.text
    assert svc.snapshot()["takes"][0]["excluded_segments"] == {"p_host": [0]}
    share = ShareService(ws)
    sid = svc.session_id
    share.revoke_room(sid)
    link = share.create_record_recovery_link(session_id=sid, participant_id=pid)
    new = share.create_record_room()
    base = f"/api/rec/{link['token']}"
    lease_free = {"X-Record-Participant": pid}
    status = client.get(base + "/upload", headers=lease_free)
    assert status.status_code == 200 and status.headers["cache-control"] == "no-store"
    assert status.json()["session_id"] == sid and "server_time_ns" not in status.json()
    assert (
        client.post(
            base + "/upload/exclude", headers={"X-Record-Participant": "p_host"}, json=_index(svc)
        ).status_code
        == 403
    )
    for idx in [1, 0]:
        r = client.post(base + "/upload/exclude", headers=lease_free, json=_index(svc, idx))
        assert r.json() == {"excluded": True}, r.text
    take = client.get(base + "/bootstrap").json()["takes"][0]
    assert take["excluded_segments"] == [0, 1]
    assert take["session_start_wall_ms"] == 1000
    assert take["pauses"][0]["pause_wall_ms"] == 2000
    assert _person(ws, pid)["not_recorded_takes"] == [0]
    assert RecordSessionService.active_session_id(ws.project) == new["session_id"]


def test_camera_lead_requires_real_audio_and_every_other_index_accounted_for():
    span = AudioSpan(1, 1, 0.25, True)
    assert choose_lead(start_sec=0, length_sec=3, spans=[span], owed=2) is None
    assert choose_lead(start_sec=0, length_sec=3, spans=[], owed=1, excluded=[0]) is None
    lead = choose_lead(start_sec=0, length_sec=3, spans=[span], owed=2, excluded=[0])
    assert lead and lead.segment_index == 1


@pytest.mark.parametrize("event", ["removed", "expired", "discarded"])
def test_no_resolution_after_authority_lapses(room, event):
    ws, svc, pid, client, url, headers = room
    if event == "removed":
        svc.submit(_cmd("RemoveParticipant", payload={"participant_id": pid}), now_wall_ms=5000)
    elif event == "expired":
        svc._participants.revoke(pid, session_id=svc.session_id)
    else:
        RecordUploadService(ws.project).tombstone_take(svc.session_id, 0)
    r = client.post(url, json=_index(svc), headers=headers)
    assert r.status_code == 403, r.text
    assert svc.snapshot()["takes"][0]["excluded_segments"] == {}


def test_wait_for_stop_and_resolve_a_pause_through_stop(room):
    _ws, svc, _pid, client, url, headers = room
    svc.submit(_cmd("Start"), now_wall_ms=5000)
    svc.submit(_cmd("Pause"), now_wall_ms=6000)
    body = {**_index(svc, 0, 6000, 6010), "take_index": 1}
    assert client.post(url, json=body, headers=headers).status_code == 400
    svc.submit(_cmd("Stop"), now_wall_ms=6005)
    assert client.post(url, json=body, headers=headers).json() == {"excluded": True}


def test_exclusion_does_not_hide_missing_resumed_audio_without_a_report(room):
    _ws, svc, pid, _client, _url, _headers = room
    base = int(svc.snapshot()["server_time_ns"] / 1e6) + 1000
    svc.submit(_cmd("Start"), now_wall_ms=base)
    svc.submit(_cmd("Pause"), now_wall_ms=base + 100)
    svc.submit(_cmd("Resume"), now_wall_ms=base + 200)
    svc.submit(_cmd("Stop"), now_wall_ms=base + 300)
    from podcast_mcp.services.record.state import RecordSnapshot, find_participant, owed_segments

    snap = RecordSnapshot.model_validate(svc.snapshot())
    guest = find_participant(snap, pid)
    assert guest is not None
    take = snap.takes[1]
    assert pid not in take.segment_reports
    take.excluded_segments[pid] = [0]
    assert owed_segments(take, guest, -1) == 2


def test_one_excluded_index_and_one_landed_clip_leave_no_missing_upload(room):
    from podcast_mcp.services.record import RecordLandingService

    ws, svc, pid, client, url, headers = room
    assert client.post(url, json=_index(svc), headers=headers).status_code == 200
    uploader = RecordUploadService(ws.project)
    _ack(uploader, session_id=svc.session_id, take=0, pid=pid, segment=1, join_offset_ms=1010)
    assert unsaved_takes(ws.project, now_wall_ms=4001).landable == 1
    RecordLandingService(ws, session_id=svc.session_id).land(align=lambda _p: None)
    person = _person(ws, pid)
    assert person["missing_takes"] == []
    assert person["landed_takes"] == [0]
    assert not unsaved_takes(ws.project, now_wall_ms=4001).takes


def test_open_a_legacy_database_and_reopen_exclusions_without_touching_audio(tmp_path):
    import sqlite3
    from contextlib import closing

    from podcast_mcp.services.record.upload_store import RecordUploadStore

    db = tmp_path / "sync.db"
    with closing(sqlite3.connect(db)) as old:
        old.executescript("""
            CREATE TABLE record_upload_parts (
                session_id TEXT NOT NULL,
                take_index INTEGER NOT NULL,
                participant_id TEXT NOT NULL,
                segment_index INTEGER NOT NULL,
                part_seq INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                byte_length INTEGER NOT NULL,
                acked_ns INTEGER NOT NULL,
                PRIMARY KEY(session_id,take_index,participant_id,segment_index,part_seq)
            );
            INSERT INTO record_upload_parts VALUES ('s',0,'p',0,0,'old',4096,1);
        """)
    with closing(RecordUploadStore(db)) as first:
        assert not first.exclude_segment(("s", 0, "p", 0), 2000, 2010)
        assert first.exclude_segment(("s", 0, "p", 1), 2000, 2010)
    with closing(RecordUploadStore(db)) as reopened:
        assert reopened.exclusions("s") == {0: {"p": [1]}}
        assert (
            reopened.part_sha256(
                session_id="s", take_index=0, participant_id="p", segment_index=0, part_seq=0
            )
            == "old"
        )
        reopened.note_inbox_segment("envelope", ("s", 0, "p", 1), None)
        assert reopened.exclusions("s") == {}
        assert not reopened.exclude_segment(("s", 0, "p", 1), 2000, 2010)
        reopened.tombstone_take("s", 0)
        assert not reopened.exclude_segment(("s", 0, "p", 1), 2000, 2010)


def test_live_upload_status_samples_the_room_clock_inside_the_uncached_request(room):
    ws, svc, _pid, client, url, headers = room
    for route, query in [
        (url.removesuffix("/exclude"), {}),
        ("/api/record/upload", {"path": str(ws.path)}),
    ]:
        before = svc.snapshot()["server_time_ns"]
        r = client.get(route, headers=headers, params=query)
        after = svc.snapshot()["server_time_ns"]
        assert r.status_code == 200, r.text
        assert r.headers["cache-control"] == "no-store"
        assert r.json()["session_id"] == svc.session_id
        assert before <= r.json()["server_time_ns"] <= after
    stale = RecordSessionService(ws.project, session_id="another")
    assert stale.upload_clock_ns(1) is None


def test_guest_status_is_dated_before_auth_but_only_returned_after_it(room, monkeypatch):
    from podcast_mcp.gui.routes import record_share
    from podcast_mcp.services.record import room_clock

    _ws, svc, _pid, client, url, headers = room
    check = record_share.check_share_token
    elapsed = room_clock._elapsed_ns

    def verify(*args, **kwargs):
        monkeypatch.setattr(room_clock, "_elapsed_ns", lambda: elapsed() + 26_000_000)
        return check(*args, **kwargs)

    monkeypatch.setattr(record_share, "check_share_token", verify)
    route = url.removesuffix("/exclude")
    before = svc.snapshot()["server_time_ns"]
    r = client.get(route, headers=headers, params={"arrival": 1})
    after = svc.snapshot()["server_time_ns"]
    assert before <= r.json()["server_time_ns"] <= after - 26_000_000
    denied = client.get(route, headers={**headers, "X-Record-Lease": "bad"})
    assert denied.status_code == 403 and "server_time_ns" not in denied.json()
