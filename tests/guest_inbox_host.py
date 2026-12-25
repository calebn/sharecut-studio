"""A real project with an ended record session and seeded host inbox keys, for pickup tests."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from tests.guest_inbox_fake_broker import FakeBroker

from podcast_mcp.engines.guest_inbox_capability import Revocation
from podcast_mcp.engines.guest_inbox_host_port import AttemptRef
from podcast_mcp.engines.guest_inbox_seal import make_header, seal_manifest, seal_part
from podcast_mcp.engines.guest_inbox_wire import (
    PCM_PART_BYTES,
    ROOM_TONE_TAKE_INDEX,
    WAV_HEADER_LEN,
    CapabilityId,
    EnvelopeId,
    InboxHeader,
    InboxManifest,
    Sha256,
    envelope_id_for,
    link_secret_for,
    saved_commit_for,
    sha256,
    sign_manifest,
    take_ref_for,
)
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.record.inbox.cipher import Suite2Cipher, xwing_public_key
from podcast_mcp.services.record.inbox.keys import InboxKeyGeneration
from podcast_mcp.util.wav import pcm_wav_header

SESSION = "room1"
GUEST = "p_aa"
CAPABILITY = CapabilityId(b"c" * 16)
INBOX_ROOT = bytes(range(32))
LINK_ROOT = bytes(range(32, 64))
RECOVERY_PK = xwing_public_key(bytes(range(64, 96)))


@dataclass(frozen=True)
class GuestUpload:
    """One sealed envelope, as the guest would stage it."""

    header: InboxHeader
    manifest_ct: bytes
    parts: tuple[bytes, ...]
    wav: bytes
    link_secret: bytes

    def stage(self, broker: FakeBroker) -> AttemptRef:
        return broker.stage(self.header, self.manifest_ct, list(self.parts))


def seal_upload(
    generation: InboxKeyGeneration,
    pcm: bytes,
    *,
    session_id: str = SESSION,
    participant_id: str = GUEST,
    take_index: int = 0,
    segment_index: int = 0,
    capability_id: CapabilityId = CAPABILITY,
    ck: bytes = b"k" * 32,
    join_offset_ms: int | None = None,
    file_sha256: bytes | None = None,
) -> GuestUpload:
    cipher = Suite2Cipher()
    wav = pcm_wav_header(len(pcm)) + pcm
    digest = Sha256(file_sha256) if file_sha256 else sha256(wav)
    secret = link_secret_for(generation.link_root, capability_id, participant_id)
    take_ref = take_ref_for(secret, session_id, take_index)
    envelope_id = EnvelopeId(envelope_id_for(secret, take_ref, segment_index, digest))
    header = make_header(
        cipher,
        ck,
        envelope_id=envelope_id,
        capability_id=capability_id,
        take_ref=take_ref,
        segment_index=segment_index,
        wav_byte_length=WAV_HEADER_LEN + len(pcm),
        saved_commit=saved_commit_for(secret, envelope_id, digest),
        inbox_pk=generation.public_keys.inbox_pk,
        recovery_pk=generation.recovery_pk,
    )
    chunks = [pcm[i : i + PCM_PART_BYTES] for i in range(0, len(pcm), PCM_PART_BYTES)]
    digests = tuple(sha256(chunk) for chunk in chunks)
    room_tone = take_index == ROOM_TONE_TAKE_INDEX
    manifest = sign_manifest(
        secret,
        header,
        InboxManifest(
            kind="room_tone" if room_tone else "keeper",
            take_index=take_index,
            file_sha256=digest,
            join_offset_ms=join_offset_ms,
            session_id=session_id,
            participant_id=participant_id,
            input_device=None,
            clipping=None,
            clipping_truncated=False,
            part_sha256=digests,
            origin_mac=b"\x00" * 32,
        ),
    )
    return GuestUpload(
        header,
        seal_manifest(cipher, ck, header, manifest),
        tuple(
            seal_part(cipher, ck, header, seq, chunk, digests) for seq, chunk in enumerate(chunks)
        ),
        wav,
        secret,
    )


@dataclass
class FakeRevocations:
    facts: list[Revocation] = field(default_factory=list)

    def for_capability(self, capability_id: CapabilityId) -> tuple[Revocation, ...]:
        return tuple(self.facts)


def participant(pid: str = GUEST, **extra: object) -> dict:
    return {
        "participant_id": pid,
        "role": "guest",
        "display_name": "Ada",
        "consented": True,
        "consented_wall_ms": 1_000,
        "joined_wall_ms": 500,
        "removed": False,
        **extra,
    }


def take(index: int = 0, consented: Sequence[str] = (GUEST,)) -> dict:
    return {
        "take_index": index,
        "recording_ms": 60_000,
        "session_start_wall_ms": 10_000 + index * 100_000,
        "session_start_iso": "2026-01-01T00:00:00Z",
        "stopped_wall_ms": 70_000 + index * 100_000,
        "consented_participant_ids": list(consented),
    }


def write_session(
    project: EpisodeProject,
    *,
    participants: Sequence[dict] | None = None,
    takes: Sequence[dict] | None = None,
) -> None:
    """The saved summary of an ended session."""
    path = project.workspace_path() / "artifacts" / "record_session_summaries.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "participants": list(participants if participants is not None else [participant()]),
        "takes": list(takes if takes is not None else [take()]),
    }
    path.write_text(json.dumps({SESSION: row}))


def make_project(folder: Path) -> EpisodeProject:
    project = EpisodeProject.create("test_episode", str(folder))
    project.ensure_dirs()
    save_project(project)
    write_session(project)
    return project
