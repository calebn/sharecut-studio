"""Open ``artifacts/session/document.db``, and start a new one where the file is damaged.

A sync app or a power cut can leave half a file. The episode is in the project file, so nothing
in the journal is needed to open or edit it: the damaged file is kept beside the new one.
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from podcast_mcp.models import load_project
from podcast_mcp.project.io import resolve_project_path
from podcast_mcp.services.session_sync import (
    SyncStore,
    cached_sync_store,
    cached_sync_store_if_exists,
)
from podcast_mcp.util.workspace_admission import WorkspaceRef
from podcast_mcp.util.write_failure import ProjectWriteFailedError, project_write_failed

log = logging.getLogger(__name__)

_SET_ASIDE = threading.Lock()
#: More rows than edits that a session makes without saving the project.
_ROOM = 1000


def open_journal(db_path: Path, workspace_ref: WorkspaceRef | Path | None = None) -> SyncStore:
    """The cached journal at *db_path*, made if there is none."""
    try:
        return cached_sync_store(db_path, workspace_ref=workspace_ref, verify=True)
    except sqlite3.DatabaseError as exc:
        _replace_damaged(db_path, exc, workspace_ref)
    return cached_sync_store(db_path, workspace_ref=workspace_ref, verify=True)


def open_existing_journal(
    db_path: Path, workspace_ref: WorkspaceRef | Path | None = None
) -> SyncStore | None:
    """The cached journal at *db_path*, never made where there is none."""
    try:
        return cached_sync_store_if_exists(db_path, workspace_ref=workspace_ref, verify=True)
    except sqlite3.DatabaseError as exc:
        _replace_damaged(db_path, exc, workspace_ref)
    return cached_sync_store_if_exists(db_path, workspace_ref=workspace_ref, verify=True)


def _replace_damaged(
    db_path: Path, exc: sqlite3.DatabaseError, workspace_ref: WorkspaceRef | Path | None
) -> None:
    if isinstance(exc, sqlite3.OperationalError):
        raise exc  # busy, or a disk that can't be read
    with _SET_ASIDE:
        try:
            if cached_sync_store_if_exists(db_path, workspace_ref=workspace_ref, verify=True):
                return  # another thread replaced it meanwhile
        except sqlite3.OperationalError:
            raise
        except sqlite3.DatabaseError:
            pass
        kept = f"{db_path.name}.damaged-{datetime.now():%Y%m%d-%H%M%S}"
        for suffix in ("-wal", "-shm", ""):
            part = db_path.with_name(db_path.name + suffix)
            if part.exists():
                os.replace(part, db_path.with_name(kept + suffix))
        log.warning("The edit journal of %s was damaged; kept it as %s", db_path.parent, kept)
        _go_on(cached_sync_store(db_path, workspace_ref=workspace_ref, verify=True))


def _go_on(store: SyncStore) -> None:
    """Number the new journal above the damaged one, and give it the last edit that was saved.

    An open page ignores an edit whose number it is past. A few rows never save the project, so
    some room is left for them. The last edit is there for a page that never got its answer and
    sends it again.
    """
    from podcast_mcp.services.document_sync.service import journal_saved_command

    base = 0
    with suppress(OSError, ValueError):
        project = load_project(resolve_project_path(store.db_path.parents[2]))
        if (saved := project.document_sync.last_command) is not None:
            base = saved.base_server_seq
            store.start_after(base, {"server_seq": base})
            journal_saved_command(store, project)
    store.start_after(base + _ROOM, {"server_seq": base + _ROOM})


def write_failure_of(
    exc: BaseException, project_path: Path, command_id: str
) -> ProjectWriteFailedError | None:
    """``project_write_failed``, which says so where the project has the command all the same.

    The project file is written before the journal, so a disk can fill up in between.
    """
    failure = project_write_failed(exc, project_path.parent)
    if failure is None:
        return None
    try:
        saved = load_project(project_path).document_sync.last_command
    except (OSError, ValueError):
        return failure
    return failure if saved is None or saved.command_id != command_id else failure.after_the_save()
