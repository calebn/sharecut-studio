from __future__ import annotations

import ast
import logging
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.fake_s3_server import put_url
from tests.test_record_landing import _ack_pcm, _cmd, _noise_pcm
from tests.video_guest_fixtures import (
    MIB,
    VideoRoom,
    consent,
    fake_digest,
    padded_mp4,
    pieces,
    presign_body,
    sha,
    video_room,
)

from podcast_mcp.gui.routes import record_video_upload as route
from podcast_mcp.gui.server import create_app
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.media import object_store_cors
from podcast_mcp.services.record import RecordUploadService, VideoLandingWorker
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.video_segment_store import VideoSegmentState
from podcast_mcp.services.remote_mcp.limits import get_host_limiters, reset_host_limiters_for_tests

_S = VideoSegmentState
PAYLOAD = b"v" * 4096


@pytest.fixture
def room(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[VideoRoom]:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, guests=2) as built:
        yield built


class Forbidden:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"bucket call {name}")


def calls(room: VideoRoom, token: str, headers: dict[str, str]) -> dict[str, Any]:
    body = {"take_index": 0, "segment_index": 0, "sha256": sha(PAYLOAD)}
    return {
        "presign": room.http.post(
            room.url("/presign", token), json=presign_body(PAYLOAD), headers=headers
        ),
        "complete": room.http.post(room.url("/complete", token), json=body, headers=headers),
        "status": room.http.get(room.url("", token), headers=headers),
    }


def assert_refused(
    room: VideoRoom,
    responses: dict[str, Any],
    status: int,
    code: str,
    *,
    routes: tuple[str, ...] = ("presign", "complete", "status"),
    no_store: bool = True,
) -> None:
    for name in routes:
        response = responses[name]
        assert response.status_code == status, (name, response.text)
        assert response.headers["x-sharecut-error-code"] == code, name
        if no_store:
            assert response.headers["cache-control"] == "no-store", name
    assert room.store().rows_for_participant(room.sid, room.guests[0].pid) == []


