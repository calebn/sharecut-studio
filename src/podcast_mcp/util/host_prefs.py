"""Shared cross-process locked persistence for host cache preferences (``prefs.yaml``)."""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

import yaml
from filelock import Timeout

from podcast_mcp.util.atomic_file import read_bytes_shared
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.batch_scope import frozen
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.file_locks import hold_shared_file_lock

_PREFS_LOCK_TIMEOUT_SEC = 10.0
_LOG = logging.getLogger(__name__)
_T = TypeVar("_T")
_PARSED_HOST_PREFS: BoundedCache[str, tuple[bytes, dict[str, Any]]] = BoundedCache(16)


def host_prefs_path() -> Path:
    """Return the host cache preferences file path (``<cache>/prefs.yaml``)."""
    from podcast_mcp.config.defaults import cache_dir

    return cache_dir() / "prefs.yaml"


def prefs_lock_path(path: Path) -> Path:
    """Return the sibling file-lock path for a preferences YAML file."""
    return path.with_suffix(".yaml.lock")


def _corrupt_prefs_error(path: Path) -> CodedValueError:
    return CodedValueError(
        f"Host preferences file {path} is corrupt or unreadable as a YAML mapping. "
        "Inspect or remove it before saving preferences.",
        code="host_prefs_corrupt",
    )


def read_host_prefs(path: Path) -> dict[str, Any]:
    """Read ``path`` strictly as a YAML mapping; fail closed on corrupt data.

    Returns ``{}`` when the file is absent or empty. Propagates ``OSError`` /
    ``PermissionError`` untouched, and raises ``CodedValueError(code="host_prefs_corrupt")``
    when the file is invalid UTF-8, invalid YAML, or not a YAML mapping — never
    modifying or truncating ``path``.
    """
    if not path.exists():
        return {}
    raw = read_bytes_shared(path)
    key = str(path)
    hit = _PARSED_HOST_PREFS.get(key)
    if hit is not None and hit[0] == raw:
        return copy.deepcopy(hit[1])
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _corrupt_prefs_error(path) from exc
    try:
        loaded = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, TypeError, IndexError, KeyError, AttributeError) as exc:
        raise _corrupt_prefs_error(path) from exc
    if loaded is None:
        parsed: dict[str, Any] = {}
    elif not isinstance(loaded, dict):
        raise _corrupt_prefs_error(path)
    else:
        parsed = {k: v for k, v in loaded.items() if isinstance(k, str)}
    _PARSED_HOST_PREFS.put(key, (raw, parsed))
    return copy.deepcopy(parsed)


def _read_host_prefs_best_effort_uncached(path: Path) -> dict[str, Any]:
    try:
        if not path.is_file():
            return {}
        with hold_shared_file_lock(prefs_lock_path(path), timeout=_PREFS_LOCK_TIMEOUT_SEC):
            return read_host_prefs(path)
    except (OSError, CodedValueError, Timeout) as exc:
        _LOG.warning("Ignoring unreadable host preferences at %s: %s", path, exc)
        return {}


def read_host_prefs_best_effort(path: Path) -> dict[str, Any]:
    """Read ``path`` under its lock, returning ``{}`` with a warning on read errors.

    Never creates parent directories or the lock file when ``path`` is absent, and
    never modifies or overwrites ``path`` when it is corrupt or unreadable.
    """
    return copy.deepcopy(
        frozen(
            ("host_prefs_best_effort", str(path)),
            lambda: _read_host_prefs_best_effort_uncached(path),
        )
    )


def mutate_host_prefs(
    path: Path,
    updater: Callable[[dict[str, Any]], _T],
    *,
    timeout: float = _PREFS_LOCK_TIMEOUT_SEC,
) -> tuple[dict[str, Any], _T]:
    """Run a cross-process locked read-modify-write on ``path``.

    Serializes writers across threads and OS processes via ``prefs.yaml.lock``,
    reads strictly via :func:`read_host_prefs` (failing closed on corrupt YAML
    or ``OSError`` without touching ``path``), invokes ``updater(prefs)``, and
    publishes the updated mapping atomically.
    """
    try:
        with hold_shared_file_lock(prefs_lock_path(path), timeout=timeout):
            prefs = read_host_prefs(path)
            result = updater(prefs)
            path.parent.mkdir(parents=True, exist_ok=True)
            text = yaml.safe_dump(prefs, sort_keys=True, allow_unicode=True)
            write_text_atomic(path, text, creation_mode=0o666)
            return prefs, result
    except Timeout as exc:
        raise CodedValueError(
            "Host preferences are currently being updated by another process. "
            "Try again in a moment.",
            code="host_prefs_busy",
        ) from exc
