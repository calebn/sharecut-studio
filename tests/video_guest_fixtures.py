from __future__ import annotations

import base64
import hashlib
import struct
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.fake_s3_server import FakeS3Server, put_url
from tests.test_record_landing import _cmd, _isolate, _seed
from tests.video_segment_fixtures import make_mp4

from podcast_mcp.gui.routes import record_video_upload as route
from podcast_mcp.gui.server import create_app
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import HOST_PARTICIPANT_ID, RecordSessionService
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.service import next_record_client_seq
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentKey,
    VideoSegmentRow,
    VideoSegmentStore,
    cached_video_segment_store,
)
from podcast_mcp.services.record.video_upload_caps import VIDEO_PART_BYTES
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.object_store import part_checksum_b64
from podcast_mcp.util.workspace_admission import project_ref

GUEST_CAPS = ["join", "monitor", "video"]
MIB = 1024 * 1024


@dataclass
class Guest:
    pid: str
    lease: str

    @property
    def headers(self) -> dict[str, str]:
        return {
            "X-Record-Participant": self.pid,
            "X-Record-Lease": self.lease,
            "X-ShareCut-Relayed": "1",
        }


@dataclass
class Wakes:
    count: int = 0

    def wake(self) -> None:
        self.count += 1

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        yield


@dataclass
class VideoRoom:
    ws: ProjectWorkspace
    room: dict[str, Any]
    guests: list[Guest]
    server: FakeS3Server
    client: Any
    http: TestClient
    wakes: Wakes = field(default_factory=Wakes)

    @property
    def sid(self) -> str:
        return str(self.room["session_id"])

    @property
    def token(self) -> str:
        return str(self.room["guest"]["token"])

    def service(self) -> RecordSessionService:
        project = ProjectWorkspace.open(self.ws.path).project
        return RecordSessionService(project, session_id=self.sid)

    def store(self) -> VideoSegmentStore:
        project = ProjectWorkspace.open(self.ws.path).project
        return cached_video_segment_store(sync_db_path(project), workspace_ref=project_ref(project))

    def key(self, take: int = 0, segment: int = 0, guest: int = 0) -> VideoSegmentKey:
        return VideoSegmentKey(self.sid, take, self.guests[guest].pid, segment)

    def row(self, take: int = 0, segment: int = 0, guest: int = 0) -> VideoSegmentRow | None:
        return self.store().get(self.key(take, segment, guest))

    def url(self, tail: str = "", token: str | None = None) -> str:
        return f"/api/rec/{token or self.token}/video/segments{tail}"

    def presign(self, payload: bytes, *, guest: int = 0, parts: bool = False, **over: Any) -> Any:
        body = presign_body(payload, parts=parts, mode=self.mode(), **over)
        return self.http.post(self.url("/presign"), json=body, headers=self.guests[guest].headers)

    def complete(self, payload: bytes, *, guest: int = 0, **over: Any) -> Any:
        body = {"take_index": 0, "segment_index": 0, "sha256": sha(payload), **over}
        return self.http.post(self.url("/complete"), json=body, headers=self.guests[guest].headers)

    def status(self, *, guest: int = 0) -> Any:
        return self.http.get(self.url(), headers=self.guests[guest].headers)

    def host_leaves(self) -> None:
        self.service().disconnect(HOST_PARTICIPANT_ID, connection_id="h1")

    def mode(self) -> str:
        return "md5" if self.server.profile.name == "minio" else "sha256"

    def put(self, response: Any, payload: bytes, *, only: set[int] | None = None) -> list[int]:
        sent = []
        for part in response.json()["parts"]:
            if only is not None and part["n"] not in only:
                continue
            start = (part["n"] - 1) * VIDEO_PART_BYTES
            piece = payload[start : start + part["content_length"]]
            assert len(piece) == part["content_length"]
            assert put_url(part["url"], piece, part["headers"]) == 200
            sent.append(part["n"])
        return sent

    def upload(self, payload: bytes, *, guest: int = 0, **over: Any) -> Any:
        response = self.presign(payload, guest=guest, parts=True, **over)
        assert response.status_code == 200, response.text
        self.put(response, payload)
        return response


def sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def pieces(payload: bytes) -> list[bytes]:
    return [payload[i : i + VIDEO_PART_BYTES] for i in range(0, len(payload), VIDEO_PART_BYTES)]


def presign_body(
    payload: bytes, *, parts: bool = False, mode: str = "sha256", **over: Any
) -> dict[str, Any]:
    body = {
        "take_index": 0,
        "segment_index": 0,
        "sha256": sha(payload),
        "declared_bytes": len(payload),
        "start_session_sec": 0.0,
        "duration_sec": 2.0,
        "rung_id": "720p30",
        "parts": [
            {"n": n, "digest_b64": part_checksum_b64(mode, piece)}
            for n, piece in enumerate(pieces(payload), start=1)
        ]
        if parts
        else [],
    }
    return {**body, **over}


def fake_digest(mode: str = "sha256") -> str:
    return base64.b64encode(bytes(32 if mode == "sha256" else 16)).decode("ascii")


def small_mp4(tmp_path: Path, seconds: float = 2.0) -> bytes:
    return make_mp4(tmp_path / f"guest-{seconds:g}.mp4", seconds=seconds).read_bytes()


def padded_mp4(tmp_path: Path, size: int, seconds: float = 2.0) -> bytes:
    clip = small_mp4(tmp_path, seconds)
    pad = size - len(clip)
    return clip + struct.pack(">I4s", pad, b"free") + bytes(pad - 8)


def join_guest(svc: RecordSessionService, share_id: str, name: str) -> Guest:
    echo, _snap = svc.join(
        share_id=share_id,
        role="guest",
        display_name=name,
        client_id=name,
        connection_id=f"conn-{name}",
        capabilities=GUEST_CAPS,
        client_seq=next_record_client_seq(),
    )
    guest = Guest(str(echo["participant_id"]), str(echo["lease"]))
    consent(svc, guest, True)
    return guest


def consent(
    svc: RecordSessionService, guest: Guest, accepted: bool, *, at_ms: int | None = None
) -> None:
    svc.submit(
        RecordCommand.parse(
            command_type="Consent",
            payload={"accepted": accepted, "display_name": "Ava"},
            client_id="rec-guest",
            role="guest",
            participant_id=guest.pid,
            client_seq=next_record_client_seq(),
        ),
        capabilities=GUEST_CAPS,
        now_wall_ms=at_ms,
    )


@contextmanager
def video_room(
    minimal_project: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    profile: str = "s3",
    guests: int = 1,
    stop: bool = True,
    start_ms: int = 0,
) -> Iterator[VideoRoom]:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room(with_video=True)
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    svc.join(role="host", display_name="Host", client_id="host", connection_id="h1")
    joined = [join_guest(svc, room["guest"]["id"], f"g{index}") for index in range(guests)]
    svc.submit(_cmd("Start"), now_wall_ms=start_ms)
    if stop:
        svc.submit(_cmd("Stop"), now_wall_ms=start_ms + 20_000)
    with FakeS3Server(profile) as server:
        client = server.client()
        monkeypatch.setattr(route, "_store_client", lambda: client)
        monkeypatch.setattr(route, "cached_guest_put_cors", lambda *_a, **_k: "ok")
        app = create_app()
        built = VideoRoom(ws, room, joined, server, client, TestClient(app))
        app.state.video_landing_worker = built.wakes
        yield built