def test_every_route_is_refused_with_the_video_flag_off(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(route, "_store_client", lambda: Forbidden())
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    assert_refused(room, calls(room, room.token, room.guests[0].headers), 403, "video_disabled")


@pytest.mark.parametrize("kind", ["audio_only", "producer"])
def test_a_link_without_join_and_video_is_refused(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch) as built:
        if kind == "audio_only":
            built.room = ShareService(built.ws).create_record_room()
            token = built.room["guest"]["token"]
        else:
            token = built.room["producer"]["token"]
        monkeypatch.setattr(route, "_store_client", lambda: Forbidden())
        assert_refused(
            built,
            calls(built, token, built.guests[0].headers),
            403,
            "record_video_required",
        )


def test_a_recovery_link_is_refused(room: VideoRoom, monkeypatch: pytest.MonkeyPatch) -> None:
    ShareService(room.ws).revoke_room(room.sid)
    link = ShareService(room.ws).create_record_recovery_link(
        session_id=room.sid, participant_id=room.guests[0].pid
    )
    monkeypatch.setattr(route, "_store_client", lambda: Forbidden())
    assert_refused(
        room, calls(room, link["token"], room.guests[0].headers), 403, "record_video_required"
    )


def test_a_review_link_and_a_revoked_link_are_unknown(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    version = ReviewService(ProjectWorkspace.open(room.ws.path)).publish(label="cut")
    review = ShareService(ProjectWorkspace.open(room.ws.path)).create(
        review_version_id=version["id"], capabilities=["play"]
    )
    ShareService(room.ws).revoke(room.token)
    monkeypatch.setattr(route, "_store_client", lambda: Forbidden())
    for token in (review["token"], room.token):
        assert_refused(
            room,
            calls(room, token, room.guests[0].headers),
            404,
            "share_not_found",
            no_store=False,
        )


def test_no_more_of_a_video_can_be_sent_once_the_room_has_ended(room: VideoRoom) -> None:
    assert room.presign(PAYLOAD, parts=True).status_code == 200
    ShareService(room.ws).revoke_room(room.sid)
    assert room.presign(PAYLOAD, parts=True).status_code == 404
    assert room.complete(PAYLOAD).status_code == 404


@pytest.mark.parametrize("lease", ["missing", "bad", "foreign", "removed"])
def test_a_lease_that_is_not_the_guests_is_refused(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch, lease: str
) -> None:
    headers = dict(room.guests[0].headers)
    if lease == "missing":
        del headers["X-Record-Lease"]
    elif lease == "bad":
        headers["X-Record-Lease"] = "nope"
    elif lease == "foreign":
        headers["X-Record-Lease"] = room.guests[1].lease
    else:
        room.service().submit(
            _cmd("RemoveParticipant", payload={"participant_id": room.guests[0].pid}),
            now_wall_ms=30_000,
        )
    monkeypatch.setattr(route, "_store_client", lambda: Forbidden())
    assert_refused(room, calls(room, room.token, headers), 403, "invalid_lease")


@pytest.mark.parametrize("why", ["no_consent", "declined"])
def test_a_post_without_consent_for_the_take_is_refused(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    why: str,
) -> None:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        svc = built.service()
        if why == "declined":
            consent(svc, built.guests[0], False, at_ms=1_000)
        monkeypatch.setattr(route, "_store_client", lambda: Forbidden())
        headers = built.guests[0].headers
        take = 0 if why == "declined" else 7
        responses = {
            "presign": built.http.post(
                built.url("/presign"),
                json=presign_body(PAYLOAD, take_index=take),
                headers=headers,
            ),
            "complete": built.http.post(
                built.url("/complete"),
                json={"take_index": take, "segment_index": 0, "sha256": sha(PAYLOAD)},
                headers=headers,
            ),
        }
        # With nothing reserved, a guest who had agreed for a while has no upload to complete.
        routes = ("presign", "complete") if why == "no_consent" else ("presign",)
        assert_refused(built, responses, 403, "record_consent_required", routes=routes)
        assert built.http.get(built.url(), headers=headers).status_code == 200


def test_a_guest_who_declined_mid_take_can_still_send_what_came_before(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        guest = built.guests[0]

        def answers(start: float, segment: int) -> int:
            response = built.presign(
                PAYLOAD, segment_index=segment, start_session_sec=start, duration_sec=2.0
            )
            if response.status_code != 200:
                assert response.headers["x-sharecut-error-code"] == "record_consent_required"
            return int(response.status_code)

        built.upload(PAYLOAD, segment_index=0, start_session_sec=0.0, duration_sec=2.0)
        consent(built.service(), guest, False, at_ms=5_000)
        assert built.complete(PAYLOAD, segment_index=0).status_code == 202
        assert answers(3.0, 1) == 200
        assert answers(4.0, 2) == 403
        assert answers(9.0, 3) == 403
        consent(built.service(), guest, True, at_ms=10_000)
        assert answers(9.0, 4) == 403
        assert answers(10.0, 5) == 200
        built.service().submit(_cmd("Stop"), now_wall_ms=20_000)
        assert [answers(3.0, 1), answers(6.0, 6), answers(12.0, 7)] == [200, 403, 200]


def test_a_guest_who_declined_through_stop_cannot_send_video_dated_after_the_take(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        consent(built.service(), built.guests[0], False, at_ms=5_000)
        built.service().submit(_cmd("Stop"), now_wall_ms=20_000)
        for segment, start in enumerate((18.0, 19.9995, 20.0, 25.0)):
            refused = built.presign(PAYLOAD, segment_index=segment, start_session_sec=start)
            assert refused.status_code == 403, start


def test_a_reserved_segment_declined_before_complete_is_refused_by_its_own_span(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        built.upload(PAYLOAD, segment_index=0, start_session_sec=4.0, duration_sec=2.0)
        consent(built.service(), built.guests[0], False, at_ms=5_000)
        refused = built.complete(PAYLOAD, segment_index=0)
        assert refused.status_code == 403
        assert refused.headers["x-sharecut-error-code"] == "record_consent_required"
        unknown = built.complete(PAYLOAD, segment_index=9)
        assert unknown.headers["x-sharecut-error-code"] == "video_upload_gone"


def test_a_discarded_take_is_refused_on_both_posts(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = ProjectWorkspace.open(room.ws.path).project
    RecordUploadService(project).tombstone_take(room.sid, 0)
    monkeypatch.setattr(route, "_store_client", lambda: Forbidden())
    responses = calls(room, room.token, room.guests[0].headers)
    assert_refused(room, responses, 409, "take_discarded", routes=("presign", "complete"))
    assert responses["status"].status_code == 200


def test_one_guest_neither_sees_nor_changes_anothers_row(room: VideoRoom) -> None:
    assert room.presign(PAYLOAD).status_code == 200
    before = room.row()
    assert room.status(guest=1).json() == {"segments": []}
    assert room.complete(PAYLOAD, guest=1).headers["x-sharecut-error-code"] == "video_upload_gone"
    other = room.presign(b"w" * 4096, guest=1)
    assert other.status_code == 200
    assert room.row() == before
    assert room.row(guest=1).sha256 != before.sha256


@pytest.mark.parametrize(
    "change",
    [
        {"object_key": "x"},
        {"upload_id": "x"},
        {"camera_id": "x"},
        {"participant_id": "x"},
        {"session_id": "x"},
        {"width": 1},
        {"height": 1},
        {"fps": 1},
        {"codec": "x"},
        {"projected_bytes": 1},
        {"expected_segment_count": 1},
        {"final": True},
        {"rung_id": "720p"},
        {"take_index": True},
        {"segment_index": "1"},
        {"take_index": 4096},
        {"declared_bytes": 0},
        {"duration_sec": 0},
        {"duration_sec": 901},
        {"start_session_sec": -1},
        {"start_session_sec": 86_401},
        {"sha256": "A" * 64},
        {"parts": [{"n": n, "digest_b64": fake_digest()} for n in range(1, 18)]},
        {"parts": [{"n": 1, "digest_b64": "A" * 42 + "\r\n" + "="}]},
        {"parts": [{"n": 257, "digest_b64": fake_digest()}]},
    ],
    ids=lambda change: next(iter(change)),
)
def test_a_body_outside_the_schema_is_422(room: VideoRoom, change: dict[str, Any]) -> None:
    response = room.http.post(
        room.url("/presign"),
        json={**presign_body(PAYLOAD), **change},
        headers=room.guests[0].headers,
    )
    assert response.status_code == 422, response.text
    assert room.row() is None


@pytest.mark.parametrize("value", ["NaN", "Infinity"])
def test_a_number_that_is_not_finite_is_422(room: VideoRoom, value: str) -> None:
    import json

    body = presign_body(PAYLOAD, start_session_sec=1234.5)
    raw = json.dumps(body).replace("1234.5", value)
    response = room.http.post(
        room.url("/presign"),
        content=raw,
        headers={**room.guests[0].headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 422, response.text
    assert room.row() is None


@pytest.mark.parametrize(
    "parts",
    [
        [{"n": 1, "digest_b64": fake_digest()}] * 2,
        [{"n": 2, "digest_b64": fake_digest()}],
    ],
    ids=["duplicate", "out_of_range"],
)
def test_parts_that_do_not_fit_the_segment_are_400(
    room: VideoRoom, parts: list[dict[str, Any]]
) -> None:
    response = room.presign(PAYLOAD, parts=False)
    assert response.status_code == 200
    body = presign_body(PAYLOAD, parts=False)
    body.update(segment_index=1, parts=parts)
    refused = room.http.post(room.url("/presign"), json=body, headers=room.guests[0].headers)
    assert refused.status_code == 400, refused.text
    assert refused.headers["x-sharecut-error-code"] == "record_upload_refused"
    assert refused.headers["cache-control"] == "no-store"
    assert room.row(segment=1) is None


def test_a_segment_over_four_gib_is_413(room: VideoRoom) -> None:
    response = room.presign(PAYLOAD, declared_bytes=4 * 1024**3 + 1)
    assert response.status_code == 413
    assert response.headers["x-sharecut-error-code"] == "video_segment_too_large"
    assert room.row() is None


@pytest.mark.parametrize("why", ["loopback", "no_bucket", "signing", "cors_blocked"])
def test_direct_upload_that_cannot_work_is_unavailable_while_the_hosts_page_is_away(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    room.host_leaves()
    headers = dict(room.guests[0].headers)
    http = room.http
    if why == "loopback":
        del headers["X-ShareCut-Relayed"]
        http = TestClient(create_app(), base_url="http://127.0.0.1")
        monkeypatch.setattr(route, "_store_client", lambda: Forbidden())
    elif why == "no_bucket":
        monkeypatch.setattr(route, "_store_client", lambda: None)
    elif why == "signing":

        def fail(*_a: Any, **_k: Any) -> str:
            raise RuntimeError("no signer")

        monkeypatch.setattr(room.client, "presign_upload_part", fail)
    else:
        monkeypatch.setattr(route, "cached_guest_put_cors", lambda *_a, **_k: "blocked")
    response = http.post(room.url("/presign"), json=presign_body(PAYLOAD), headers=headers)
    assert response.status_code == 200, response.text
    assert response.json() == {"mode": "unavailable"}
    assert response.headers["cache-control"] == "no-store"
    assert room.row() is None


@pytest.mark.parametrize("why", ["probe", "cors_unknown"])
def test_a_store_that_cannot_be_reached_is_503(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    if why == "probe":

        def down() -> str:
            raise OSError("down")

        monkeypatch.setattr(room.client, "probe_part_checksum_mode", down)
    else:
        monkeypatch.setattr(route, "cached_guest_put_cors", lambda *_a, **_k: "unknown")
    response = room.presign(PAYLOAD)
    assert response.status_code == 503, response.text
    assert response.headers["x-sharecut-error-code"] == "video_store_error"
    assert response.headers["retry-after"] == "15"
    assert response.headers["cache-control"] == "no-store"
    assert room.row() is None
    assert room.wakes.count == 0


@pytest.mark.parametrize("profile", ["s3", "r2", "minio"])
def test_the_returned_parts_accept_real_puts(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
) -> None:
    reset_host_limiters_for_tests()
    seen: list[tuple[str, str]] = []
    with video_room(minimal_project, sample_wav, monkeypatch, profile=profile) as built:
        monkeypatch.setattr(
            route,
            "cached_guest_put_cors",
            lambda url, origin, *, request_header: seen.append((url, request_header)) or "ok",
        )
        payload = b"q" * (17 * MIB)
        first = built.presign(payload, parts=True)
        assert first.status_code == 200, first.text
        body = first.json()
        header = "content-md5" if profile == "minio" else "x-amz-checksum-sha256"
        assert [name for _url, name in seen] == [header]
        assert body["checksum"] == built.mode()
        assert body["part_count"] == 2
        assert [part["content_length"] for part in body["parts"]] == [16 * MIB, MIB]
        assert [name.lower() for name in body["parts"][0]["headers"]] == [header]
        assert built.put(first, payload, only={1}) == [1]
        again = built.presign(payload, parts=True).json()
        assert again["uploaded"] == [1]
        assert [part["n"] for part in again["parts"]] == [2]
        second = built.presign(payload, parts=True)
        assert [part["n"] for part in second.json()["parts"]] == [2]
        built.put(second, payload)
        assert built.complete(payload).status_code == 202


def test_a_dead_upload_id_is_replaced(room: VideoRoom) -> None:
    assert room.presign(PAYLOAD).status_code == 200
    row = room.row()
    room.client.abort(row.object_key, row.upload_id)
    response = room.presign(PAYLOAD, parts=True)
    assert response.status_code == 200, response.text
    assert room.row().upload_id != row.upload_id
    room.put(response, PAYLOAD)
    assert room.complete(PAYLOAD).status_code == 202


def test_complete_and_status_report_the_row(room: VideoRoom) -> None:
    room.upload(PAYLOAD)
    done = room.complete(PAYLOAD)
    assert (done.status_code, done.json()) == (202, {"state": "uploaded"})
    assert done.headers["cache-control"] == "no-store"
    assert room.wakes.count == 1
    again = room.complete(PAYLOAD)
    assert (again.status_code, again.json()) == (202, {"state": "uploaded"})
    assert room.wakes.count == 1
    status = room.status()
    assert status.headers["cache-control"] == "no-store"
    assert status.json() == {
        "segments": [
            {
                "take_index": 0,
                "segment_index": 0,
                "state": "uploaded",
                "file_ack": False,
                "landed": False,
                "land_failed": False,
                "reason": None,
                "file_sha256": sha(PAYLOAD),
                "byte_length": len(PAYLOAD),
                "kept": False,
                "on_host": False,
            }
        ]
    }
    assert room.wakes.count == 1
    after = room.presign(PAYLOAD, parts=True).json()
    assert (after["state"], after["parts"], after["uploaded"]) == ("uploaded", [], [])


def test_a_presign_waiting_on_a_purge_wakes_the_worker(room: VideoRoom) -> None:
    assert room.presign(PAYLOAD).status_code == 200
    room.store().expire_open(now_ns=9 * 10**18, key=room.key())
    response = room.presign(PAYLOAD)
    assert response.status_code == 503
    assert response.headers["x-sharecut-error-code"] == "video_store_error"
    assert room.wakes.count == 1


def test_presign_works_with_every_guest_disconnected(room: VideoRoom) -> None:
    for index, guest in enumerate(room.guests):
        room.service().disconnect(guest.pid, connection_id=f"conn-g{index}")
    assert room.presign(PAYLOAD).json()["mode"] == "direct"


def test_a_video_burst_is_limited_in_its_own_bucket(room: VideoRoom) -> None:
    reset_host_limiters_for_tests(clock=lambda: 0.0)
    codes = [
        room.http.post(
            room.url("/complete"),
            json={"take_index": 0, "segment_index": 0, "sha256": sha(PAYLOAD)},
            headers=room.guests[0].headers,
        ).status_code
        for _ in range(41)
    ]
    assert codes[:40] == [409] * 40
    assert codes[40] == 429
    assert get_host_limiters().mutate.allow(room.token).allowed
    for _ in range(19):
        assert get_host_limiters().mutate.allow(room.token).allowed


def test_hung_bucket_calls_leave_audio_upload_working(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered = threading.Semaphore(0)
    release = threading.Event()

    def hang(*_a: Any, **_k: Any) -> list[Any]:
        entered.release()
        release.wait(60)
        return []

    assert room.presign(PAYLOAD).status_code == 200
    monkeypatch.setattr(room.client, "list_parts", hang)
    with room.http, ThreadPoolExecutor(5) as pool:
        video = [pool.submit(room.presign, PAYLOAD) for _ in range(4)]
        try:
            for _ in range(4):
                assert entered.acquire(timeout=30)
            assert route._LIMITER.total_tokens == 4
            assert route._LIMITER.borrowed_tokens == 4
            data = b"keeper-pcm" * 10
            audio = pool.submit(
                room.http.post,
                f"/api/rec/{room.token}/upload",
                params={
                    "take_index": 0,
                    "segment_index": 0,
                    "part_seq": 0,
                    "sha256": sha(data),
                },
                content=data,
                headers=room.guests[0].headers,
            )
            response = audio.result(timeout=30)
            assert response.status_code == 200, response.text
        finally:
            release.set()
        assert [future.result(timeout=30).status_code for future in video] == [200] * 4


def test_no_url_key_or_upload_id_reaches_a_log_or_an_error(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="podcast_mcp")
    first = room.presign(PAYLOAD, parts=True)
    row = room.row()
    secrets = [row.object_key, row.upload_id, first.json()["parts"][0]["url"]]

    def boom(*_a: Any, **_k: Any) -> Any:
        raise OSError(f"failed for {secrets}")

    monkeypatch.setattr(room.client, "list_parts", boom)
    for response in (room.presign(PAYLOAD), room.complete(PAYLOAD)):
        assert response.status_code == 503
        assert not any(secret in response.text for secret in secrets)
    assert "OSError" in caplog.text
    assert not any(secret in caplog.text for secret in secrets)


def test_the_cors_cache_is_keyed_by_the_put_header() -> None:
    asked: list[str] = []

    def fetch(_url: str, origin: str) -> dict[str, str]:
        asked.append(origin)
        return {
            "access-control-allow-origin": origin,
            "access-control-allow-methods": "PUT",
            "access-control-allow-headers": "content-type",
        }

    object_store_cors._cache.clear()
    url = "https://bucket.example/key"
    origin = "https://guest.example"
    assert object_store_cors.cached_guest_put_cors(url, origin, fetch=fetch) == "ok"
    assert (
        object_store_cors.cached_guest_put_cors(
            url, origin, request_header="content-md5", fetch=fetch
        )
        == "blocked"
    )
    assert object_store_cors.cached_guest_put_cors(url, origin, fetch=fetch) == "ok"
    assert len(asked) == 2


def _store_import_offenders(root: Path, sources: dict[Path, str]) -> list[str]:
    from podcast_mcp.services.record import video_segment_store

    names = set(video_segment_store.__all__)
    offenders = []
    for path, text in sources.items():
        if root / "services" / "record" in path.parents:
            continue
        for node in ast.walk(ast.parse(text)):
            module = ""
            imported: set[str] = set()
            if isinstance(node, ast.ImportFrom):
                module = node.module or ""
                imported = {alias.name for alias in node.names}
            elif isinstance(node, ast.Import):
                module = " ".join(alias.name for alias in node.names)
            facade = module.endswith("services.record") or module in {"record", ".record"}
            if (
                "video_segment_store" in module
                or "video_segment_store" in imported
                or (facade and imported & names)
            ):
                offenders.append(path.relative_to(root).as_posix())
    return offenders


def test_only_the_record_service_package_imports_the_store() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "podcast_mcp"
    sources = {path: path.read_text(encoding="utf-8") for path in root.rglob("*.py")}
    assert _store_import_offenders(root, sources) == []
    planted = {
        root / "gui" / "planted.py": (
            "from podcast_mcp.services.record import cached_video_segment_store\n"
        )
    }
    assert _store_import_offenders(root, planted) == ["gui/planted.py"]


def test_a_guest_video_uploads_resumes_and_lands(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        guest = built.guests[0]
        payload = padded_mp4(tmp_workspace, 36 * MIB)
        first = built.presign(payload, parts=True)
        assert first.status_code == 200, first.text
        assert built.put(first, payload, only={1}) == [1]
        dropped = first.json()["parts"][1]
        assert put_url(dropped["url"], pieces(payload)[1][:MIB], dropped["headers"]) != 200
        resumed = built.presign(payload, parts=True)
        assert resumed.json()["uploaded"] == [1]
        assert built.put(resumed, payload) == [2, 3]
        assert built.complete(payload).status_code == 202
        built.service().submit(_cmd("Stop"), now_wall_ms=20_000)
        worker = VideoLandingWorker(lambda: built.ws.path, client_factory=lambda: built.client)
        while worker.process_once():
            pass
        [item] = built.status().json()["segments"]
        assert (item["file_ack"], item["landed"], item["reason"]) == (True, False, "waiting_audio")
        _ack_pcm(
            RecordUploadService(ProjectWorkspace.open(built.ws.path).project),
            session_id=built.sid,
            take=0,
            pid=guest.pid,
            segment=0,
            join_offset_ms=0,
            pcm=_noise_pcm(duration_s=4.0),
        )
        RecordLandingService(ProjectWorkspace.open(built.ws.path)).land(align=lambda _p: None)
        later = VideoLandingWorker(lambda: built.ws.path, client_factory=lambda: built.client)
        while later.process_once():
            pass
        [item] = built.status().json()["segments"]
        assert (item["state"], item["landed"], item["kept"], item["on_host"]) == (
            "landed",
            True,
            True,
            True,
        )
        assert built.client.head_object(built.row().object_key) is None


def test_open_presign_route_validation_refusal_and_seal_to_land(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        guest = built.guests[0]
        payload = padded_mp4(tmp_workspace, 20 * MIB)
        part1, _part2 = pieces(payload)

        # Partial part (< 16 MiB) while open is rejected with 400 and noted as refusal cleanly.
        bad_open = presign_body(payload, parts=True)
        del bad_open["sha256"]
        refused = built.http.post(built.url("/presign"), json=bad_open, headers=guest.headers)
        assert refused.status_code == 400, refused.text
        assert refused.headers["x-sharecut-error-code"] == "record_upload_refused"

        # Open presign with null sha256 and full 16 MiB part 1 succeeds.
        open_body = presign_body(payload, parts=False)
        open_body["sha256"] = None
        open_body["parts"] = [
            {"n": 1, "digest_b64": presign_body(part1, parts=True)["parts"][0]["digest_b64"]}
        ]
        opened = built.http.post(built.url("/presign"), json=open_body, headers=guest.headers)
        assert opened.status_code == 200, opened.text
        assert built.put(opened, payload) == [1]
        open_upload_id = built.row().upload_id
        assert open_upload_id is not None and built.row().sha256 == ""

        # Completing before sealing is rejected with 409 video_segment_conflict.
        too_early = built.complete(payload)
        assert too_early.status_code == 409
        assert too_early.headers["x-sharecut-error-code"] == "video_segment_conflict"

        # Sealing presign reuses the same upload_id and skips already-uploaded part 1.
        sealed = built.presign(payload, parts=True)
        assert sealed.status_code == 200, sealed.text
        assert sealed.json()["uploaded"] == [1]
        assert [part["n"] for part in sealed.json()["parts"]] == [2]
        assert built.row().upload_id == open_upload_id
        assert built.put(sealed, payload) == [2]

        # Complete and land end-to-end.
        assert built.complete(payload).status_code == 202
        built.service().submit(_cmd("Stop"), now_wall_ms=20_000)
        _ack_pcm(
            RecordUploadService(ProjectWorkspace.open(built.ws.path).project),
            session_id=built.sid,
            take=0,
            pid=guest.pid,
            segment=0,
            join_offset_ms=0,
            pcm=_noise_pcm(duration_s=4.0),
        )
        RecordLandingService(ProjectWorkspace.open(built.ws.path)).land(align=lambda _p: None)
        worker = VideoLandingWorker(lambda: built.ws.path, client_factory=lambda: built.client)
        while worker.process_once():
            pass
        [item] = built.status().json()["segments"]
        assert (item["state"], item["landed"], item["kept"], item["on_host"]) == (
            "landed",
            True,
            True,
            True,
        )
        assert built.client.head_object(built.row().object_key) is None
