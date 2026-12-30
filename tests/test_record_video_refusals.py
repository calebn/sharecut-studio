"""Presign keeps why it refused a guest's camera video, without changing the guest's answer."""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.test_record_landing import _cmd
from tests.video_guest_fixtures import (
    VideoRoom,
    consent,
    fake_digest,
    presign_body,
    sha,
    video_room,
)

from podcast_mcp.gui.routes import record_video_upload as route
from podcast_mcp.gui.server import create_app
from podcast_mcp.services.record import video_refusals, video_upload_caps
from podcast_mcp.services.record.upload import RecordUploadError, RecordUploadService
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests
from podcast_mcp.services.session_sync import sync_db_path

PAYLOAD = b"video" * 100
GIB = 1024**3
_STORE = "podcast_mcp.services.record.video_segment_store"


@pytest.fixture
def room(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[VideoRoom]:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch) as built:
        yield built


def noted(room: VideoRoom) -> list[tuple[int, int, str]]:
    room.store()
    with sqlite3.connect(sync_db_path(room.ws.project)) as conn:
        return conn.execute(
            "SELECT take_index, segment_index, reason FROM record_video_refusals "
            "ORDER BY take_index, segment_index"
        ).fetchall()


def _answer(response: Any) -> tuple[int, Any, str | None, str | None, str | None]:
    return (
        response.status_code,
        response.json(),
        response.headers.get("cache-control"),
        response.headers.get("retry-after"),
        response.headers.get("x-sharecut-error-code"),
    )


def _assert_unavailable(response: Any) -> None:
    assert _answer(response) == (200, {"mode": "unavailable"}, "no-store", None, None)


def _unusable(room: VideoRoom, monkeypatch: pytest.MonkeyPatch, why: str) -> dict[str, str]:
    """Take the bucket away in one of the ways it can be missing; the headers to send with."""
    headers = dict(room.guests[0].headers)
    if why == "loopback":
        del headers["X-ShareCut-Relayed"]
    elif why == "no_bucket":
        monkeypatch.setattr(route, "_store_client", lambda: None)
    elif why == "signing":

        def fail(*_a: Any, **_k: Any) -> str:
            raise RuntimeError("no signer")

        monkeypatch.setattr(room.client, "presign_upload_part", fail)
    else:
        monkeypatch.setattr(route, "cached_guest_put_cors", lambda *_a, **_k: "blocked")
    return headers


def _ask(room: VideoRoom, why: str, headers: dict[str, str]) -> Any:
    http = room.http
    if why == "loopback":
        http = TestClient(create_app(), base_url="http://127.0.0.1")
    return http.post(room.url("/presign"), json=presign_body(PAYLOAD), headers=headers)


_WHY = ["loopback", "no_bucket", "signing", "cors_blocked"]


