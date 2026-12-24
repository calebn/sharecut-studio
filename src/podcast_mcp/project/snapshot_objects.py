"""History and saved snapshots by reference: read, migrate in memory, and publish.

A snapshot file names its transcript words by reference, like the project file. The one
reader here turns any snapshot file (stamped or from before 2.30) into a
``ProjectStateSnapshot`` holding the stored form and a reader for its blobs. Reading never
writes. A blob a migration had to build stays in memory until the snapshot is published,
blobs first, then the file that names them.

From 2.31 a snapshot file is one zlib stream of compact JSON; older files are the plain JSON.
This module is the only one that knows the encoding.
"""

from __future__ import annotations

import json
import re
import zlib
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from podcast_mcp.models.history import ProjectStateSnapshot
from podcast_mcp.models.project_format import (
    SUPPORTED_PROJECT_VERSION,
    migrate_snapshot,
)
from podcast_mcp.project.object_store import (
    MAX_OBJECT_BYTES,
    LayeredObjects,
    MemoryObjects,
    ObjectStore,
    inflate,
)
from podcast_mcp.project.transcript_objects import (
    StoredTranscripts,
    take_migrated_objects,
)
from podcast_mcp.util.atomic_file import atomic_write, read_bytes_shared

_JSON = TypeAdapter(dict[str, Any])
_PLAIN = re.compile(rb"\s*\{")
_COMPRESS_LEVEL = 6


def encode_snapshot(data: bytes) -> bytes:
    """The file bytes of a snapshot's JSON; ``ValueError`` when no reader would accept them."""
    if len(data) > MAX_OBJECT_BYTES:
        raise ValueError("history snapshot is too large to store")
    return zlib.compress(data, _COMPRESS_LEVEL)


def is_plain_snapshot(raw: bytes) -> bool:
    return _PLAIN.match(raw) is not None


def decode_snapshot(raw: bytes) -> bytes:
    """The JSON bytes of a snapshot file: one zlib stream, or plain JSON from 2.30 and older.

    ``ValueError`` when ``raw`` is neither.
    """
    if is_plain_snapshot(raw):
        return raw
    try:
        return inflate(raw, MAX_OBJECT_BYTES)
    except ValueError as exc:
        raise ValueError(f"history snapshot file {exc}") from exc


def decode_whole_snapshot(raw: bytes) -> bytes:
    """``decode_snapshot`` that also raises ``ValueError`` for a cut plain file."""
    data = decode_snapshot(raw)
    if is_plain_snapshot(raw):
        _JSON.validate_json(data)
    return data


def read_snapshot_document(path: Path) -> Any:
    """The JSON the snapshot file at ``path`` holds, as stored. ``OSError`` / ``ValueError``."""
    return json.loads(decode_snapshot(read_bytes_shared(path)))


def attach_workspace_objects(
    snap: ProjectStateSnapshot, workspace: Path, blobs: dict[str, bytes]
) -> ProjectStateSnapshot:
    """Give ``snap`` its blob reader: ``blobs`` in memory, layered over the workspace's folder."""
    snap.attach_objects(LayeredObjects(MemoryObjects(blobs), ObjectStore(workspace)), blobs)
    return snap


def snapshot_from_document(
    data: dict[str, Any], workspace: Path, name: str
) -> ProjectStateSnapshot:
    """The snapshot ``data`` (parsed from a snapshot file) holds, at the supported version."""
    if "timeline" not in data:
        raise ValueError(f"History snapshot {name} is not v2 format (missing timeline section).")
    migrate_snapshot(data)
    blobs = dict(take_migrated_objects(data).blobs)
    transcripts = data.get("transcripts")
    if isinstance(transcripts, dict) and transcripts:
        data["transcripts"] = StoredTranscripts.model_validate(transcripts).model_dump(mode="json")
    snap = ProjectStateSnapshot.model_validate(data)
    snap._json_normalized = True
    return attach_workspace_objects(snap, workspace, blobs)


def read_snapshot_file(path: Path, workspace: Path, name: str) -> ProjectStateSnapshot:
    """The snapshot file at ``path``. ``OSError`` / ``ValueError`` as ``read_history_snapshot``."""
    data = read_snapshot_document(path)
    if not isinstance(data, dict):
        raise ValueError(f"History snapshot {name} is not v2 format (missing timeline section).")
    return snapshot_from_document(data, workspace, name)


def snapshot_json_dict(snap: ProjectStateSnapshot) -> dict[str, Any]:
    """JSON-mode dict of ``snap``, ``version`` first; shares the dicts of a snapshot built in JSON."""
    if snap._json_normalized:
        data = {name: getattr(snap, name) for name in ProjectStateSnapshot.model_fields}
    else:
        data = snap.model_dump(mode="json", by_alias=True)
    data["version"] = SUPPORTED_PROJECT_VERSION
    return data


def snapshot_json_chunks(snap: ProjectStateSnapshot) -> tuple[bytes, ...]:
    """Compact UTF-8 JSON of ``snap``. Pure: it names the blobs and writes none."""
    return (_JSON.dump_json(snapshot_json_dict(snap), by_alias=True),)


def publish_snapshot(workspace: Path, path: Path, snap: ProjectStateSnapshot) -> None:
    """Write the blobs ``snap`` holds in memory, then the snapshot file that names them."""
    encoded = encode_snapshot(b"".join(snapshot_json_chunks(snap)))
    pending = snap.pending_blobs()
    if pending:
        ObjectStore(workspace).put_all(pending)
    atomic_write(path, lambda handle: handle.write(encoded), creation_mode=0o666)


def migrate_snapshot_file(path: Path, workspace: Path) -> None:
    """Rewrite one copied snapshot file to the supported version (the upgrade command only).

    A JSON file that is not a snapshot is left as copied.
    """
    data = read_snapshot_document(path)
    if (
        not isinstance(data, dict)
        or "timeline" not in data
        or data.get("version") == SUPPORTED_PROJECT_VERSION
    ):
        return
    publish_snapshot(workspace, path, snapshot_from_document(data, workspace, path.name))
