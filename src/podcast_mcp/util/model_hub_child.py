"""Subprocess runner and watcher for Xet Hugging Face snapshot fetches."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.util import process
from podcast_mcp.util.asset_sources import DownloadProgress, OnProgress
from podcast_mcp.util.network_cause import closed_cause

_CHILD_KINDS = frozenset({"http", "network", "disk", "other"})

_NO_FALLBACK_KINDS = frozenset({"http", "disk"})
"""Child failures plain HTTP would only repeat (the hub said no, the disk is full). Only a
failure the child marks ``xet`` falls back; a plain network error never does, so an unreachable
hub is not waited on twice."""

_STDOUT_KEEP = 64 * 1024
_STDERR_TAIL = 2048
_STALE_SCRATCH_SEC = 3600.0
_SCRATCH_PREFIX = ".fetch-child-"


class HubChildError(RuntimeError):
    """The download child failed; ``kind`` and ``status`` say what the hub library raised there.

    ``kind`` is ``http`` (``status`` is the HTTP status), ``network``, ``disk`` (``errno`` is
    the OS error) or ``other`` (a bug, left unclassified). The bootstrap failure classifier maps
    it like the in-process hub exceptions. ``xet`` is true when the failing exception was
    an hf_xet failure; only those are retried over plain HTTP. ``cause``: see ``closed_cause``.
    """

    def __init__(
        self,
        kind: str,
        message: str,
        *,
        status: int | None = None,
        errno: int | None = None,
        error: str = "",
        xet: bool = False,
        cause: object = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind if kind in _CHILD_KINDS else "other"
        self.status = status
        self.errno = errno
        self.error = error
        self.xet = xet
        self.cause = closed_cause(cause) if self.kind == "network" else None


@dataclass(frozen=True)
class HubChildRequest:
    """Parameters passed to a pinned snapshot fetch child process."""

    repo: str
    revision: str
    allow_patterns: list[str]
    cache_dir: Path
    blobs_dir: Path
    force_download: bool
    partials_before: set[str]


@dataclass(frozen=True)
class HubChildHooks:
    """Caller-supplied seams so tests can monkeypatch ``model_manifest`` directly."""

    child_argv: Callable[[Path], list[str]]
    cache_bytes: Callable[[], int]
    watch_child: Callable[[process.Child | process.Popen[Any], int], Path | None]
    remove_partials: Callable[[Path, set[str]], None]
    logger: logging.Logger


class _StdoutTail:
    """Drain the child's stdout on a thread so a chatty child never blocks on a full pipe.

    Only the last ``_STDOUT_KEEP`` bytes are kept; the result is the last JSON line.
    """

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self._tail = b""
        self._thread = threading.Thread(target=self._drain, name="hf-child-stdout", daemon=True)
        if stream is not None:
            self._thread.start()

    def _drain(self) -> None:
        try:
            while chunk := self._stream.read(65536):
                self._tail = (self._tail + chunk)[-_STDOUT_KEEP:]
        except (OSError, ValueError):
            return

    def result(self) -> dict[str, Any] | None:
        """The child's one JSON line, or None when it left none."""
        if self._thread.is_alive():
            self._thread.join(timeout=5.0)
        lines = [ln for ln in self._tail.decode("utf-8", "replace").splitlines() if ln.strip()]
        try:
            result = json.loads(lines[-1]) if lines else None
        except ValueError:
            return None
        return result if isinstance(result, dict) else None


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _sweep_stale_scratch(cache_dir: Path) -> None:
    """Remove scratch files a killed parent left behind (best effort)."""
    cutoff = time.time() - _STALE_SCRATCH_SEC
    with contextlib.suppress(OSError):
        for entry in os.scandir(cache_dir):
            if entry.name.startswith(_SCRATCH_PREFIX):
                with contextlib.suppress(OSError):
                    if entry.stat().st_mtime < cutoff:
                        os.unlink(entry.path)


