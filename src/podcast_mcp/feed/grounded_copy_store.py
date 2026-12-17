"""Durable store for pending and decided grounded show-note & clip-copy proposals (#4459).

Lives at ``artifacts/deliver/grounded_copy.json`` under ``grounded_copy_lock``
(``artifacts/deliver/.grounded_copy.lock``), written atomically. Read-only helpers never
create the file or directory when absent.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path

from pydantic import ValidationError

from podcast_mcp.feed.grounded_copy import (
    ClipCopyProposal,
    GroundedCopyDocument,
    ShowNoteEntry,
)
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import grounded_copy_lock, workspace_artifacts_dir

log = logging.getLogger(__name__)


def grounded_copy_path(workspace: Path) -> Path:
    """Path to the episode's grounded-copy proposals file."""
    return workspace_artifacts_dir(workspace.resolve()) / "deliver" / "grounded_copy.json"


def _reject_symlink(path: Path) -> None:
    if path.is_symlink():
        raise CodedValueError(
            "grounded copy store path cannot be a symlink",
            code="grounded_copy_unsafe_path",
        )


def read_grounded_copy(workspace: Path) -> GroundedCopyDocument:
    """Read the episode's grounded-copy document, returning an empty one when absent."""
    path = grounded_copy_path(workspace)
    _reject_symlink(path)
    if not path.is_file():
        return GroundedCopyDocument()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return GroundedCopyDocument.model_validate(raw)
    except (OSError, ValueError, ValidationError) as exc:
        raise CodedValueError(
            f"grounded copy store is unreadable: {exc}",
            code="grounded_copy_corrupt",
        ) from exc


def mutate_grounded_copy(
    workspace: Path,
    fn: Callable[[GroundedCopyDocument], GroundedCopyDocument],
) -> GroundedCopyDocument:
    """Read-modify-write ``artifacts/deliver/grounded_copy.json`` atomically under its lock."""
    root = workspace.resolve()
    path = grounded_copy_path(root)
    with grounded_copy_lock(root):
        _reject_symlink(path.parent)
        _reject_symlink(path)
        current = read_grounded_copy(root)
        updated = fn(current)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(
            path,
            updated.model_dump_json(indent=2) + "\n",
            creation_mode=0o644,
        )
        return updated


def read_accepted_show_note_entries(workspace: Path) -> tuple[ShowNoteEntry, ...]:
    """Read accepted show-note bullets ordered by timestamp for ``feed.inputs`` (best-effort)."""
    path = grounded_copy_path(workspace)
    if path.is_symlink() or not path.is_file():
        return ()
    try:
        doc = read_grounded_copy(workspace)
    except CodedValueError:
        log.warning("Ignoring unreadable grounded copy store at %s", path)
        return ()
    accepted = [b for b in doc.show_notes if b.status == "accepted"]
    accepted.sort(key=lambda b: (b.at_sec, b.id))
    return tuple(ShowNoteEntry(at=b.at_sec, text=b.text, kind=b.kind) for b in accepted)


def read_accepted_clip_copy_by_clip_id(workspace: Path) -> dict[str, ClipCopyProposal]:
    """Return the latest accepted ``ClipCopyProposal`` per ``clip_id`` for clip exports."""
    path = grounded_copy_path(workspace)
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        doc = read_grounded_copy(workspace)
    except CodedValueError:
        log.warning("Ignoring unreadable grounded copy store at %s", path)
        return {}
    by_clip: dict[str, ClipCopyProposal] = {}
    for item in doc.clip_copy:
        if item.status == "accepted":
            by_clip[item.clip_id] = item
    return by_clip
