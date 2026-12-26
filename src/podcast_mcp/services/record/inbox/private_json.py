"""Private, self-checked JSON files of the guest inbox, under the config folder."""

from __future__ import annotations

import hashlib
import json
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from podcast_mcp import settings
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_json import load_json_object
from podcast_mcp.util.coded_error import HostSetupError

FILE_MODE = 0o600
FOLDER_MODE = 0o700
KEYS_FILENAME = "keys.json"


def guest_inbox_dir() -> Path:
    return settings.config_dir() / "guest-inbox"


def inbox_keys_present() -> bool:
    """Whether this computer has an inbox key file, asked without loading the cipher."""
    return (guest_inbox_dir() / KEYS_FILENAME).is_file()


def private_dir(path: Path) -> Path:
    path.mkdir(mode=FOLDER_MODE, parents=True, exist_ok=True)
    path.chmod(FOLDER_MODE)
    return path


def checksum(fields: Mapping[str, Any]) -> str:
    """A digest of every field but ``check``, so a damaged value is not mistaken for a real one."""
    body = {name: value for name, value in fields.items() if name != "check"}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def read_private_json(path: Path, prefix: str) -> Mapping[str, Any] | None:
    """The object in *path*, or None when there is no file.

    Raises ``HostSetupError`` with ``{prefix}_not_private``, ``_unreadable`` or ``_damaged``.
    The file is never changed.
    """
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise HostSetupError(f"{path} cannot be read", code=f"{prefix}_unreadable") from exc
    if host_platform.current().is_posix and mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise HostSetupError(
            f"{path} is readable by other users. Run: chmod 600 {path}",
            code=f"{prefix}_not_private",
        )
    try:
        return load_json_object(path)
    except ValueError as exc:
        kind = "unreadable" if isinstance(exc.__cause__, OSError) else "damaged"
        raise HostSetupError(f"{path} is {kind}", code=f"{prefix}_{kind}") from None
