"""Fetch one envelope's objects and write its plaintext to a private staging file.

Ciphertext is never written to disk. A transfer that differs from the broker's stored digest failed
in transit, so the guest is never refused for it.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from collections import deque
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.guest_inbox import PartStaged
from podcast_mcp.engines.guest_inbox_host_port import AttemptRef, HostBroker
from podcast_mcp.engines.guest_inbox_pickup import ObservedPlaintext
from podcast_mcp.engines.guest_inbox_ports import InboxCipher, InboxCipherError
from podcast_mcp.engines.guest_inbox_seal import open_part
from podcast_mcp.engines.guest_inbox_wire import (
    WAV_HEADER_LEN,
    InboxHeader,
    InboxManifest,
    Sha256,
    part_object_name,
    sha256,
)
from podcast_mcp.services.record.inbox.private_json import private_dir
from podcast_mcp.util.wav import pcm_wav_header

FETCH_WINDOW = 4
_ATTEMPTS = 2
_SAMPLE_RATE = 48_000


@dataclass(frozen=True)
class TransferFailed:
    """Two transfers of one object differed from the broker's digest."""


@dataclass(frozen=True)
class _Unopened:
    """The broker's own bytes did not open, twice."""


def fetch_checked(
    broker: HostBroker, ref: AttemptRef, name: str, expected: PartStaged
) -> bytes | None:
    """The object as the broker stored it, or None when two transfers differed from its digest."""
    for _ in range(_ATTEMPTS):
        data = broker.fetch(ref, name, expected.ct_len)
        if len(data) == expected.ct_len and sha256(data) == expected.ct_sha256:
            return data
    return None


def _open_one(
    broker: HostBroker,
    ref: AttemptRef,
    name: str,
    expected: PartStaged,
    opener: Callable[[bytes], bytes],
) -> bytes | _Unopened | TransferFailed:
    stored_fetches = 0
    for _ in range(_ATTEMPTS):
        data = broker.fetch(ref, name, expected.ct_len)
        if len(data) != expected.ct_len or sha256(data) != expected.ct_sha256:
            continue
        stored_fetches += 1
        try:
            return opener(data)
        except InboxCipherError:
            continue
    return _Unopened() if stored_fetches == _ATTEMPTS else TransferFailed()


def staging_dir(record_dir: Path) -> Path:
    return record_dir / "inbox-staging"


def sweep_staging(record_dir: Path) -> None:
    """Delete plaintext a killed pass left behind. Call only under the pickup lock."""
    for path in staging_dir(record_dir).glob("*.wav"):
        path.unlink(missing_ok=True)


def staged_path(record_dir: Path, header_hash: Sha256) -> Path:
    return staging_dir(record_dir) / f"{header_hash.hex()}.wav"


def has_room(record_dir: Path, wav_byte_length: int) -> bool:
    folder = private_dir(staging_dir(record_dir))
    return shutil.disk_usage(folder).free > wav_byte_length


def download_parts(
    broker: HostBroker,
    cipher: InboxCipher,
    ref: AttemptRef,
    header: InboxHeader,
    manifest: InboxManifest,
    ck: bytes,
    objects: Mapping[str, PartStaged],
    dest: Path,
) -> ObservedPlaintext | TransferFailed:
    """Write header plus PCM to *dest* (mode 0600) and report what was actually read."""
    private_dir(dest.parent)
    dest.unlink(missing_ok=True)
    head = pcm_wav_header(header.wav_byte_length - WAV_HEADER_LEN, _SAMPLE_RATE)
    hasher = hashlib.sha256(head)
    seen: list[Sha256 | None] = []

    def opener(seq: int) -> Callable[[bytes], bytes]:
        return lambda data: open_part(cipher, ck, header, seq, data, manifest.part_sha256)

    with (
        open(dest, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as out,
        ThreadPoolExecutor(max_workers=FETCH_WINDOW) as pool,
    ):
        out.write(head)
        window: deque[Future[bytes | _Unopened | TransferFailed]] = deque()
        upcoming = iter(range(header.part_count))
        while True:
            for seq in upcoming:
                name = part_object_name(seq)
                window.append(pool.submit(_open_one, broker, ref, name, objects[name], opener(seq)))
                if len(window) == FETCH_WINDOW:
                    break
            if not window:
                break
            got = window.popleft().result()
            if isinstance(got, TransferFailed):
                return got
            if isinstance(got, _Unopened):
                seen.append(None)
                continue
            seen.append(manifest.part_sha256[len(seen)])
            hasher.update(got)
            out.write(got)
    if None in seen:
        return ObservedPlaintext(tuple(seen), None, mismatched_fetches=_ATTEMPTS)
    return ObservedPlaintext(tuple(seen), Sha256(hasher.digest()))
