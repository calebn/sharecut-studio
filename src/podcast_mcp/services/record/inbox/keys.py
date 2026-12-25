"""The host's inbox keys, one generation per ``inbox_key_id``. The recovery seed is never stored here.

Every generation is a suite 2 (X-Wing) generation: the inbox key is the X-Wing seed derived from
``inbox_root`` and the recovery key is stored as its X-Wing public key (#6557).
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from podcast_mcp.engines.guest_inbox_suite2 import PublicKeys, inbox_kem_seed
from podcast_mcp.engines.guest_inbox_wire import XWING_PK_LEN, KeyId, key_id
from podcast_mcp.services.record.inbox.cipher import is_xwing_public_key, xwing_public_key
from podcast_mcp.services.record.inbox.private_json import (
    FILE_MODE,
    checksum,
    guest_inbox_dir,
    private_dir,
    read_private_json,
)
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.coded_error import HostSetupError
from podcast_mcp.util.file_locks import hold_shared_file_lock

KEYS_FILENAME = "keys.json"
# Version 2: X-Wing keys. Version 1 held X25519 keys; no build ever wrote one.
_VERSION = 2
_PREFIX = "inbox_keys"
_LOCK_TIMEOUT_SEC = 10.0
_SECRET_LENGTHS = {"inbox_root": 32, "link_root": 32, "recovery_pk": XWING_PK_LEN}


@dataclass(frozen=True)
class InboxKeyGeneration:
    key_id: KeyId
    inbox_root: bytes = field(repr=False)
    link_root: bytes = field(repr=False)
    recovery_pk: bytes

    @property
    def inbox_sk(self) -> bytes:
        return inbox_kem_seed(self.inbox_root)

    @property
    def public_keys(self) -> PublicKeys:
        """The two X-Wing public keys the broker hands a version 2 link's guest."""
        return PublicKeys(xwing_public_key(self.inbox_sk), self.recovery_pk)


class HostInboxKeys(Protocol):
    def is_set_up(self) -> bool: ...

    def generation(self, key_id: KeyId) -> InboxKeyGeneration | None: ...


def _inbox_key_id(inbox_root: bytes) -> KeyId:
    return key_id(xwing_public_key(inbox_kem_seed(inbox_root)))


def _damaged(path: Path) -> HostSetupError:
    return HostSetupError(f"{path} is damaged", code=f"{_PREFIX}_damaged")


def _parse_generation(path: Path, name: str, row: Any) -> InboxKeyGeneration:
    try:
        if row["check"] != checksum(row):
            raise _damaged(path)
        values = {key: bytes.fromhex(row[key]) for key in _SECRET_LENGTHS}
    except (KeyError, TypeError, ValueError):
        raise _damaged(path) from None
    if any(len(values[key]) != size for key, size in _SECRET_LENGTHS.items()):
        raise _damaged(path)
    derived = _inbox_key_id(values["inbox_root"])
    if derived.hex() != name:
        raise _damaged(path)
    return InboxKeyGeneration(derived, **values)


class FileInboxKeys:
    """``keys.json`` (mode 0600). Nothing here creates a key by itself, and nothing repairs one."""

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder or guest_inbox_dir()
        self.path = self.folder / KEYS_FILENAME

    def _load(self) -> Mapping[str, Any] | None:
        data = read_private_json(self.path, _PREFIX)
        if data is None:
            return None
        version = data.get("version")
        if isinstance(version, int) and version > _VERSION:
            raise HostSetupError(
                f"{self.path} was written by a newer version", code=f"{_PREFIX}_newer"
            )
        if version != _VERSION or not isinstance(data.get("generations"), dict):
            raise _damaged(self.path)
        return data

    def is_set_up(self) -> bool:
        return self._load() is not None

    def generation(self, key_id: KeyId) -> InboxKeyGeneration | None:
        data = self._load()
        if data is None:
            return None
        row = data["generations"].get(key_id.hex())
        return None if row is None else _parse_generation(self.path, key_id.hex(), row)

    def add(self, inbox_root: bytes, link_root: bytes, recovery_pk: bytes) -> InboxKeyGeneration:
        """Add a generation and make it current. An existing generation is never changed.

        Values are checked before anything is written, because a written row is never repaired.
        """
        given = {"inbox_root": inbox_root, "link_root": link_root, "recovery_pk": recovery_pk}
        if any(len(given[key]) != size for key, size in _SECRET_LENGTHS.items()) or not (
            is_xwing_public_key(recovery_pk)
        ):
            raise HostSetupError(
                "an inbox key needs 32-byte roots and an X-Wing recovery key",
                code=f"{_PREFIX}_bad_input",
            )
        made = InboxKeyGeneration(_inbox_key_id(inbox_root), inbox_root, link_root, recovery_pk)
        private_dir(self.folder)
        with hold_shared_file_lock(self.folder / "keys.lock", timeout=_LOCK_TIMEOUT_SEC):
            data = self._load()
            generations = {} if data is None else dict(data["generations"])
            name = made.key_id.hex()
            if name in generations:
                if _parse_generation(self.path, name, generations[name]) != made:
                    raise HostSetupError(
                        "that inbox key already has other secrets", code=f"{_PREFIX}_exists"
                    )
                return made
            row: dict[str, Any] = {
                "inbox_root": inbox_root.hex(),
                "link_root": link_root.hex(),
                "recovery_pk": recovery_pk.hex(),
                "created_ns": time.time_ns(),
            }
            row["check"] = checksum(row)
            generations[name] = row
            write_json_atomic(
                self.path,
                {"version": _VERSION, "current": name, "generations": generations},
                mode=FILE_MODE,
            )
            if self.generation(made.key_id) != made:
                raise _damaged(self.path)
        return made
