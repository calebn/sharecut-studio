"""Read and write the rows of a project's ``shares.json``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from podcast_mcp.util.atomic_file import read_text_shared
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.workspace_admission import WorkspaceBusyError

# Short, because a guest's request reads this on the event loop; the busy answer is retried.
_WAIT_SEC = 0.5
_REGISTRY_ONLY_FIELDS = frozenset({"token", "project_workspace"})


def read_rows(path: Path) -> list[dict[str, Any]]:
    """The saved rows; none when there is no file yet.

    A file that is there but refuses to open raises the project's busy error. Taken for an
    empty list it would drop every other link from the next save, show a room as ended while
    its links open, let an unsigned guest into a restricted link, and free media still in use.
    """
    if not path.is_file():
        return []
    try:
        data = json.loads(read_text_shared(path, wait_sec=_WAIT_SEC))
    except json.JSONDecodeError:
        return []
    except OSError as exc:
        raise WorkspaceBusyError from exc
    return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []


def save_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    persisted = [{k: v for k, v in row.items() if k not in _REGISTRY_ONLY_FIELDS} for row in rows]
    write_json_atomic(path, persisted, ensure_ascii=False, creation_mode=0o666)
