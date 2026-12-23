"""Bring-your-own bucket profiles: where a project's media can live besides this computer.

A profile is a name, an endpoint, a region and a bucket, kept in ``storage-profiles.json`` in the
host's config folder. Its access key is kept apart, in ``storage-profile-secrets.json`` (mode
0600) beside it, because this repo has no OS keychain helper and the other host secrets
(``relay-admin.yaml``, the relay lease) use the same private file. A project names a profile and
never holds a credential.
"""

from __future__ import annotations

import hashlib
import re
import stat
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp import settings
from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError, HostSetupError
from podcast_mcp.util.file_locks import hold_shared_file_lock

PROFILES_FILENAME = "storage-profiles.json"
SECRETS_FILENAME = "storage-profile-secrets.json"
HOLDS_FILENAME = "storage-release-holds.json"
_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
_FIELDS = ("endpoint_url", "region", "bucket")


class ByoProfileError(CodedValueError):
    code = "storage_profile_invalid"


@dataclass(frozen=True)
class BucketLocation:
    """Where a profile's objects are. The key is not part of it, so a new key keeps the copies."""

    endpoint_url: str
    region: str
    bucket: str

    @classmethod
    def of(cls, endpoint_url: str, region: str, bucket: str) -> BucketLocation:
        return cls(endpoint_url.strip().rstrip("/"), region.strip(), bucket.strip())

    def bucket_id(self) -> str:
        """A short name for the endpoint and bucket, for the sync ledger."""
        named = f"{self.endpoint_url}\n{self.bucket}".encode()
        return hashlib.sha256(named).hexdigest()[:16]


class ByoProfileWire(TypedDict):
    name: str
    endpoint_url: str
    region: str
    bucket: str


