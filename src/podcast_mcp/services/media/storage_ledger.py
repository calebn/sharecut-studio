"""The record of what a project's bucket holds: ``artifacts/storage/sync-ledger.json``."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject, workspace_artifacts_dir
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic

LEDGER_RELPATH = Path("storage") / "sync-ledger.json"
LEDGER_VERSION = 1


class SyncState(StrEnum):
    UPLOADING = "uploading"
    STORED = "stored"
    FAILED = "failed"


class LedgerRow(TypedDict):
    size_bytes: int | None
    sha256: str | None
    key: str | None
    profile: str
    state: str
    verified_at: str | None
    error: str | None
    bucket_id: str | None
    mtime_ns: int | None
    ctime_ns: int | None
    parts_md5: str | None
    upload_id: str | None


@dataclass(frozen=True)
class LedgerEntry:
    path: str
    size_bytes: int | None
    sha256: str | None
    key: str | None
    profile: str
    state: SyncState
    verified_at: str | None = None
    error: str | None = None
    bucket_id: str | None = None
    #: With the size, the file that ``sha256`` and ``parts_md5`` were read from. A tool that puts
    #: the mtime back after an edit can't put the ctime back.
    mtime_ns: int | None = None
    ctime_ns: int | None = None
    #: What the parts that are sent must add up to (``PartDigests``).
    parts_md5: str | None = None
    #: The unfinished upload in parts that ``key`` has in the bucket.
    upload_id: str | None = None

    def wire(self) -> LedgerRow:
        return {
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "key": self.key,
            "profile": self.profile,
            "state": self.state.value,
            "verified_at": self.verified_at,
            "error": self.error,
            "bucket_id": self.bucket_id,
            "mtime_ns": self.mtime_ns,
            "ctime_ns": self.ctime_ns,
            "parts_md5": self.parts_md5,
            "upload_id": self.upload_id,
        }


def ledger_path(project: EpisodeProject) -> Path:
    return workspace_artifacts_dir(project.workspace_path()) / LEDGER_RELPATH


def _entry_from_row(path: str, row: object) -> LedgerEntry | None:
    if not isinstance(row, Mapping):
        return None
    try:
        state = SyncState(str(row.get("state")))
    except ValueError:
        return None
    profile = row.get("profile")
    texts = ("sha256", "key", "verified_at", "error", "bucket_id", "parts_md5", "upload_id")
    numbers = ("size_bytes", "mtime_ns", "ctime_ns")
    if (
        not isinstance(profile, str)
        or any(not isinstance(row.get(name), int | None) for name in numbers)
        or any(not isinstance(row.get(name), str | None) for name in texts)
    ):
        return None
    return LedgerEntry(
        path=path,
        profile=profile,
        state=state,
        **{name: row.get(name) for name in (*numbers, *texts)},
    )


def read_ledger(path: Path) -> tuple[dict[str, LedgerEntry], list[str]]:
    """The ledger's entries, and a coded warning when the file cannot be used."""
    try:
        data = load_json_object(path)
    except ValueError:
        return {}, [
            "storage_sync_ledger_unreadable: the sync record could not be read, so every file "
            "is checked again. Nothing is uploaded twice."
        ]
    rows = (data or {}).get("entries")
    entries: dict[str, LedgerEntry] = {}
    for name, row in (rows if isinstance(rows, Mapping) else {}).items():
        entry = _entry_from_row(str(name), row)
        if entry is not None:
            entries[entry.path] = entry
    return entries, []


def write_ledger(path: Path, entries: Mapping[str, LedgerEntry]) -> None:
    write_json_atomic(
        path,
        {
            "version": LEDGER_VERSION,
            "entries": {name: entries[name].wire() for name in sorted(entries)},
        },
    )


def storage_in_ledger(project: EpisodeProject) -> ProjectStorage | None:
    """The storage of a project whose own setting is lost, when originals are only in the bucket.

    The next sync then records their copies in the project. With every original on this computer
    it is ``None``: nothing is missing, and nothing should be sent unasked.
    """
    entries, _ = read_ledger(ledger_path(project))
    used = {source.path for source in project.sources}
    used |= {track.media.path for track in project.tracks if track.media is not None}
    freed = [
        entry
        for entry in entries.values()
        if entry.state is SyncState.STORED
        and entry.path in used
        and not (project.workspace_path() / entry.path).exists()
    ]
    if not freed:
        return None
    newest = max(freed, key=lambda entry: entry.verified_at or "")
    return ProjectStorage(
        mode=ProjectStorageMode.HYBRID,
        target=StorageTarget.BYO,
        byo_profile=newest.profile,
    )


__all__ = [
    "LEDGER_RELPATH",
    "LedgerEntry",
    "LedgerRow",
    "SyncState",
    "ledger_path",
    "read_ledger",
    "storage_in_ledger",
    "write_ledger",
]
