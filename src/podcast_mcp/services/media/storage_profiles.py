"""Bring-your-own bucket profiles: where a project's media can live besides this computer.

A profile is a name, an endpoint, a region and a bucket, kept in ``storage-profiles.json`` in the
host's config folder. Its access key is kept apart, in ``storage-profile-secrets.json`` (mode
0600) beside it, because this repo has no OS keychain helper and the other host secrets
(``relay-admin.yaml``, the relay lease) use the same private file. A project names a profile and
never holds a credential.
"""

from __future__ import annotations

import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from podcast_mcp import settings
from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError, HostSetupError

PROFILES_FILENAME = "storage-profiles.json"
SECRETS_FILENAME = "storage-profile-secrets.json"
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_FIELDS = ("endpoint_url", "region", "bucket")


class ByoProfileError(CodedValueError):
    code = "storage_profile_invalid"


@dataclass(frozen=True)
class ByoProfile:
    """The part of a profile that is safe to show: no key."""

    name: str
    endpoint_url: str
    region: str
    bucket: str

    def wire(self) -> dict[str, str]:
        return {
            "name": self.name,
            "endpoint_url": self.endpoint_url,
            "region": self.region,
            "bucket": self.bucket,
        }


@dataclass(frozen=True)
class ByoCredentials:
    access_key_id: str
    secret_access_key: str = field(repr=False)


class ByoProfileStore:
    def __init__(self, root: Path | None = None) -> None:
        base = root or settings.config_dir()
        self._profiles = base / PROFILES_FILENAME
        self._secrets = base / SECRETS_FILENAME

    def _read(self, path: Path) -> dict[str, Any]:
        try:
            return load_json_object(path) or {}
        except ValueError as exc:
            raise ByoProfileError(
                f"{path.name} cannot be read. Fix or remove it, then try again.",
                code="storage_profiles_unreadable",
            ) from exc

    def _read_secrets(self) -> dict[str, Any]:
        path = self._secrets
        if (
            path.is_file()
            and host_platform.current().is_posix
            and path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO)
        ):
            raise HostSetupError(
                f"{path} is readable by other users. Run: chmod 600 {path}",
                code="storage_secrets_not_private",
            )
        return self._read(path)

    def list(self) -> list[ByoProfile]:
        rows = self._read(self._profiles)
        out: list[ByoProfile] = []
        for name in sorted(rows):
            row = rows[name]
            if isinstance(row, Mapping) and all(isinstance(row.get(k), str) for k in _FIELDS):
                out.append(ByoProfile(name, row["endpoint_url"], row["region"], row["bucket"]))
        return out

    def get(self, name: str) -> ByoProfile | None:
        return next((p for p in self.list() if p.name == name), None)

    def has_credentials(self, name: str) -> bool:
        row = self._read_secrets().get(name)
        return isinstance(row, Mapping) and bool(
            row.get("access_key_id") and row.get("secret_access_key")
        )

    def add(
        self, profile: ByoProfile, credentials: ByoCredentials, *, replace: bool = False
    ) -> None:
        if not _NAME.fullmatch(profile.name):
            raise ByoProfileError(
                "A profile name uses lowercase letters, digits, - and _, and starts with a "
                "letter or digit (at most 64 characters)."
            )
        for key in _FIELDS:
            if not getattr(profile, key).strip():
                raise ByoProfileError(f"A profile needs {key.replace('_', ' ')}.")
        if not (credentials.access_key_id.strip() and credentials.secret_access_key.strip()):
            raise ByoProfileError("A profile needs an access key id and a secret access key.")
        if not replace and self.get(profile.name) is not None:
            raise ByoProfileError(
                f"A profile named {profile.name} already exists. Remove it first.",
                code="storage_profile_exists",
            )
        secrets = self._read_secrets()
        secrets[profile.name] = {
            "access_key_id": credentials.access_key_id.strip(),
            "secret_access_key": credentials.secret_access_key.strip(),
        }
        write_json_atomic(self._secrets, secrets, mode=0o600)
        rows = self._read(self._profiles)
        rows[profile.name] = {k: getattr(profile, k).strip() for k in _FIELDS}
        write_json_atomic(self._profiles, rows)

    def remove(self, name: str) -> bool:
        rows = self._read(self._profiles)
        secrets = self._read_secrets()
        if name not in rows and name not in secrets:
            return False
        rows.pop(name, None)
        secrets.pop(name, None)
        write_json_atomic(self._profiles, rows)
        write_json_atomic(self._secrets, secrets, mode=0o600)
        return True

    def object_store_config(self, name: str) -> ObjectStoreConfig | None:
        profile = self.get(name)
        row = self._read_secrets().get(name)
        if profile is None or not isinstance(row, Mapping):
            return None
        key_id = str(row.get("access_key_id") or "")
        secret = str(row.get("secret_access_key") or "")
        if not (key_id and secret):
            return None
        return ObjectStoreConfig(
            endpoint_url=profile.endpoint_url,
            region=profile.region,
            bucket=profile.bucket,
            access_key_id=key_id,
            secret_access_key=secret,
        )


__all__ = [
    "PROFILES_FILENAME",
    "SECRETS_FILENAME",
    "ByoCredentials",
    "ByoProfile",
    "ByoProfileError",
    "ByoProfileStore",
]
