"""Whether a folder of a workspace really is that folder, or a link to files elsewhere.

``history/``, ``history/snapshots``, ``history/saved`` and ``objects/`` can be symbolic
links. Another project (the source of a copy, or a copy of this one) may use the same
files, so nothing rewrites or deletes files in one of them unless ``owned_folder`` names it.
"""

from __future__ import annotations

from pathlib import Path

HISTORY_DIR = "history"
SNAPSHOTS_DIR = "history/snapshots"
SAVED_DIR = "history/saved"
HISTORY_FOLDERS = (HISTORY_DIR, SNAPSHOTS_DIR, SAVED_DIR)


def owned_folder(workspace: Path, name: str) -> Path | None:
    """The resolved ``workspace/name``, or ``None`` when a link below ``workspace`` moves it.

    The workspace itself may be reached through a link. A folder that does not exist yet is
    owned. A link that cannot be resolved (a loop) is not: some Python versions raise for it and some
    return the link itself.
    """
    try:
        expected = workspace.resolve() / name
        resolved = (workspace / name).resolve()
    except (OSError, RuntimeError):
        return None
    return None if resolved != expected or resolved.is_symlink() else resolved
