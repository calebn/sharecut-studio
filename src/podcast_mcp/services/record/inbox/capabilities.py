"""One write-once file per capability Studio minted: which takes of which person it covers."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.engines.guest_inbox_capability import InboxCapability, checked_capability
from podcast_mcp.engines.guest_inbox_pickup import CapabilityScope
from podcast_mcp.engines.guest_inbox_wire import (
    SUITE_2,
    CapabilityId,
    KeyId,
    key_id,
    link_secret_for,
    take_ref_for,
    workspace_ref,
)
from podcast_mcp.services.record.inbox.keys import HostInboxKeys
from podcast_mcp.services.record.inbox.private_json import (
    checksum,
    guest_inbox_dir,
    private_dir,
    read_private_json,
)
from podcast_mcp.util.atomic_file import atomic_create_new
from podcast_mcp.util.coded_error import HostSetupError

_VERSION = 1
_PREFIX = "inbox_capability"


class CapabilityKeyMissing(HostSetupError):
    """A readable row whose key generation is not on this computer."""

    code = "inbox_capability_no_key"

    def __init__(self, message: str, session_id: str, participant_id: str) -> None:
        super().__init__(message)
        self.session_id = session_id
        self.participant_id = participant_id


@dataclass(frozen=True)
class CapabilityRow:
    """What slice 2 writes before it hands a link out."""

    capability_id: CapabilityId
    workspace_ref: str
    session_id: str
    participant_id: str
    takes: tuple[int, ...]
    max_segments_per_take: int
    max_bytes: int
    inbox_key_id: KeyId
    recovery_key_id: KeyId


def _fields(row: CapabilityRow) -> Mapping[str, Any]:
    fields: dict[str, Any] = {
        "version": _VERSION,
        "capability_id": row.capability_id.hex(),
        "workspace_ref": row.workspace_ref,
        "session_id": row.session_id,
        "participant_id": row.participant_id,
        "takes": list(row.takes),
        "max_segments_per_take": row.max_segments_per_take,
        "max_bytes": row.max_bytes,
        "inbox_key_id": row.inbox_key_id.hex(),
        "recovery_key_id": row.recovery_key_id.hex(),
    }
    fields["check"] = checksum(fields)
    return fields


class FileCapabilities:
    def __init__(self, keys: HostInboxKeys, folder: Path | None = None) -> None:
        self._keys = keys
        self.folder = (folder or guest_inbox_dir()) / "capabilities"

    def _path(self, capability_id: CapabilityId) -> Path:
        return self.folder / f"{capability_id.hex()}.json"

    def add(self, row: CapabilityRow) -> None:
        """Write the row once; writing the same row again does nothing.

        The row must name a key generation here and that generation's recovery key, so a link is
        never handed out for a row that pickup could not read.
        """
        generation = self._keys.generation(row.inbox_key_id)
        if generation is None:
            raise CapabilityKeyMissing(
                "that capability names a key that is not here",
                row.session_id,
                row.participant_id,
            )
        if key_id(generation.recovery_pk) != row.recovery_key_id:
            raise HostSetupError(
                "that capability's recovery key is not its generation's", code=f"{_PREFIX}_bad_keys"
            )
        private_dir(self.folder.parent)
        private_dir(self.folder)
        fields = _fields(row)
        data = (json.dumps(fields, indent=2) + "\n").encode()
        try:
            atomic_create_new(self._path(row.capability_id), lambda out: out.write(data))
        except FileExistsError:
            if read_private_json(self._path(row.capability_id), _PREFIX) != fields:
                raise HostSetupError(
                    "that capability already has another row", code=f"{_PREFIX}_exists"
                ) from None

    def get(self, capability_id: CapabilityId) -> CapabilityScope | None:
        """None when Studio has no row. A row that cannot be trusted raises ``HostSetupError``."""
        path = self._path(capability_id)
        data = read_private_json(path, _PREFIX)
        if data is None:
            return None
        damaged = HostSetupError(f"{path} is damaged", code=f"{_PREFIX}_damaged")
        try:
            if data["check"] != checksum(data) or data["version"] != _VERSION:
                raise damaged
            if data["capability_id"] != capability_id.hex():
                raise damaged
            inbox_key_id = KeyId(bytes.fromhex(data["inbox_key_id"]))
            session_id, participant_id = str(data["session_id"]), str(data["participant_id"])
            takes = tuple(int(take) for take in data["takes"])
            generation = self._keys.generation(inbox_key_id)
            if generation is None:
                raise CapabilityKeyMissing(
                    f"{path} names a key that is not here", session_id, participant_id
                )
            secret = link_secret_for(generation.link_root, capability_id, participant_id)
            capability = checked_capability(
                InboxCapability(
                    capability_id=capability_id,
                    workspace_ref=workspace_ref(data["workspace_ref"]),
                    take_refs=frozenset(take_ref_for(secret, session_id, take) for take in takes),
                    max_segments_per_take=int(data["max_segments_per_take"]),
                    max_bytes=int(data["max_bytes"]),
                    inbox_key_id=inbox_key_id,
                    recovery_key_id=KeyId(bytes.fromhex(data["recovery_key_id"])),
                    suite_id=SUITE_2,
                    public_keys=generation.public_keys,
                )
            )
        except HostSetupError:
            raise
        except (KeyError, TypeError, ValueError):
            raise damaged from None
        return CapabilityScope(capability, session_id, participant_id, takes)
