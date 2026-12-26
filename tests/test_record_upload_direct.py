"""Unit and integration tests for direct-to-object-storage record uploads (#3710)."""

from __future__ import annotations

import logging
import sys
import types
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import podcast_mcp.gui.routes.record_upload_direct as upload_direct_route
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import ShareService
from podcast_mcp.services.record import (
    DIRECT_UPLOAD_PRESIGN_TTL_S,
    RECORD_UPLOAD_MAX_PARTS,
    RecordCommand,
    RecordSessionService,
    RecordUploadError,
    RecordUploadService,
    direct_upload_object_key,
    sha256_hex,
    verify_direct_upload_key,
)
from podcast_mcp.services.record.service import (
    next_record_client_seq,
    reset_record_runtime_for_tests,
)
from podcast_mcp.util.body_limits import record_upload_max_part_bytes
from podcast_mcp.util.object_store import (
    ObjectChangedError,
    ObjectHead,
    ObjectRange,
    ObjectStoreClient,
    ObjectStoreConfig,
    ObjectTooLargeError,
)
from podcast_mcp.util.wav import pcm_wav_header


def _seed_premix(minimal_project: Path, sample_wav: Path) -> ProjectWorkspace:
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _pcm_part(n: int = 200, *, offset: int = 0) -> tuple[bytes, str]:
    pcm = bytes([(i + offset) % 256 for i in range(n)])
    return pcm, sha256_hex(pcm)


