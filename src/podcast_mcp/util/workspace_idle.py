"""Own an episode's folder for a short job, but only while nothing works in it (#6034)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from podcast_mcp.util import workspace_admission
from podcast_mcp.util.workspace_admission import WorkspaceRef


@contextmanager
def exclusive_if_idle(workspace: Path) -> Iterator[WorkspaceRef]:
    """Keep every other operation out of *workspace* for the block.

    It never waits: while anything works there, in this process or another, it raises
    ``WorkspaceBusyError`` at once. So two that each want the other's folder can't lock up. The
    block may use the project itself. Not for a thread that is in an operation already.
    """
    location = workspace_admission._location(workspace)
    with workspace_admission._exclusive_paths((location,), timeout=0) as connections:
        conn = connections[location]
        identity = workspace_admission._directory_identity(location)
        if identity is None:
            raise workspace_admission._not_found()
        current = workspace_admission._read_identity(conn)
        known = current is not None and current[0] == identity
        generation = current[1] if current is not None and known else uuid.uuid4().hex
        if not known:
            workspace_admission._set_identity(conn, identity, generation)
        ref = WorkspaceRef(location, generation)
        lease = workspace_admission._Lease(ref, conn, exclusive=True)
        with workspace_admission._install(lease):
            yield ref
        conn.commit()


@contextmanager
def exclusive_while_gone(workspace: Path) -> Iterator[None]:
    """The same for a folder that isn't there: no episode comes to or leaves *workspace* meanwhile.

    A move holds both of its places until all that belongs to the episode has followed.
    """
    location = workspace_admission._location(workspace)
    with workspace_admission._exclusive_paths((location,), timeout=0):
        yield


__all__ = ["exclusive_if_idle", "exclusive_while_gone"]