@dataclass(frozen=True)
class ByoProfile:
    """The part of a profile that is safe to show: no key."""

    name: str
    endpoint_url: str
    region: str
    bucket: str

    @property
    def location(self) -> BucketLocation:
        return BucketLocation.of(self.endpoint_url, self.region, self.bucket)

    def wire(self) -> ByoProfileWire:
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
        self._holds = base / HOLDS_FILENAME

    def _read(self, path: Path) -> Mapping[str, Any]:
        try:
            return load_json_object(path) or {}
        except ValueError as exc:
            raise ByoProfileError(
                f"{path.name} cannot be read. Fix or remove it, then try again.",
                code="storage_profiles_unreadable",
            ) from exc

    @property
    def secrets_path(self) -> Path:
        return self._secrets

    def secrets_problem(self) -> str | None:
        path = self._secrets
        if (
            path.is_file()
            and host_platform.current().is_posix
            and path.stat().st_mode & (stat.S_IRWXG | stat.S_IRWXO)
        ):
            return f"{path} is readable by other users. Run: chmod 600 {path}"
        return None

    def _read_secrets(self) -> Mapping[str, Any]:
        problem = self.secrets_problem()
        if problem is not None:
            raise HostSetupError(problem, code="storage_secrets_not_private")
        return self._read(self._secrets)

    def _restore(self, path: Path, before: Mapping[str, Any] | None, mode: int | None) -> None:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            write_json_atomic(path, dict(before), mode=mode)

    def _commit_pair(
        self,
        first: tuple[Path, Mapping[str, Any] | None, Mapping[str, Any], int | None],
        second: tuple[Path, Mapping[str, Any] | None, Mapping[str, Any], int | None],
    ) -> None:
        first_path, first_before, first_after, first_mode = first
        second_path, _, second_after, second_mode = second
        write_json_atomic(first_path, dict(first_after), mode=first_mode)
        try:
            write_json_atomic(second_path, dict(second_after), mode=second_mode)
        except BaseException:
            self._restore(first_path, first_before, first_mode)
            raise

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
        self,
        profile: ByoProfile,
        credentials: ByoCredentials,
        *,
        replace: bool = False,
        proven: Callable[[], bool] | None = None,
    ) -> None:
        """Save a profile. ``add_profile`` is the caller that can pass ``proven``.

        While originals are freed to this name, it may point somewhere else (or be saved again
        after the profiles file was lost) only when ``proven()``, asked under the lock, says the
        new place holds every one of them.
        """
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
        with self.locked():
            self._write_profile(profile, credentials, replace=replace, proven=proven)

    def _write_profile(
        self,
        profile: ByoProfile,
        credentials: ByoCredentials,
        *,
        replace: bool,
        proven: Callable[[], bool] | None,
    ) -> None:
        current = self.get(profile.name)
        if not replace and current is not None:
            raise ByoProfileError(
                f"A profile named {profile.name} already exists. Remove it first.",
                code="storage_profile_exists",
            )
        moved = current is None or current.location != profile.location
        if moved and self.holds(profile.name) and not (proven is not None and proven()):
            raise ByoProfileError(
                f"Some originals were freed from this computer and live only in the bucket of "
                f"profile {profile.name}, so it can point somewhere new only once they are all "
                "found there (podcast storage byo add checks that). Or bring them back first: "
                "podcast storage restore-local.",
                code="storage_profile_in_use",
            )
        secrets_before = self._read_secrets()
        rows_before = self._read(self._profiles)
        secrets = {
            **secrets_before,
            profile.name: {
                "access_key_id": credentials.access_key_id.strip(),
                "secret_access_key": credentials.secret_access_key.strip(),
            },
        }
        rows = {**rows_before, profile.name: {k: getattr(profile, k).strip() for k in _FIELDS}}
        self._commit_pair(
            (self._secrets, secrets_before if self._secrets.exists() else None, secrets, 0o600),
            (self._profiles, None, rows, None),
        )

    def remove(self, name: str) -> bool:
        with self.locked():
            return self._remove(name)

    def _remove(self, name: str) -> bool:
        rows = self._read(self._profiles)
        secrets = self._read_secrets()
        if name not in rows and name not in secrets:
            return False
        rows_after = {k: v for k, v in rows.items() if k != name}
        secrets_after = {k: v for k, v in secrets.items() if k != name}
        self._commit_pair(
            (self._profiles, rows if self._profiles.exists() else None, rows_after, None),
            (self._secrets, None, secrets_after, 0o600),
        )
        return True

    def holds(self, profile: str) -> tuple[str, ...]:
        """Project files that have originals freed to this profile's bucket. Paths only, no secrets."""
        rows = self._read(self._holds).get(profile)
        return tuple(p for p in rows if isinstance(p, str)) if isinstance(rows, list) else ()

    def hold(
        self,
        profile: str,
        project_path: str,
        *,
        location: BucketLocation,
        record: Callable[[], None] = lambda: None,
    ) -> None:
        """Add the hold, then run ``record``, both under the lock so no unhold or remove slips between.

        Refuses when the profile is gone or no longer points at ``location``, the bucket the
        caller verified its copy in.
        """
        with self.locked():
            current = self.get(profile)
            if current is None or current.location != location:
                raise ByoProfileError(
                    f"The storage profile {profile} changed while its copy was being checked.",
                    code="storage_profile_changed",
                )
            self._change_holds(profile, lambda paths: (*paths, project_path))
            record()

    def unhold(
        self, profile: str, project_path: str, *, unless: Callable[[], bool] = lambda: False
    ) -> bool:
        """Drop the hold unless ``unless()`` says the project still needs it.

        ``unless`` runs under the lock, so it reads the project's state at the moment of the
        decision. Returns whether the hold was dropped.
        """
        with self.locked():
            if unless():
                return False
            self._change_holds(profile, lambda paths: tuple(p for p in paths if p != project_path))
            return True

    def rebase_holds(self, old_dir: Path, new_dir: Path) -> None:
        """Point the holds of projects under ``old_dir`` at ``new_dir``, after a folder move."""

        def moved(path: str) -> str:
            held = Path(path)
            if not held.is_relative_to(old_dir):
                return path
            return str(new_dir / held.relative_to(old_dir))

        if not self._holds.is_file():
            return
        with self.locked():
            for profile in self._read(self._holds):
                if any(moved(path) != path for path in self.holds(profile)):
                    self._change_holds(profile, lambda paths: tuple(map(moved, paths)))

    def locked(self) -> AbstractContextManager[object]:
        """The one lock for profiles, secrets and holds. Re-entrant per thread."""
        return hold_shared_file_lock(self._holds.with_name(HOLDS_FILENAME + ".lock"), timeout=10)

    def _change_holds(
        self, profile: str, change: Callable[[tuple[str, ...]], tuple[str, ...]]
    ) -> None:
        with self.locked():
            rows = dict(self._read(self._holds))
            paths = sorted(set(change(self.holds(profile))))
            if paths:
                rows[profile] = paths
            else:
                rows.pop(profile, None)
            write_json_atomic(self._holds, rows)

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
    "BucketLocation",
    "ByoCredentials",
    "ByoProfile",
    "ByoProfileError",
    "ByoProfileStore",
]
