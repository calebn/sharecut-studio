"""Root command group: one choke point for CLI errors that would otherwise be an
unhandled-exception traceback (#488, #773).

Three families land here, all printed as ``Error: <message>`` on stderr with exit 1:

- a ``filelock.Timeout`` (``ProjectBusyError`` / ``RenderBusyError`` or a raw one) from a
  busy project/render lock (#488);
- a domain guard error — a ``CodedError`` refusal (``util/coded_error.py``: an unknown id,
  a missing file or project, ``TranscriptRefineRequiredError``, ``AlignAcceptRequiredError``,
  ...), printed with its ``(code <code>)``, or a plain ``ValueError`` / ``RuntimeError``, the
  base classes most other guard exceptions across ``services`` / ``edits`` use (#773, #1178);
- a full disk, a read-only folder or a disk error (``util/write_failure.py``), and a file or
  folder that is missing, in the way or not allowed. Any other ``OSError``, and a failed
  FFmpeg, may be a bug and keeps its traceback.

Set ``PODCAST_DEBUG=1`` to get the original traceback instead of the message — useful
for a real bug (``TypeError``, a bad unpack) that happens to subclass one of the two
caught base types, or to see exactly where a busy lock came from.

A few ``RuntimeError`` subclasses always pass through untouched, debug flag or not,
because nothing in this codebase raises them as a domain condition:

- ``typer.Exit`` / ``typer.Abort`` — typer's own control-flow signals for a command
  that already chose its exit code (e.g. ``bootstrap --component bogus`` -> 2, or a
  Click usage error -> 2);
- ``NotImplementedError`` / ``RecursionError`` — always a bug, never a guard.

While a Studio serves the project a command names, ``try_hand_off`` runs it there instead
(#1733, ``cli/handoff.py``): Studio is then the only writer, so no lock is contended.

A command with its own narrower ``try/except`` (``undo``, ``redo``, ``history restore`` for
move-advice text; ``transcript context set`` for a busy context lock) is also
unaffected — its except clause runs first and this group never sees the exception.
"""

from __future__ import annotations

import codecs
import errno
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

import typer
from filelock import Timeout
from typer.core import TyperGroup

from podcast_mcp import settings
from podcast_mcp.cli.handoff import try_hand_off
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.services.document_sync import HeldForHost
from podcast_mcp.util.coded_error import CodedError, describe_error
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.project_state import ProjectBusyError, busy_message
from podcast_mcp.util.write_failure import is_disk_full, is_not_writable, project_write_failed

_DEBUG_ENV_VAR = "PODCAST_DEBUG"
_DEBUG_HINT = f"(set {_DEBUG_ENV_VAR}=1 for the traceback)"

# Always a bug, never a domain condition: bypass the debug flag and always traceback.
# typer.Exit / typer.Abort are control-flow signals (see module docstring); both
# subclass RuntimeError in the installed typer version, so they must be excluded or
# every explicit exit code would collapse to 1. NotImplementedError / RecursionError
# also subclass RuntimeError, and nothing in src/podcast_mcp raises either as a guard.
_PASSTHROUGH: tuple[type[BaseException], ...] = (
    typer.Exit,
    typer.Abort,
    NotImplementedError,
    RecursionError,
)

_DOMAIN_ERRORS: tuple[type[BaseException], ...] = (CodedError, ValueError, RuntimeError)


_FILE_ERRORS: tuple[type[OSError], ...] = (
    FileNotFoundError,
    FileExistsError,
    IsADirectoryError,
    NotADirectoryError,
    PermissionError,
)

_DEBUG_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def _debug_enabled() -> bool:
    return settings.text(_DEBUG_ENV_VAR).lower() in _DEBUG_TRUE_VALUES


def _host_busy_message(exc: Timeout) -> str:
    if not isinstance(exc, ProjectBusyError):
        return busy_message(exc)
    details = [busy_message(exc) + "."]
    contention = exc.contention
    if contention is not None:
        details.append(f"Waited {contention.waited_seconds:.1f}s for the {exc.lock_name} lock.")
    if contention is not None and contention.holder_pid is not None:
        details.append(
            f"Kernel-observed holder PID {contention.holder_pid} at timeout; the holder may change."
        )
    else:
        details.append("Holder unknown; no PID is available.")
    details.append("Activity, lock hold duration, and remaining time are unknown.")
    details.append(
        "Wait for the other command or Studio job to finish, then retry the same command. "
        "If unsure, check Studio progress."
    )
    return " ".join(details)


def _is_project_write(path: Path) -> bool:
    """Whether a refused *path* is in a project folder, and was not only to be read."""
    if path.exists() and not os.access(path, os.R_OK):
        return False
    return any((folder / EPISODE_PROJECT_FILENAME).is_file() for folder in path.parents)


def _disk_message(exc: BaseException) -> str | None:
    """What stopped a read or a write, in plain words; ``None`` for what may be a bug."""
    if is_disk_full(exc) and not isinstance(exc, OSError):
        exc = OSError(errno.ENOSPC, "No space left on device")  # FFmpeg met it
    name = exc.filename if isinstance(exc, OSError) else None
    path = Path(name).absolute() if isinstance(name, str) else None
    # The advice on a read-only folder is about the project's. Elsewhere the error says more: the
    # path, or without one what was refused, such as a port.
    if not is_not_writable(exc) or (path and _is_project_write(path)):
        told = project_write_failed(exc, path.parent if path else Path.cwd())
        if told is not None:
            return describe_error(told)
    if not isinstance(exc, OSError) or not (isinstance(exc, _FILE_ERRORS) or path):
        return None
    said = exc.strerror or str(exc)
    return (f"{said}: {name}" if path else said) or None


def _write_utf8() -> None:
    """Make stdout and stderr take any text, also a pipe or file on Windows (cp1252).

    A name or an arrow that the encoding lacks would fail a command that has saved its change.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        encoding = getattr(stream, "encoding", None)
        if reconfigure is None or not encoding:
            continue
        if codecs.lookup(encoding).name != "utf-8" or getattr(stream, "errors", None) == "strict":
            reconfigure(encoding="utf-8", errors="backslashreplace")


class BusyErrorGroup(TyperGroup):
    """See module docstring: the CLI's one choke point for a busy lock or domain error."""

    def main(self, *args: Any, **kwargs: Any) -> Any:
        _write_utf8()
        return super().main(*args, **kwargs)

    def invoke(self, ctx: Any) -> Any:
        error_line: str
        try:
            handed_off = try_hand_off(self, ctx)
            if handed_off is not None:
                raise typer.Exit(handed_off)
            return super().invoke(ctx)
        except _PASSTHROUGH:
            raise
        except HeldForHost as held:
            typer.echo(f"Held for host review: {held} ({', '.join(held.envelope['proposal_ids'])})")
            raise typer.Exit(0) from None
        except Timeout as exc:
            if _debug_enabled():
                raise
            error_line = f"Error: {_host_busy_message(exc)} {_DEBUG_HINT}"
        except _DOMAIN_ERRORS as exc:
            if _debug_enabled():
                raise
            error_line = f"Error: {describe_error(exc)} {_DEBUG_HINT}"
        except (OSError, sqlite3.OperationalError, CalledProcessError) as exc:
            message = _disk_message(exc)
            if _debug_enabled() or message is None:
                raise
            error_line = f"Error: {message} {_DEBUG_HINT}"
        # Exit outside the except block so the caught traceback does not stay chained
        # onto typer.Exit(1) and pin stack locals (such as a WAL SyncStore handle).
        typer.echo(error_line, err=True)
        raise typer.Exit(1)
