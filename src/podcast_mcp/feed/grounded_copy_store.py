"""Durable store for pending and decided grounded show-note & clip-copy proposals (#4459).

Lives at ``artifacts/deliver/grounded_copy.json`` under ``grounded_copy_lock``
(``artifacts/deliver/.grounded_copy.lock``), written atomically. Read-only helpers never
create the file or directory when absent, and every ancestor from the workspace root is
checked against symlinks and containment before locking, reading, or writing.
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
from podcast_mcp.feed.grounded_copy_places import bullets_where_they_play
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import (
    grounded_copy_lock,
    grounded_copy_lock_path,
    workspace_artifacts_dir,
)

log = logging.getLogger(__name__)


def grounded_copy_path(workspace: Path) -> Path:
    """Path to the episode's grounded-copy proposals file."""
    return workspace_artifacts_dir(workspace.resolve()) / "deliver" / "grounded_copy.json"


def _validate_store_ancestry(workspace: Path) -> tuple[Path, Path]:
    """Fail closed if any store directory, lock, or JSON path is a symlink or escapes workspace."""
    root = workspace.resolve()
    artifacts = workspace_artifacts_dir(root)
    deliver = artifacts / "deliver"
    lock_file = grounded_copy_lock_path(root)
    store_file = deliver / "grounded_copy.json"
    for candidate in (artifacts, deliver, lock_file, store_file):
        if candidate.is_symlink():
            raise CodedValueError(
                "grounded copy store path cannot be a symlink",
                code="grounded_copy_unsafe_path",
            )
        if candidate.exists():
            resolved = candidate.resolve()
            if not resolved.is_relative_to(root):
                raise CodedValueError(
                    "grounded copy store path must remain inside the episode workspace",
                    code="grounded_copy_unsafe_path",
                )
    return root, store_file


def read_grounded_copy(workspace: Path) -> GroundedCopyDocument:
    """Read the episode's grounded-copy document, returning an empty one when absent."""
    _, path = _validate_store_ancestry(workspace)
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
    root, _ = _validate_store_ancestry(workspace)
    with grounded_copy_lock(root):
        _, path = _validate_store_ancestry(root)
        current = read_grounded_copy(root)
        updated = fn(current)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(
            path,
            updated.model_dump_json(indent=2) + "\n",
            creation_mode=0o644,
        )
        return updated


def read_accepted_show_note_entries(project: EpisodeProject) -> tuple[ShowNoteEntry, ...]:
    """The accepted show-note bullets in the order they play, for ``feed.inputs`` (best-effort).

    One whose passage was cut from the episode is left out, and is back when the cut is undone.
    """
    workspace = project.workspace_path()
    try:
        _, path = _validate_store_ancestry(workspace)
        if not path.is_file():
            return ()
        doc = read_grounded_copy(workspace)
    except CodedValueError:
        log.warning("Ignoring unsafe or unreadable grounded copy store in %s", workspace)
        return ()
    accepted = [
        b
        for b in bullets_where_they_play(
            project, (b for b in doc.show_notes if b.status == "accepted")
        )
        if not b.removed
    ]
    accepted.sort(key=lambda b: (b.at_sec, b.id))
    return tuple(ShowNoteEntry(at=b.at_sec, text=b.text, kind=b.kind) for b in accepted)


def read_accepted_clip_copy_by_clip_id(workspace: Path) -> dict[str, ClipCopyProposal]:
    """Return the latest accepted ``ClipCopyProposal`` per ``clip_id`` for clip exports."""
    try:
        _, path = _validate_store_ancestry(workspace)
        if not path.is_file():
            return {}
        doc = read_grounded_copy(workspace)
    except CodedValueError:
        log.warning("Ignoring unsafe or unreadable grounded copy store in %s", workspace)
        return {}
    by_clip: dict[str, ClipCopyProposal] = {}
    for item in doc.clip_copy:
        if item.status == "accepted":
            by_clip[item.clip_id] = item
    return by_clip
