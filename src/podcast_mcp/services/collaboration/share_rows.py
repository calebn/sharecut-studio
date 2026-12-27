"""Read and write the rows of a project's ``shares.json``."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from podcast_mcp.util.atomic_file import read_text_shared
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.workspace_admission import WorkspaceBusyError

# Short, because a guest's request reads this on the event loop; the busy answer is retried.
_WAIT_SEC = 0.5
_SHARES_LOCK_NAME = "shares.json.lock"
_SIDECAR_LOCK_TIMEOUT_SEC = 5.0
_REGISTRY_ONLY_FIELDS = frozenset({"token", "project_workspace"})
SHARE_SIDECAR_CORRUPT_CODE = "share_sidecar_corrupt"


@contextmanager
def sidecar_lock(path: Path) -> Iterator[None]:
    """Serialize ``shares.json`` read-modify-write operations across threads and processes."""
    with hold_shared_file_lock(
        path.with_name(_SHARES_LOCK_NAME), timeout=_SIDECAR_LOCK_TIMEOUT_SEC
    ):
        yield


class ShareSidecarCorruptError(CodedValueError):
    """Raised when ``shares.json`` contains invalid or non-list JSON."""

    code = SHARE_SIDECAR_CORRUPT_CODE

    def __init__(
        self,
        message: str = (
            "shares.json is corrupt and cannot be read; inspect or repair it before"
            " listing or modifying shares."
        ),
    ) -> None:
        super().__init__(message)


def read_rows(path: Path) -> list[dict[str, Any]]:
    """The saved rows; none when there is no file yet.

    Raises :class:`WorkspaceBusyError` when an existing file refuses to open, and
    :class:`ShareSidecarCorruptError` when its contents are not valid UTF-8 JSON list rows.
    Taken for an empty list, either failure would drop every other link from the next save,
    show a room as ended while its links open, let an unsigned guest into a restricted link,
    and free media still in use.
    """
    try:
        raw = read_text_shared(path, wait_sec=_WAIT_SEC)
    except FileNotFoundError:
        return []
    except UnicodeDecodeError as exc:
        raise ShareSidecarCorruptError() from exc
    except OSError as exc:
        raise WorkspaceBusyError from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ShareSidecarCorruptError() from exc
    if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
        raise ShareSidecarCorruptError()
    return data


def save_rows(path: Path, rows: list[dict[str, Any]]) -> None:
    persisted = [{k: v for k, v in row.items() if k not in _REGISTRY_ONLY_FIELDS} for row in rows]
    write_json_atomic(path, persisted, ensure_ascii=False, creation_mode=0o666)