def _log_child_stderr(log_path: Path, logger: logging.Logger) -> None:
    """Log the last bytes of the child's stderr before the scratch log is removed."""
    try:
        with log_path.open("rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - _STDERR_TAIL))
            tail = handle.read().decode("utf-8", "replace").strip()
    except OSError:
        return
    if tail:
        logger.warning("download child stderr (tail): %s", tail)


def watch_hub_child(
    proc: process.Child | process.Popen[Any],
    *,
    grown_fn: Callable[[], int],
    total: int | None,
    on_progress: OnProgress | None,
    poll_sec: float,
) -> Path | None:
    """Wait for the fetch child, polling byte growth and forwarding cancellation."""
    stdout = _StdoutTail(proc.stdout)
    shown = 0
    try:
        while True:
            try:
                proc.wait(timeout=poll_sec)
                break
            except process.TimeoutExpired:
                pass
            # Every tick, grown or not, so a stalled transfer still honours Cancel.
            shown = max(shown, grown_fn())
            if on_progress is not None:
                on_progress(DownloadProgress(shown, total))
    except BaseException:
        process.kill_child(proc)
        with contextlib.suppress(OSError, process.SubprocessError):
            proc.wait(timeout=10)
        raise
    finally:
        if proc.stdin is not None:
            with contextlib.suppress(OSError, ValueError):
                proc.stdin.close()
    shown = max(shown, grown_fn())
    result = stdout.result()
    if proc.stdout is not None:
        with contextlib.suppress(OSError):
            proc.stdout.close()
    if result is not None and "path" in result:
        if not isinstance(result["path"], str) or not result["path"]:
            result = None
    elif result is not None and not ("kind" in result or "error" in result):
        result = None
    if result is None:
        return None
    if "path" in result:
        if on_progress is not None:
            on_progress(DownloadProgress(total if total is not None else shown, total))
        return Path(result["path"])
    kind = result.get("kind")
    raise HubChildError(
        kind if isinstance(kind, str) else "other",
        f"{result.get('error', 'error')}: {result.get('message', '')}",
        status=_int_or_none(result.get("status")),
        errno=_int_or_none(result.get("errno")),
        error=str(result.get("error", "")),
        xet=result.get("xet") is True,
        cause=result.get("cause"),
    )


def run_hub_child(
    request: HubChildRequest,
    hooks: HubChildHooks,
) -> tuple[Path | None, bool]:
    """Run ``hf_fetch_child`` with scratch spec/log cleanup and Xet fallback classification."""
    _sweep_stale_scratch(request.cache_dir)
    spec = {
        "repo": request.repo,
        "revision": request.revision,
        "allow_patterns": request.allow_patterns,
        "cache_dir": str(request.cache_dir),
        "force_download": request.force_download,
    }
    fd, spec_name = tempfile.mkstemp(prefix=_SCRATCH_PREFIX, suffix=".json", dir=request.cache_dir)
    spec_path = Path(spec_name)
    log_path = spec_path
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(spec, handle)
        log_fd, log_name = tempfile.mkstemp(
            prefix=_SCRATCH_PREFIX, suffix=".log", dir=request.cache_dir
        )
        log_path = Path(log_name)
        with os.fdopen(log_fd, "wb") as log:
            baseline = hooks.cache_bytes()
            try:
                with process.detached_children():
                    proc = process.popen(
                        hooks.child_argv(spec_path),
                        stdin=process.PIPE,
                        stdout=process.PIPE,
                        stderr=log,
                        start_new_session=True,
                    )
            except OSError as exc:
                hooks.logger.warning(
                    "download child could not start (%s); downloading in-process over plain HTTP",
                    exc,
                )
                return None, False
        path: Path | None = None
        try:
            path = hooks.watch_child(proc, baseline)
        except HubChildError as exc:
            _log_child_stderr(log_path, hooks.logger)
            if not exc.xet or exc.kind in _NO_FALLBACK_KINDS:
                raise
            hooks.logger.warning(
                "download child failed with a Xet error (%s); downloading in-process over plain HTTP",
                exc,
            )
            return None, True
        finally:
            if path is None:  # Cancel, failure or no result: the child is reaped by now
                hooks.remove_partials(request.blobs_dir, request.partials_before)
        if path is None:
            _log_child_stderr(log_path, hooks.logger)
            hooks.logger.warning(
                "download child left no result (exit code %s); downloading in-process over plain HTTP",
                proc.returncode,
            )
        return path, False
    finally:
        for scratch in (spec_path, log_path):
            with contextlib.suppress(OSError):
                scratch.unlink()
