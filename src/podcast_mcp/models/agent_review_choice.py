"""Keep the agent review choice of an episode saved before format 2.45.

Those formats read a missing ``meta.agent_review`` as ``required`` and never wrote that value,
so the key alone can't tell a chosen ``required`` from no choice. The edit journal can: it has
a row for every time the host used the setting. This reads the files and writes nothing, so it
answers the same until the first save writes the value into the project file.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

_SINCE_REVIEW = range(24, 45)
"""Minor versions of format 2 that had ``agent_review`` and left ``required`` out."""


def keep_chosen_review(data: dict[str, Any], workspace: Path) -> None:
    """Write ``required`` into *data*, the raw project document in *workspace*, if it was chosen.

    Where the evidence is there but can't be read, the choice counts as made: the episode
    keeps waiting for the host.
    """
    meta = data.get("meta")
    if not _left_required_out(data.get("version")) or not isinstance(meta, dict):
        return
    if "agent_review" not in meta and _chose(data, workspace):
        meta["agent_review"] = "required"


def _left_required_out(version: object) -> bool:
    if not isinstance(version, str):
        return False
    major, _, minor = version.partition(".")
    return major == "2" and minor in {str(number) for number in _SINCE_REVIEW}


def _chose(data: dict[str, Any], workspace: Path) -> bool:
    sync = data.get("document_sync")
    last = sync.get("last_command") if isinstance(sync, dict) else None
    if isinstance(last, dict) and last.get("type") == "SetAgentReview":
        return True
    journal = workspace / "artifacts" / "session" / "document.db"
    try:
        # A damaged journal is set aside under this name, and its rows with it.
        if any(journal.parent.glob(f"{journal.name}.damaged-*")):
            return True
        return journal.exists() and _has_a_review_row(journal)
    except (OSError, sqlite3.Error):
        return True


def _has_a_review_row(journal: Path) -> bool:
    """Any ``SetAgentReview`` row, whatever it set and whether or not it changed anything.

    The journal is opened here and not through its store, which replaces a damaged file.
    ``immutable`` leaves no ``-wal`` or ``-shm`` file beside a journal that is closed.
    """
    in_use = journal.with_name(f"{journal.name}-wal").exists()
    uri = f"{journal.resolve().as_uri()}?{'mode=ro' if in_use else 'immutable=1'}"
    with closing(sqlite3.connect(uri, uri=True, timeout=5)) as connection:
        query = "SELECT 1 FROM commands WHERE type = 'SetAgentReview' LIMIT 1"
        return connection.execute(query).fetchone() is not None
