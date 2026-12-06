"""Client-file precondition guard (``expected_file`` → 409 ``client_outdated``)."""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, Field, StrictInt
from typing_extensions import TypedDict

from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.util.project_state import FileRevision

CLIENT_OUTDATED_CODE = "client_outdated"

# Largest integer JavaScript represents losslessly in IEEE-754 float64 (2^53 - 1).
_MAX_SAFE_JS_INT = (1 << 53) - 1

_MAX_RENDER_TRANSITIONS_PER_PROJECT = 32
_MAX_TRACKED_PROJECTS = 64

_StampKey = tuple[int, int]
_render_metadata_lock = threading.Lock()
_render_metadata_saves: OrderedDict[str, OrderedDict[_StampKey, _StampKey]] = OrderedDict()


class FileStampWire(TypedDict):
    """Wire shape of ``episode.sharecut``'s ``{mtime_ns, size}`` stamp."""

    mtime_ns: int
    size: int


class FileStampBody(BaseModel):
    """Client's last observed ``episode.sharecut`` file stamp (``{mtime_ns, size}``)."""

    model_config = {"extra": "forbid"}

    mtime_ns: StrictInt = Field(ge=0)
    size: StrictInt = Field(ge=0)


def expected_file_wire(stamp: FileStampBody | None) -> FileStampWire | None:
    """Convert a validated ``FileStampBody`` into the wire dict carried on ``DocumentCommand``."""
    return None if stamp is None else {"mtime_ns": stamp.mtime_ns, "size": stamp.size}


def same_file_stamp(
    expected: FileStampWire | Mapping[str, int],
    current: FileStampWire | Mapping[str, int],
) -> bool:
    """Compare wire ``{mtime_ns, size}`` stamps, tolerating JS float64 round-trip on ``mtime_ns``.

    Epoch ``mtime_ns`` (~1.8e18) exceeds ``Number.MAX_SAFE_INTEGER`` (2^53 - 1). A browser
    parses the JSON integer into an IEEE-754 float64 and serializes it back as the shortest
    decimal for ``float(mtime_ns)`` (``~256 ns`` step, the same precision
    ``gui/web/src/document/cursor.ts`` compares at). Accepting exact integer equality or the
    exact float64 round-trip lets browser and Python callers both match without false 409s.
    """
    if expected["size"] != current["size"]:
        return False
    exp_ns = expected["mtime_ns"]
    cur_ns = current["mtime_ns"]
    if exp_ns == cur_ns:
        return True
    if cur_ns <= _MAX_SAFE_JS_INT:
        return False
    cur_f = float(cur_ns)
    return exp_ns in (int(cur_f), int(Decimal(repr(cur_f))))


def _project_key(project_path: Path) -> str:
    return os.path.realpath(os.fspath(project_path))


def _revision_key(rev: FileRevision | None) -> _StampKey | None:
    if rev is None:
        return None
    _dev, _ino, size, mtime_ns = rev
    return (mtime_ns, size)


def note_render_metadata_save(
    project_path: Path,
    before: FileRevision | None,
    after: FileRevision | None,
) -> None:
    """Record a render-only metadata save ``before -> after`` for ``expected_file`` checks."""
    before_key = _revision_key(before)
    after_key = _revision_key(after)
    if before_key is None or after_key is None or before_key == after_key:
        return
    proj_key = _project_key(project_path)
    with _render_metadata_lock:
        transitions = _render_metadata_saves.get(proj_key)
        if transitions is None:
            transitions = OrderedDict()
            _render_metadata_saves[proj_key] = transitions
            while len(_render_metadata_saves) > _MAX_TRACKED_PROJECTS:
                _render_metadata_saves.popitem(last=False)
        else:
            _render_metadata_saves.move_to_end(proj_key)
        transitions[after_key] = before_key
        transitions.move_to_end(after_key)
        while len(transitions) > _MAX_RENDER_TRANSITIONS_PER_PROJECT:
            transitions.popitem(last=False)


def clear_render_metadata_saves() -> None:
    """Clear recorded render-only metadata save chains (for test isolation)."""
    with _render_metadata_lock:
        _render_metadata_saves.clear()


def _matches_render_ancestor(
    project_path: Path,
    expected_file: FileStampWire | Mapping[str, int],
    current_file: FileStampWire | Mapping[str, int],
) -> bool:
    """Return True if ``current_file`` descends from ``expected_file`` solely via render saves."""
    proj_key = _project_key(project_path)
    with _render_metadata_lock:
        transitions = _render_metadata_saves.get(proj_key)
        if not transitions:
            return False
        snapshot = dict(transitions)
    cursor: _StampKey | None = (current_file["mtime_ns"], current_file["size"])
    seen: set[_StampKey] = set()
    for _ in range(_MAX_RENDER_TRANSITIONS_PER_PROJECT):
        if cursor is None or cursor in seen:
            return False
        seen.add(cursor)
        prev = snapshot.get(cursor)
        if prev is None:
            return False
        ancestor_wire: FileStampWire = {"mtime_ns": prev[0], "size": prev[1]}
        if same_file_stamp(expected_file, ancestor_wire):
            return True
        cursor = prev
    return False


def check_expected_file(
    expected_file: FileStampWire | Mapping[str, int] | None,
    current_file: FileStampWire | Mapping[str, int] | None,
    *,
    project_path: Path | None = None,
) -> None:
    """Refuse with 409 ``client_outdated`` when ``expected_file`` does not match the file on disk."""
    if expected_file is None:
        return
    if current_file is None:
        raise DocumentConflictError(
            "The project changed on disk since your view loaded. Reload and try again.",
            code=CLIENT_OUTDATED_CODE,
        )
    if same_file_stamp(expected_file, current_file):
        return
    if project_path is not None and _matches_render_ancestor(
        project_path, expected_file, current_file
    ):
        return
    raise DocumentConflictError(
        "The project changed on disk since your view loaded. Reload and try again.",
        code=CLIENT_OUTDATED_CODE,
    )