@pytest.mark.parametrize("why", _WHY)
def test_video_that_nothing_can_take_while_the_hosts_page_is_away_is_noted(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    room.host_leaves()
    _assert_unavailable(_ask(room, why, _unusable(room, monkeypatch, why)))
    assert noted(room) == [(0, 0, "host_away")]


@pytest.mark.parametrize("why", _WHY)
def test_without_a_usable_bucket_nothing_is_noted_while_the_hosts_page_takes_the_video(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    assert _ask(room, why, _unusable(room, monkeypatch, why)).json()["mode"] == "peer"
    assert noted(room) == []


def test_a_ticket_for_the_hosts_page_clears_an_earlier_refusal(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(route, "_store_client", lambda: None)
    room.host_leaves()
    _assert_unavailable(room.presign(PAYLOAD))
    room.service().join(role="host", display_name="Host", client_id="host", connection_id="h1")
    assert room.presign(PAYLOAD).json()["mode"] == "peer"
    assert noted(room) == []


def test_a_page_that_is_away_for_a_moment_is_not_counted_until_the_room_has_ended(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(route, "_store_client", lambda: None)
    room.host_leaves()
    _assert_unavailable(room.presign(PAYLOAD))
    assert room.store().session_totals(room.sid).refusals == []
    [counted] = room.store().session_totals(room.sid, ended=True).refusals
    assert counted.reason.value == "host_away"


def test_a_bucket_that_cannot_be_reached_is_noted_and_a_later_success_clears_it(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as broken:
        broken.setattr(route, "cached_guest_put_cors", lambda *_a, **_k: "unknown")
        status, body, cache, retry, code = _answer(room.presign(PAYLOAD))
    assert (status, cache, retry, code) == (503, "no-store", "15", "video_store_error")
    assert body["detail"]
    assert noted(room) == [(0, 0, "store_unreachable")]
    assert room.presign(PAYLOAD).json()["mode"] == "direct"
    assert noted(room) == []


def test_a_bucket_that_fails_after_the_row_is_reserved_stays_noted(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*_a: Any, **_k: Any) -> Any:
        raise OSError("down")

    monkeypatch.setattr("podcast_mcp.services.record.video_guest_upload.plan_video_multipart", down)
    for _ in range(2):
        assert room.presign(PAYLOAD).status_code == 503
    assert noted(room) == [(0, 0, "store_unreachable")]


def test_a_segment_past_what_the_take_lasted_is_noted(room: VideoRoom) -> None:
    assert room.presign(PAYLOAD, duration_sec=900.0).status_code == 200
    status, _body, cache, _retry, code = _answer(
        room.presign(PAYLOAD, segment_index=1, duration_sec=20.5)
    )
    assert (status, cache, code) == (413, "no-store", "video_quota_exceeded")
    assert noted(room) == [(0, 1, "session_full")]
    assert room.row(segment=1) is None
    assert room.presign(PAYLOAD, segment_index=2, duration_sec=20.0).status_code == 200


def test_bytes_past_what_the_length_could_hold_are_noted_as_too_large(room: VideoRoom) -> None:
    response = room.presign(PAYLOAD, declared_bytes=GIB, duration_sec=2.0)
    assert response.status_code == 413
    assert response.headers["x-sharecut-error-code"] == "video_segment_too_large"
    assert noted(room) == [(0, 0, "too_large")]


def test_a_page_that_recorded_through_a_pause_it_missed_can_send_all_of_it(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        service = built.service()
        service.submit(_cmd("Pause"), now_wall_ms=600_000)
        service.submit(_cmd("Resume"), now_wall_ms=2_400_000)
        service.submit(_cmd("Stop"), now_wall_ms=3_000_000)
        answers = [
            built.presign(
                PAYLOAD, segment_index=n, start_session_sec=300.0 * n, duration_sec=300.0
            ).status_code
            for n in range(10)
        ]
        assert answers == [200] * 10
        assert noted(built) == []


@pytest.mark.parametrize("paused", [False, True])
def test_a_running_take_takes_as_much_as_it_has_lasted(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    paused: bool,
) -> None:
    reset_host_limiters_for_tests()
    started = time.time_ns() // 1_000_000 - 1_000_000
    with video_room(
        minimal_project, sample_wav, monkeypatch, stop=False, start_ms=started
    ) as built:
        if paused:
            built.service().submit(_cmd("Pause"), now_wall_ms=started + 10_000)
        assert built.presign(PAYLOAD, duration_sec=900.0).status_code == 200
        assert built.presign(PAYLOAD, segment_index=1, duration_sec=900.0).status_code == 200
        response = built.presign(PAYLOAD, segment_index=2, duration_sec=200.0)
        assert response.status_code == 413
        assert response.headers["x-sharecut-error-code"] == "video_quota_exceeded"
        assert noted(built) == []
        assert built.row(segment=2) is None


def test_a_row_cap_is_noted_as_a_session_limit(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(f"{_STORE}.VIDEO_PARTICIPANT_MAX_ROWS", 1)
    assert room.presign(PAYLOAD).status_code == 200
    assert room.presign(PAYLOAD, segment_index=1).status_code == 413
    assert noted(room) == [(0, 1, "session_full")]


def test_a_segment_that_is_too_large_is_noted(room: VideoRoom) -> None:
    response = room.presign(PAYLOAD, declared_bytes=4 * 1024**3 + 1)
    assert response.status_code == 413
    assert response.headers["x-sharecut-error-code"] == "video_segment_too_large"
    assert noted(room) == [(0, 0, "too_large")]


@pytest.mark.parametrize("why", ["conflict", "bad_parts"])
def test_a_segment_the_host_cannot_accept_is_noted(room: VideoRoom, why: str) -> None:
    if why == "conflict":
        room.upload(PAYLOAD)
        assert room.complete(PAYLOAD).status_code == 202
        response = room.presign(b"other" * 100)
        assert response.status_code == 409
        assert response.headers["x-sharecut-error-code"] == "video_segment_conflict"
    else:
        body = {**presign_body(PAYLOAD), "parts": [{"n": 2, "digest_b64": fake_digest()}]}
        response = room.http.post(room.url("/presign"), json=body, headers=room.guests[0].headers)
        assert response.status_code == 400, response.text
    assert noted(room) == [(0, 0, "rejected")]


def test_video_past_what_they_agreed_to_is_noted(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        consent(built.service(), built.guests[0], False, at_ms=1_000)
        response = built.presign(PAYLOAD, start_session_sec=30.0)
        assert response.status_code == 403
        assert response.headers["x-sharecut-error-code"] == "record_consent_required"
        assert noted(built) == [(0, 0, "not_agreed")]


@pytest.mark.parametrize("why", ["lease", "take", "schema", "limited", "discarded", "purge"])
def test_nothing_is_noted_for_refusals_the_host_is_not_told(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    monkeypatch.setattr(f"{_STORE}.VIDEO_PARTICIPANT_MAX_ROWS", 0)
    over: dict[str, Any] = {}
    if why == "lease":
        room.guests[0].lease = "0" * 32
    elif why == "take":
        over["take_index"] = 7
    elif why == "schema":
        over["duration_sec"] = 901.0
    elif why == "limited":
        monkeypatch.setattr(route, "rate_limit_record_link", _limited)
    elif why == "discarded":
        monkeypatch.setattr(
            RecordUploadService, "tombstoned_takes", lambda *_a, **_k: frozenset({0})
        )
    else:

        def purging(*_a: Any, **_k: Any) -> Any:
            raise video_upload_caps.VideoStoreUnavailableError("purging", purge_owed=True)

        monkeypatch.setattr(route, "presign_guest_video", purging)
    assert room.presign(PAYLOAD, **over).status_code >= 400
    assert noted(room) == []


def _limited(*_a: Any, **_k: Any) -> None:
    from fastapi import HTTPException

    raise HTTPException(status_code=429, detail="slow down")


def test_complete_notes_nothing(room: VideoRoom) -> None:
    assert room.complete(PAYLOAD).status_code == 409
    assert noted(room) == []


def test_a_note_that_cannot_be_written_leaves_the_answer_alone(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_a: Any, **_k: Any) -> None:
        raise sqlite3.OperationalError(f"disk full {sha(PAYLOAD)}")

    with monkeypatch.context() as down:
        down.setattr(f"{_STORE}.VideoSegmentStore.note_refusal", broken)
        down.setattr(route, "_store_client", lambda: None)
        room.host_leaves()
        _assert_unavailable(room.presign(PAYLOAD))
    monkeypatch.setattr(f"{_STORE}.VideoSegmentStore.clear_refusal", broken)
    assert room.presign(PAYLOAD).json()["mode"] == "direct"
    assert "camera video refusal" in caplog.text
    assert sha(PAYLOAD) not in caplog.text


def _subclasses(cls: type) -> Iterator[type]:
    for child in cls.__subclasses__():
        yield child
        yield from _subclasses(child)


def test_every_upload_error_is_noted_or_listed_as_not_noted() -> None:
    errors = {RecordUploadError, *_subclasses(RecordUploadError)}
    ours = {cls for cls in errors if cls.__module__.startswith("podcast_mcp.")}
    assert ours == set(video_refusals.REFUSAL_OF)