def _consented_take(ws: ProjectWorkspace, room: Mapping[str, Any]) -> tuple[str, str]:
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    svc.join(role="host", display_name="Host", client_id="host", connection_id="h1")
    echo, _snap = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="Ava",
        connection_id="a1",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    pid = str(echo["participant_id"])
    svc.submit(
        RecordCommand.parse(
            command_type="Consent",
            payload={"accepted": True, "display_name": "Ava"},
            client_id="Ava",
            role="guest",
            participant_id=pid,
            client_seq=2,
        ),
        capabilities=["join", "monitor"],
    )
    svc.submit(
        RecordCommand.parse(
            command_type="Start",
            payload={},
            client_id="host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=1000,
    )
    svc.submit(
        RecordCommand.parse(
            command_type="Stop",
            payload={},
            client_id="host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=2000,
    )
    return pid, str(echo["lease"])


class _ClientError(Exception):
    def __init__(self, code: str, status: int = 404) -> None:
        super().__init__(code)
        self.response = {
            "Error": {"Code": code},
            "ResponseMetadata": {"HTTPStatusCode": status},
        }


class _FakeBody:
    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = chunks
        self.closed = False

    def iter_chunks(self, chunk_size: int = 65536) -> Iterator[bytes]:
        yield from self._chunks

    def close(self) -> None:
        self.closed = True


class _FakeMemoryStore:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.etags: dict[str, str] = {}
        self.deleted: list[str] = []
        self.head_calls: list[str] = []
        self.range_calls: list[tuple[str, int, int]] = []
        self.download_calls: list[str] = []
        self.presign_calls: list[dict[str, Any]] = []
        self.fail_presign = False
        self.fail_delete = False
        self.lie_head_size: int | None = None

    def presigned_put_url(
        self,
        object_key: str,
        *,
        expires_in: int,
        content_type: str = "application/octet-stream",
        content_length: int | None = None,
    ) -> str:
        if self.fail_presign:
            raise RuntimeError("presign boom")
        self.presign_calls.append(
            {
                "object_key": object_key,
                "expires_in": expires_in,
                "content_type": content_type,
                "content_length": content_length,
            }
        )
        return (
            f"https://s3.example.test/bucket/{object_key}"
            "?X-Amz-Algorithm=AWS4-HMAC-SHA256"
            "&X-Amz-Credential=AKIASECRET%2F20261206%2Fus-east-1%2Fs3%2Faws4_request"
            "&X-Amz-Signature=deadbeef01234567"
        )

    def head_object_size(self, object_key: str) -> int | None:
        self.head_calls.append(object_key)
        if object_key not in self.objects:
            return None
        if self.lie_head_size is not None:
            return self.lie_head_size
        return len(self.objects[object_key])

    def head_object(self, object_key: str) -> ObjectHead | None:
        size = self.head_object_size(object_key)
        if size is None:
            return None
        return ObjectHead(
            size=size,
            etag=self.etags.get(object_key, '"etag-1"'),
            metadata={},
        )

    def get_range(
        self, object_key: str, start: int, end: int, *, if_match: str, into: memoryview
    ) -> ObjectRange:
        self.range_calls.append((object_key, start, end))
        if object_key not in self.objects:
            raise FileNotFoundError(object_key)
        current_etag = self.etags.get(object_key, '"etag-1"')
        if if_match and if_match.strip('"') != current_etag.strip('"'):
            raise ObjectChangedError(object_key)
        data = self.objects[object_key]
        chunk = data[start : end + 1]
        if len(chunk) > len(into):
            raise ObjectTooLargeError(f"range exceeds {len(into)} bytes")
        into[: len(chunk)] = chunk
        return ObjectRange(length=len(chunk), etag=current_etag, total=len(data))

    def download_bytes(self, object_key: str, *, max_bytes: int) -> bytes:
        self.download_calls.append(object_key)
        if object_key not in self.objects:
            raise FileNotFoundError(object_key)
        data = self.objects[object_key]
        if len(data) > max_bytes:
            raise ObjectTooLargeError(f"object exceeds {max_bytes} bytes")
        return data

    def delete_object(self, object_key: str) -> None:
        if self.fail_delete:
            raise RuntimeError(
                "https://s3.example.test/k?X-Amz-Signature=secret-sig-value delete failed"
            )
        self.deleted.append(object_key)
        self.objects.pop(object_key, None)


# --- ObjectStoreClient unit tests -------------------------------------------------------------


def _install_fake_boto(monkeypatch: pytest.MonkeyPatch, fake_s3: Any) -> dict[str, Any]:
    calls: dict[str, Any] = {}
    fake_boto3: Any = types.ModuleType("boto3")
    fake_boto3.client = lambda *a, **kw: fake_s3
    fake_botocore = types.ModuleType("botocore")
    fake_botocore_client: Any = types.ModuleType("botocore.client")

    class _FakeConfig:
        def __init__(self, **kwargs: Any) -> None:
            calls["config"] = kwargs

    fake_botocore_client.Config = _FakeConfig
    monkeypatch.setitem(sys.modules, "boto3", fake_boto3)
    monkeypatch.setitem(sys.modules, "botocore", fake_botocore)
    monkeypatch.setitem(sys.modules, "botocore.client", fake_botocore_client)
    return calls


def test_object_store_presigned_put_never_rewrites_cdn_and_pins_length(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: dict[str, Any] = {}

    class _FakeBoto:
        def generate_presigned_url(
            self, op: str, Params: dict[str, Any] | None = None, ExpiresIn: int | None = None
        ) -> str:
            calls["presign"] = (op, Params, ExpiresIn)
            return "https://s3.example.test/b/k?X-Amz-Signature=sig"

    _install_fake_boto(monkeypatch, _FakeBoto())
    cfg = ObjectStoreConfig(
        endpoint_url="https://s3.example.test",
        region="us-test-1",
        bucket="b",
        access_key_id="k",
        secret_access_key="s",
        cdn_endpoint="https://cdn.example.test",
    )
    client = ObjectStoreClient(cfg)
    url = client.presigned_put_url("rec-uploads/a.part", expires_in=600, content_length=1234)
    assert url.startswith("https://s3.example.test/")
    assert "cdn.example.test" not in url
    op, params, expires = calls["presign"]
    assert op == "put_object"
    assert params == {
        "Bucket": "b",
        "Key": "rec-uploads/a.part",
        "ContentType": "application/octet-stream",
        "ContentLength": 1234,
    }
    assert expires == 600

    client.presigned_put_url("rec-uploads/b.part", expires_in=0)
    _, params_no_len, expires_clamped = calls["presign"]
    assert "ContentLength" not in params_no_len
    assert expires_clamped == 1


def test_object_store_head_size_and_download_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    bodies: list[_FakeBody] = []
    mode: dict[str, Any] = {"head": {"ContentLength": 10}, "get": None}

    class _FakeBoto:
        def head_object(self, **kwargs: Any) -> dict[str, Any]:
            if isinstance(mode["head"], Exception):
                raise mode["head"]
            return mode["head"]

        def get_object(self, **kwargs: Any) -> dict[str, Any]:
            if isinstance(mode["get"], Exception):
                raise mode["get"]
            return mode["get"]

    _install_fake_boto(monkeypatch, _FakeBoto())
    cfg = ObjectStoreConfig("https://s3.example.test", "us-test-1", "b", "k", "s")
    client = ObjectStoreClient(cfg)

    assert client.head_object_size("k") == 10
    mode["head"] = _ClientError("NoSuchKey", 404)
    assert client.head_object_size("k") is None
    mode["head"] = RuntimeError("network")
    with pytest.raises(RuntimeError, match="network"):
        client.head_object_size("k")

    # Happy path
    b_ok = _FakeBody([b"abc", b"", b"defg"])
    bodies.append(b_ok)
    mode["get"] = {"ContentLength": 7, "Body": b_ok}
    assert client.download_bytes("k", max_bytes=10) == b"abcdefg"
    assert b_ok.closed is True

    # ContentLength > max_bytes rejects before reading chunks and still closes body
    b_big_header = _FakeBody([b"should-not-read"])
    mode["get"] = {"ContentLength": 11, "Body": b_big_header}
    with pytest.raises(ObjectTooLargeError):
        client.download_bytes("k", max_bytes=10)
    assert b_big_header.closed is True

    # Lying ContentLength (says 5, streams 12) aborts immediately and closes body
    b_lying = _FakeBody([b"123456", b"789012", b"unreachable"])
    mode["get"] = {"ContentLength": 5, "Body": b_lying}
    with pytest.raises(ObjectTooLargeError):
        client.download_bytes("k", max_bytes=10)
    assert b_lying.closed is True

    # Missing key -> FileNotFoundError
    mode["get"] = _ClientError("NoSuchKey", 404)
    with pytest.raises(FileNotFoundError):
        client.download_bytes("k", max_bytes=10)


# --- Direct upload key helpers ----------------------------------------------------------------


def test_direct_upload_key_build_and_verify() -> None:
    digest = "a" * 64
    key = direct_upload_object_key("sess_1", "keeper", "p_abc", 1, 2, 3, digest)
    assert key == f"rec-uploads/sess_1/keeper/p_abc/1/2/3-{'a' * 16}.part"
    assert verify_direct_upload_key(
        key,
        session_id="sess_1",
        kind="keeper",
        participant_id="p_abc",
        take_index=1,
        segment_index=2,
        part_seq=3,
        sha256=digest,
    )
    assert not verify_direct_upload_key(
        key.replace("p_abc", "p_other"),
        session_id="sess_1",
        kind="keeper",
        participant_id="p_abc",
        take_index=1,
        segment_index=2,
        part_seq=3,
        sha256=digest,
    )
    assert not verify_direct_upload_key(
        key,
        session_id="sess_1",
        kind="room_tone",
        participant_id="p_abc",
        take_index=1,
        segment_index=2,
        part_seq=3,
        sha256=digest,
    )
    for bad_args in (
        ("../evil", "keeper", "p_abc", 0, 0, 0, digest),
        ("sess", "other", "p_abc", 0, 0, 0, digest),
        ("sess", "keeper", "../p_abc", 0, 0, 0, digest),
        ("sess", "keeper", "p_abc", -1, 0, 0, digest),
        ("sess", "keeper", "p_abc", 0, 0, RECORD_UPLOAD_MAX_PARTS, digest),
        ("sess", "keeper", "p_abc", 0, 0, 0, "A" * 64),
        ("sess", "keeper", "p_abc", 0, 0, 0, "short"),
    ):
        with pytest.raises(RecordUploadError):
            direct_upload_object_key(*bad_args)


# --- Presign & Commit HTTP integration tests --------------------------------------------------


def test_presign_falls_back_to_relay_when_unconfigured_or_cors_blocked(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_record_runtime_for_tests()
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    pid, lease = _consented_take(ws, room)
    token = room["guest"]["token"]
    client = TestClient(create_app())

    _pcm, digest = _pcm_part(128)
    payload = {
        "take_index": 0,
        "segment_index": 0,
        "part_seq": 0,
        "byte_length": 128,
        "sha256": digest,
    }
    headers = {"X-Record-Participant": pid, "X-Record-Lease": lease}

    with monkeypatch.context() as half_set_up:
        half_set_up.setenv("PODCAST_OBJECT_STORE_BUCKET", "takes")
        half = client.post(f"/api/rec/{token}/upload/presign", json=payload, headers=headers)
    assert (half.status_code, half.json()) == (200, {"mode": "relay"})

    monkeypatch.setattr(upload_direct_route, "_resolve_store_client", lambda: None)
    res_unconf = client.post(f"/api/rec/{token}/upload/presign", json=payload, headers=headers)
    assert res_unconf.status_code == 200
    assert res_unconf.headers.get("cache-control") == "no-store"
    assert res_unconf.json() == {"mode": "relay"}

    store = _FakeMemoryStore()
    monkeypatch.setattr(upload_direct_route, "_resolve_store_client", lambda: store)
    monkeypatch.setattr(upload_direct_route, "cached_guest_put_cors", lambda _u, _o: "blocked")
    res_cors = client.post(f"/api/rec/{token}/upload/presign", json=payload, headers=headers)
    assert res_cors.status_code == 200
    assert res_cors.headers.get("cache-control") == "no-store"
    assert res_cors.json() == {"mode": "relay"}

    monkeypatch.setattr(upload_direct_route, "cached_guest_put_cors", lambda _u, _o: "unknown")
    res_unknown = client.post(f"/api/rec/{token}/upload/presign", json=payload, headers=headers)
    assert res_unknown.status_code == 200
    assert res_unknown.headers.get("cache-control") == "no-store"
    assert res_unknown.json() == {"mode": "relay"}

    store.fail_presign = True
    monkeypatch.setattr(upload_direct_route, "cached_guest_put_cors", lambda _u, _o: "ok")
    res_err = client.post(f"/api/rec/{token}/upload/presign", json=payload, headers=headers)
    assert res_err.status_code == 200
    assert res_err.json() == {"mode": "relay"}

    store.fail_presign = False
    res_ok = client.post(f"/api/rec/{token}/upload/presign", json=payload, headers=headers)
    assert res_ok.status_code == 200
    assert res_ok.headers.get("cache-control") == "no-store"
    body = res_ok.json()
    assert body["mode"] == "direct"
    assert body["headers"] == {"Content-Type": "application/octet-stream"}
    expected_key = direct_upload_object_key(room["session_id"], "keeper", pid, 0, 0, 0, digest)
    assert body["object_key"] == expected_key
    assert body["url"].startswith(f"https://s3.example.test/bucket/{expected_key}")
    assert isinstance(body["expires_at_ms"], int)
    assert store.presign_calls[-1]["expires_in"] == DIRECT_UPLOAD_PRESIGN_TTL_S
    assert store.presign_calls[-1]["content_length"] == 128


def test_presign_direct_loopback_falls_back_to_relay_while_relayed_returns_direct(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_record_runtime_for_tests()
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    pid, lease = _consented_take(ws, room)
    token = room["guest"]["token"]

    store = _FakeMemoryStore()
    cors_calls: list[tuple[str, str]] = []

    def fake_cors(url: str, origin: str) -> str:
        cors_calls.append((url, origin))
        return "ok"

    monkeypatch.setattr(upload_direct_route, "_resolve_store_client", lambda: store)
    monkeypatch.setattr(upload_direct_route, "cached_guest_put_cors", fake_cors)

    _pcm, digest = _pcm_part(128)
    payload = {
        "take_index": 0,
        "segment_index": 0,
        "part_seq": 0,
        "byte_length": 128,
        "sha256": digest,
    }
    headers = {"X-Record-Participant": pid, "X-Record-Lease": lease}

    with TestClient(create_app(), base_url="http://127.0.0.1:8765") as client:
        direct_loopback = client.post(
            f"/api/rec/{token}/upload/presign", json=payload, headers=headers
        )
        assert direct_loopback.status_code == 200
        assert direct_loopback.headers.get("cache-control") == "no-store"
        assert direct_loopback.json() == {"mode": "relay"}
        assert store.presign_calls == []
        assert cors_calls == []

        relayed = client.post(
            f"/api/rec/{token}/upload/presign",
            json=payload,
            headers={**headers, "X-ShareCut-Relayed": "1"},
        )
        assert relayed.status_code == 200
        assert relayed.headers.get("cache-control") == "no-store"
        assert relayed.json()["mode"] == "direct"
        assert len(store.presign_calls) == 1
        assert len(cors_calls) == 1


def test_presign_validation_and_auth_refusals(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_record_runtime_for_tests()
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    pid, lease = _consented_take(ws, room)
    token = room["guest"]["token"]
    client = TestClient(create_app())
    headers = {"X-Record-Participant": pid, "X-Record-Lease": lease}
    digest = "b" * 64

    limit = record_upload_max_part_bytes()
    too_big = client.post(
        f"/api/rec/{token}/upload/presign",
        json={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "byte_length": limit + 1,
            "sha256": digest,
        },
        headers=headers,
    )
    assert too_big.status_code == 413

    zero = client.post(
        f"/api/rec/{token}/upload/presign",
        json={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "byte_length": 0,
            "sha256": digest,
        },
        headers=headers,
    )
    assert zero.status_code == 400
    assert zero.headers["x-sharecut-error-code"] == "record_upload_refused"

    bad_lease = client.post(
        f"/api/rec/{token}/upload/presign",
        json={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "byte_length": 64,
            "sha256": digest,
        },
        headers={"X-Record-Participant": pid, "X-Record-Lease": "wrong"},
    )
    assert bad_lease.status_code == 403
    assert bad_lease.headers["x-sharecut-error-code"] == "invalid_lease"

    bad_tok = client.post(
        "/api/rec/nonexistent-token-xyz/upload/presign",
        json={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "byte_length": 64,
            "sha256": digest,
        },
        headers=headers,
    )
    assert bad_tok.status_code == 404


def test_direct_upload_end_to_end_multipart_wav_and_cleanup(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_record_runtime_for_tests()
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    pid, lease = _consented_take(ws, room)
    token = room["guest"]["token"]
    client = TestClient(create_app())
    headers = {"X-Record-Participant": pid, "X-Record-Lease": lease}

    store = _FakeMemoryStore()
    monkeypatch.setattr(upload_direct_route, "_resolve_store_client", lambda: store)
    monkeypatch.setattr(upload_direct_route, "cached_guest_put_cors", lambda _u, _o: "ok")

    part0, h0 = _pcm_part(160, offset=0)
    part1, h1 = _pcm_part(96, offset=17)
    full_wav = pcm_wav_header(len(part0) + len(part1)) + part0 + part1
    file_hash = sha256_hex(full_wav)

    # Part 0: presign -> fake PUT -> commit
    p0 = client.post(
        f"/api/rec/{token}/upload/presign",
        json={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "byte_length": len(part0),
            "sha256": h0,
        },
        headers=headers,
    )
    assert p0.status_code == 200
    k0 = p0.json()["object_key"]
    store.objects[k0] = part0
    c0 = client.post(
        f"/api/rec/{token}/upload/commit",
        json={
            "object_key": k0,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": h0,
            "expected_parts": 2,
        },
        headers=headers,
    )
    assert c0.status_code == 200, c0.text
    assert c0.json()["acked"] is True
    assert c0.json()["file_ack"] is False
    assert k0 not in store.objects

    # Part 1 (final): presign -> fake PUT -> commit -> lands clip and deletes object
    p1 = client.post(
        f"/api/rec/{token}/upload/presign",
        json={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 1,
            "byte_length": len(part1),
            "sha256": h1,
        },
        headers=headers,
    )
    assert p1.status_code == 200
    k1 = p1.json()["object_key"]
    store.objects[k1] = part1
    c1 = client.post(
        f"/api/rec/{token}/upload/commit",
        json={
            "object_key": k1,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 1,
            "sha256": h1,
            "file_sha256": file_hash,
            "final": True,
            "expected_parts": 2,
            "join_offset_ms": 0,
        },
        headers=headers,
    )
    assert c1.status_code == 200, c1.text
    body = c1.json()
    assert body["acked"] is True
    assert body["file_ack"] is True
    assert body["newly_acked"] is True
    assert body["landed"] is True
    assert body["land_failed"] is False
    assert k1 not in store.objects
    assert store.deleted == [k0, k1]

    # Verify byte-for-byte landed WAV in raw/
    proj = load_project(minimal_project)
    landed_clips = [c for c in proj.clips if c.source_id != "host"]
    assert len(landed_clips) == 1
    src = next(s for s in proj.sources if s.id == landed_clips[0].source_id)
    source_path = Path(proj.workspace_dir) / src.path
    assert source_path.read_bytes() == full_wav

    # Duplicate idempotent commit
    store.objects[k1] = part1
    dup = client.post(
        f"/api/rec/{token}/upload/commit",
        json={
            "object_key": k1,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 1,
            "sha256": h1,
            "file_sha256": file_hash,
            "final": True,
            "expected_parts": 2,
        },
        headers=headers,
    )
    assert dup.status_code == 200
    assert dup.json()["file_ack"] is True
    assert dup.json()["newly_acked"] is False
    assert k1 not in store.objects


@pytest.mark.parametrize(
    ("sent", "stored"), [("a1b2c3d4e5f60718", "a1b2c3d4e5f60718"), ("x" * 65, None)]
)
def test_direct_commit_of_a_room_tone_carries_the_input_device(
    minimal_project: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
    sent: str,
    stored: str | None,
) -> None:
    reset_record_runtime_for_tests()
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    pid, lease = _consented_take(ws, room)
    token = room["guest"]["token"]
    client = TestClient(create_app())
    headers = {"X-Record-Participant": pid, "X-Record-Lease": lease}
    store = _FakeMemoryStore()
    monkeypatch.setattr(upload_direct_route, "_resolve_store_client", lambda: store)
    monkeypatch.setattr(upload_direct_route, "cached_guest_put_cors", lambda _u, _o: "ok")
    part, digest = _pcm_part(160)
    wav = pcm_wav_header(len(part)) + part
    presigned = client.post(
        f"/api/rec/{token}/upload/presign",
        json={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "byte_length": len(part),
            "sha256": digest,
            "kind": "room_tone",
        },
        headers=headers,
    )
    key = presigned.json()["object_key"]
    store.objects[key] = part

    committed = client.post(
        f"/api/rec/{token}/upload/commit",
        json={
            "object_key": key,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": sha256_hex(wav),
            "final": True,
            "kind": "room_tone",
            "input_device": sent,
        },
        headers=headers,
    )

    assert committed.status_code == 200, committed.text
    assert committed.json()["file_ack"] is True
    rows = RecordUploadService(ws.project).room_tone_status(session_id=room["session_id"])
    assert [row.get("input_device") for row in rows] == [stored]


def test_direct_upload_commit_security_limits_and_cleanup_error(
    minimal_project: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    reset_record_runtime_for_tests()
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    pid, lease = _consented_take(ws, room)
    token = room["guest"]["token"]
    client = TestClient(create_app())
    headers = {"X-Record-Participant": pid, "X-Record-Lease": lease}

    part, digest = _pcm_part(64)
    wav = pcm_wav_header(len(part)) + part
    file_hash = sha256_hex(wav)
    valid_key = direct_upload_object_key(room["session_id"], "keeper", pid, 0, 0, 0, digest)

    store = _FakeMemoryStore()
    monkeypatch.setattr(upload_direct_route, "_resolve_store_client", lambda: store)

    # 1. Wrong/tampered object_key -> 400 and never touches store
    tampered = client.post(
        f"/api/rec/{token}/upload/commit",
        json={
            "object_key": "rec-uploads/other/evil.part",
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": True,
            "expected_parts": 1,
        },
        headers=headers,
    )
    assert tampered.status_code == 400
    assert tampered.headers["x-sharecut-error-code"] == "record_upload_refused"
    assert store.head_calls == []
    assert store.download_calls == []
    assert store.deleted == []

    # 2. Store unavailable -> 409
    monkeypatch.setattr(upload_direct_route, "_resolve_store_client", lambda: None)
    unavail = client.post(
        f"/api/rec/{token}/upload/commit",
        json={
            "object_key": valid_key,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "final": True,
            "expected_parts": 1,
        },
        headers=headers,
    )
    assert unavail.status_code == 409
    assert unavail.headers["x-sharecut-error-code"] == "direct_upload_unavailable"

    # 3. Missing object -> 404
    monkeypatch.setattr(upload_direct_route, "_resolve_store_client", lambda: store)
    missing = client.post(
        f"/api/rec/{token}/upload/commit",
        json={
            "object_key": valid_key,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "final": True,
            "expected_parts": 1,
        },
        headers=headers,
    )
    assert missing.status_code == 404
    assert missing.headers["x-sharecut-error-code"] == "record_upload_object_missing"

    # 4. Oversized via head_object_size -> 413 + deletes object without downloading
    limit = record_upload_max_part_bytes()
    store.objects[valid_key] = b"x"
    store.lie_head_size = limit + 1
    big_head = client.post(
        f"/api/rec/{token}/upload/commit",
        json={
            "object_key": valid_key,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "final": True,
            "expected_parts": 1,
        },
        headers=headers,
    )
    assert big_head.status_code == 413
    assert store.download_calls == []
    assert valid_key not in store.objects

    # 5. Lying head size caught on streamed range (Content-Range total != HEAD size) -> 409
    store.lie_head_size = 10
    store.objects[valid_key] = b"0" * (limit + 1)
    big_stream = client.post(
        f"/api/rec/{token}/upload/commit",
        json={
            "object_key": valid_key,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "final": True,
            "expected_parts": 1,
        },
        headers=headers,
    )
    assert big_stream.status_code == 409
    assert big_stream.headers["x-sharecut-error-code"] == "record_upload_object_changed"
    assert store.download_calls == []
    store.lie_head_size = None

    # 6. sha256 mismatch -> 400 + deletes object
    store.objects[valid_key] = b"wrong-bytes"
    bad_hash = client.post(
        f"/api/rec/{token}/upload/commit",
        json={
            "object_key": valid_key,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": True,
            "expected_parts": 1,
        },
        headers=headers,
    )
    assert bad_hash.status_code == 400
    assert bad_hash.headers["x-sharecut-error-code"] == "record_upload_refused"
    assert valid_key not in store.objects

    # 7. Cleanup delete failure does not mask successful land and never logs SigV4 URL
    store.objects[valid_key] = part
    store.fail_delete = True
    caplog.set_level(logging.WARNING)
    ok_res = client.post(
        f"/api/rec/{token}/upload/commit",
        json={
            "object_key": valid_key,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": True,
            "expected_parts": 1,
        },
        headers=headers,
    )
    assert ok_res.status_code == 200
    assert ok_res.json()["landed"] is True
    assert store.download_calls == []
    assert store.range_calls
    assert "secret-sig-value" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_direct_upload_recovery_link_flow(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_record_runtime_for_tests()
    ws = _seed_premix(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    pid, _lease = _consented_take(ws, room)
    ShareService(ws).revoke_room(room["session_id"])
    recovery = ShareService(ws).create_record_recovery_link(
        session_id=room["session_id"], participant_id=pid
    )
    rec_token = recovery["token"]

    store = _FakeMemoryStore()
    monkeypatch.setattr(upload_direct_route, "_resolve_store_client", lambda: store)
    monkeypatch.setattr(upload_direct_route, "cached_guest_put_cors", lambda _u, _o: "ok")

    part, digest = _pcm_part(64)
    full_wav = pcm_wav_header(len(part)) + part
    file_hash = sha256_hex(full_wav)
    client = TestClient(create_app())
    headers = {"X-Record-Participant": pid}

    presign = client.post(
        f"/api/rec/{rec_token}/upload/presign",
        json={
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "byte_length": len(part),
            "sha256": digest,
        },
        headers=headers,
    )
    assert presign.status_code == 200, presign.text
    assert presign.json()["mode"] == "direct"
    key = presign.json()["object_key"]
    store.objects[key] = part

    commit = client.post(
        f"/api/rec/{rec_token}/upload/commit",
        json={
            "object_key": key,
            "take_index": 0,
            "segment_index": 0,
            "part_seq": 0,
            "sha256": digest,
            "file_sha256": file_hash,
            "final": True,
            "expected_parts": 1,
        },
        headers=headers,
    )
    assert commit.status_code == 200, commit.text
    assert commit.json()["file_ack"] is True
    assert commit.json()["landed"] is True
    assert key not in store.objects
