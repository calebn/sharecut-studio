"""A recorded episode, seeded host keys and a fake broker, for pickup service tests."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from tests.guest_inbox_fake_broker import FakeBroker
from tests.guest_inbox_host import (
    CAPABILITY,
    INBOX_ROOT,
    LINK_ROOT,
    RECOVERY_PK,
    FakeRevocations,
    GuestUpload,
    seal_upload,
)
from tests.guest_inbox_http_server import serving

from podcast_mcp.engines.guest_inbox_host_port import AttemptRef, HostBroker
from podcast_mcp.engines.guest_inbox_wire import ROOM_TONE_TAKE_INDEX, key_id
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record.inbox.capabilities import CapabilityRow, FileCapabilities
from podcast_mcp.services.record.inbox.keys import FileInboxKeys, InboxKeyGeneration
from podcast_mcp.services.record.inbox.outcomes import PassDone, PickupOutcome
from podcast_mcp.services.record.inbox.pickup import InboxPickup
from podcast_mcp.services.record.landing_math import record_source_prefix
from podcast_mcp.services.record.service import RecordSessionService
from podcast_mcp.services.record.upload import RecordUploadService, sha256_hex
from test_record_landing import _cmd, _consent_room, _isolate, _seed

PCM = bytes(i % 251 for i in range(96_000))

__all__ = ["PCM", "Rig", "inbox_transport", "make_rig"]


@pytest.fixture(params=["direct", "http"])
def inbox_transport(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator:
    """Runs a pickup suite on the fake broker itself, and again with HTTP in between."""
    if request.param == "direct":
        yield
        return
    with ExitStack() as servers:
        clients: dict[int, HostBroker] = {}

        def over_http(rig: Rig) -> HostBroker:
            if id(rig.broker) not in clients:
                clients[id(rig.broker)] = servers.enter_context(serving(rig.broker)).client()
            return clients[id(rig.broker)]

        monkeypatch.setattr(Rig, "port", over_http)
        yield


@dataclass
class Rig:
    project_file: Path
    session_id: str
    guest: str
    generation: InboxKeyGeneration
    room: RecordSessionService
    broker: FakeBroker = field(default_factory=FakeBroker)
    revocations: FakeRevocations = field(default_factory=FakeRevocations)

    @property
    def keys(self) -> FileInboxKeys:
        return FileInboxKeys()

    @property
    def capabilities(self) -> FileCapabilities:
        return FileCapabilities(self.keys)

    def port(self) -> HostBroker:
        """What the pickup service talks to."""
        return self.broker

    def workspace(self) -> ProjectWorkspace:
        return ProjectWorkspace.open(self.project_file)

    def uploader(self) -> RecordUploadService:
        return RecordUploadService(load_project(self.project_file))

    def service(self) -> InboxPickup:
        keys = self.keys
        return InboxPickup(self.port(), keys, FileCapabilities(keys), self.revocations)

    def pickup(self) -> list[PickupOutcome]:
        """One pass by a new service over the same disk and broker."""
        result = self.service().pickup_once(self.workspace())
        assert isinstance(result, PassDone), result
        return [outcome for _ref, outcome in result.results]

    def add_capability(self, takes: tuple[int, ...] = (0, ROOM_TONE_TAKE_INDEX)) -> None:
        self.capabilities.add(self.capability_row(takes))

    def capability_row(self, takes: tuple[int, ...] = (0, ROOM_TONE_TAKE_INDEX)) -> CapabilityRow:
        return CapabilityRow(
            capability_id=CAPABILITY,
            workspace_ref="ws_main",
            session_id=self.session_id,
            participant_id=self.guest,
            takes=takes,
            max_segments_per_take=4,
            max_bytes=10**10,
            inbox_key_id=self.generation.key_id,
            recovery_key_id=key_id(RECOVERY_PK),
        )

    def seal(self, pcm: bytes = PCM, **kwargs) -> GuestUpload:
        kwargs.setdefault("session_id", self.session_id)
        kwargs.setdefault("participant_id", self.guest)
        return seal_upload(self.generation, pcm, **kwargs)

    def stage(self, pcm: bytes = PCM, **kwargs) -> AttemptRef:
        return self.seal(pcm, **kwargs).stage(self.broker)

    def clips(self) -> list:
        prefix = record_source_prefix(self.session_id)
        return [
            clip
            for clip in load_project(self.project_file).clips
            if (clip.source_id or "").startswith(prefix)
        ]

    def segments(self) -> list[dict]:
        return self.uploader().status(session_id=self.session_id)["segments"]

    def staged_files(self) -> list[Path]:
        folder = load_project(self.project_file).workspace_path() / "artifacts" / "record"
        return list((folder / "inbox-staging").glob("*"))

    def direct_upload(
        self, pcm: bytes = PCM, *, final: bool = True, segment_index: int = 0
    ) -> None:
        wav = self.seal(pcm).wav
        self.uploader().ingest_part(
            session_id=self.session_id,
            take_index=0,
            participant_id=self.guest,
            segment_index=segment_index,
            part_seq=0,
            data=pcm,
            digest=sha256_hex(pcm),
            file_sha256=sha256_hex(wav) if final else None,
            final=final,
        )


def make_rig(
    minimal_project: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    target: dict | None = None,
    stop: bool = True,
) -> Rig:
    """An ended session whose one consented guest has not uploaded their take."""
    monkeypatch.delenv("PODCAST_SESSION_AUTHZ", raising=False)
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room(target=target)
    svc, guest = _consent_room(ws, room)
    svc.submit(_cmd("Start"), now_wall_ms=0)
    if stop:
        svc.submit(_cmd("Stop"), now_wall_ms=3_000)
    generation = FileInboxKeys().add(INBOX_ROOT, LINK_ROOT, RECOVERY_PK)
    rig = Rig(minimal_project, room["session_id"], guest, generation, svc)
    rig.add_capability()
    return rig
