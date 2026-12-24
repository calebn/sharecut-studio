"""Downloading an envelope: broker digests, two real fetches and private staging (#5268)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from tests.guest_inbox_fake_broker import FakeBroker
from tests.guest_inbox_host import INBOX_ROOT, LINK_ROOT, RECOVERY_PK, GuestUpload, seal_upload

from podcast_mcp.engines.guest_inbox_host_port import BrokerUnavailable
from podcast_mcp.engines.guest_inbox_seal import open_manifest, unwrap_content_key
from podcast_mcp.engines.guest_inbox_wire import PCM_PART_BYTES, part_object_name, sha256
from podcast_mcp.services.record.inbox.cipher import Suite1Cipher
from podcast_mcp.services.record.inbox.download import (
    FETCH_WINDOW,
    TransferFailed,
    download_parts,
)
from podcast_mcp.services.record.inbox.keys import FileInboxKeys, InboxKeyGeneration

PCM = bytes(range(256)) * (PCM_PART_BYTES * (FETCH_WINDOW + 1) // 256) + b"tail!!"


@pytest.fixture(scope="module")
def generation(tmp_path_factory: pytest.TempPathFactory) -> InboxKeyGeneration:
    keys = FileInboxKeys(tmp_path_factory.mktemp("keys") / "guest-inbox")
    return keys.add(INBOX_ROOT, LINK_ROOT, RECOVERY_PK)


@pytest.fixture(scope="module")
def upload(generation: InboxKeyGeneration) -> GuestUpload:
    return seal_upload(generation, PCM)


def run(broker: FakeBroker, upload: GuestUpload, generation: InboxKeyGeneration, dest: Path):
    ref = upload.stage(broker)
    cipher = Suite1Cipher()
    ck = unwrap_content_key(cipher, upload.header, generation.inbox_sk, "inbox")
    manifest = open_manifest(cipher, ck, upload.header, upload.manifest_ct)
    objects = broker.attempts[ref].digests
    return (
        ref,
        manifest,
        lambda: download_parts(broker, cipher, ref, upload.header, manifest, ck, objects, dest),
    )


def fetches(broker: FakeBroker, seq: int) -> int:
    return sum(name == part_object_name(seq) for _ref, name in broker.fetched)


def test_the_parts_become_the_wav_in_a_private_file(upload, generation, tmp_path: Path) -> None:
    dest = tmp_path / "inbox-staging" / "a.wav"
    broker = FakeBroker()
    _ref, manifest, download = run(broker, upload, generation, dest)

    observed = download()

    assert dest.read_bytes() == upload.wav
    assert observed.file_sha256 == manifest.file_sha256 == sha256(upload.wav)
    assert observed.part_sha256 == manifest.part_sha256
    if os.name == "posix":
        assert dest.stat().st_mode & 0o777 == 0o600
        assert dest.parent.stat().st_mode & 0o777 == 0o700


def _corrupting(broker: FakeBroker, monkeypatch: pytest.MonkeyPatch, seq: int, times: int) -> None:
    fetch = broker.fetch
    left = [times]

    def corrupt(ref, name: str, max_bytes: int) -> bytes:
        data = fetch(ref, name, max_bytes)
        if name == part_object_name(seq) and left[0]:
            left[0] -= 1
            return bytes([data[0] ^ 1]) + data[1:]
        return data

    monkeypatch.setattr(broker, "fetch", corrupt)


@pytest.mark.parametrize("times", [1, 2])
def test_a_bad_transfer_is_fetched_once_more_and_never_blames_the_guest(
    upload, generation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, times: int
) -> None:
    broker = FakeBroker()
    _ref, _manifest, download = run(broker, upload, generation, tmp_path / "s" / "a.wav")
    _corrupting(broker, monkeypatch, 1, times)

    got = download()

    assert fetches(broker, 1) == 2
    if times == 1:
        assert (tmp_path / "s" / "a.wav").read_bytes() == upload.wav
    else:
        assert got == TransferFailed()


def test_the_brokers_own_bytes_that_do_not_open_are_read_twice(
    upload, generation, tmp_path: Path
) -> None:
    broker = FakeBroker()
    ref, manifest, _ = run(broker, upload, generation, tmp_path / "unused.wav")
    tampered = bytes([upload.parts[1][0] ^ 1]) + upload.parts[1][1:]
    broker.attempts[ref].objects[part_object_name(1)] = tampered
    broker.attempts[ref].digests[part_object_name(1)] = type(
        broker.attempts[ref].digests[part_object_name(1)]
    )(len(tampered), sha256(tampered))
    cipher = Suite1Cipher()
    ck = unwrap_content_key(cipher, upload.header, generation.inbox_sk, "inbox")

    observed = download_parts(
        broker,
        cipher,
        ref,
        upload.header,
        manifest,
        ck,
        broker.attempts[ref].digests,
        tmp_path / "s" / "a.wav",
    )

    assert fetches(broker, 1) == 2
    assert observed.part_sha256[1] is None and observed.file_sha256 is None
    assert observed.mismatched_fetches == 2


def test_a_broker_outage_is_raised(upload, generation, tmp_path: Path) -> None:
    broker = FakeBroker()
    _ref, _manifest, download = run(broker, upload, generation, tmp_path / "s" / "a.wav")

    def down(call: str, *_: object) -> None:
        if call == "fetch":
            raise BrokerUnavailable("down")

    broker.before = down
    with pytest.raises(BrokerUnavailable):
        download()
