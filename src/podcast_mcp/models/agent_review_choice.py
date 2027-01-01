"""Keep the agent review choice of an episode saved before format 2.45.

Those formats read a missing ``meta.agent_review`` as ``required`` and never wrote that value,
so the key alone can't tell a chosen ``required`` from no choice. The edit journal can: it has
a row for every time the host used the setting. This reads the files and writes nothing, so it
answers the same until the first save writes the value into the project file.

A project file that is restored from History has no choice in it, so it gets one here too.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

from podcast_mcp.models.agent_policy import AgentReview
from podcast_mcp.util.file_locks import STANDS_IN_FOR_A_LINK
from podcast_mcp.util.sqlite_open import open_untouched_sqlite

_REQUIRED_TEXT = re.compile(rb'"agent_review"\s*:\s*"required"')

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


def review_to_restore(damaged: bytes, workspace: Path) -> AgentReview:
    """The choice for a project file that is restored from History, which holds none.

    *damaged* is the file that could not be read, and only a ``required`` in it is believed.
    Else the last ``SetAgentReview`` row of the journal says. Where that can't be known, the
    episode waits for the host.
    """
    if _REQUIRED_TEXT.search(damaged):
        return "required"
    journal = _journal(workspace)
    try:
        if _has_entry(journal):
            with closing(open_untouched_sqlite(journal)) as connection:
                row = connection.execute(
                    "SELECT payload FROM commands WHERE type = 'SetAgentReview' "
                    "ORDER BY server_seq DESC LIMIT 1"
                ).fetchone()
            if row is not None:
                chosen = json.loads(row[0])["result"]["agent_review"]
                return "off" if chosen == "off" else "required"
        return "required" if _journal_unplugged(workspace) or _set_aside(journal) else "off"
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
        return "required"


def _journal(workspace: Path) -> Path:
    from podcast_mcp.models.episode import workspace_artifacts_dir

    return workspace_artifacts_dir(workspace) / "session" / "document.db"


def _journal_unplugged(workspace: Path) -> bool:
    """Whether the journal is somewhere else: ``artifacts`` links to a folder that is not there,
    or to one that a lock made in its place."""
    artifacts = _journal(workspace).parent.parent
    if not artifacts.is_symlink():
        return False
    return not artifacts.exists() or _has_entry(artifacts / STANDS_IN_FOR_A_LINK)


def _has_entry(path: Path) -> bool:
    """Unlike Path.exists(), propagate access errors so review stays on."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _set_aside(journal: Path) -> bool:
    """A damaged journal may hold the only record of the choice. Glob hides access errors."""
    try:
        return any(p.name.startswith(f"{journal.name}.damaged-") for p in journal.parent.iterdir())
    except FileNotFoundError:
        return _has_entry(journal.parent)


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
    journal = _journal(workspace)
    try:
        if _journal_unplugged(workspace) or _set_aside(journal):
            return True
        return _has_entry(journal) and _has_a_review_row(journal)
    except (OSError, sqlite3.Error):
        return True


def _has_a_review_row(journal: Path) -> bool:
    """Any ``SetAgentReview`` row, whatever it set and whether or not it changed anything.

    The journal is not opened through its store, which replaces a damaged file.
    """
    with closing(open_untouched_sqlite(journal)) as connection:
        query = "SELECT 1 FROM commands WHERE type = 'SetAgentReview' LIMIT 1"
        return connection.execute(query).fetchone() is not None
