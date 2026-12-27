from __future__ import annotations

import logging
import re
import tempfile
import threading
from collections.abc import Callable
from typing import IO

from podcast_mcp.engines.render_clock import spawn_or_too_long
from podcast_mcp.util.binaries import resolve_ffmpeg as resolve_ffmpeg
from podcast_mcp.util.binaries import resolve_ffmpeg_pair as resolve_ffmpeg_pair
from podcast_mcp.util.process import (
    DEVNULL,
    PIPE,
    CalledProcessError,
    TimeoutExpired,
    popen,
)
from podcast_mcp.util.process import run as run
from podcast_mcp.util.progress import CancelledProgress, raise_if_cancel_requested

# Bytes of ffmpeg stderr kept for a failed decode's error message.
PCM_STDERR_TAIL_BYTES = 2048
# Bytes of the log of a finished run. A camera's picture can fill the start of it with complaints.
_LOG_BYTES = 1 << 20
# Guest-safe input protocols (same whitelist as ``probe(untrusted=True)``).
_UNTRUSTED_PROTOCOLS = "file,crypto,data"
CANCEL_POLL_SEC = 0.1
log = logging.getLogger(__name__)
ENCODE_CANCELLED = "Encoding cancelled"

_PROGRESS_TIME_RE = re.compile(r"^out_time_(?:us|ms)=(\d+)$")  # both are microseconds


def _progress_seconds(line: str) -> float | None:
    m = _PROGRESS_TIME_RE.match(line.strip())
    return int(m.group(1)) / 1_000_000 if m else None


_ANSI_SGR_RE = re.compile(r"\x1b\[[0-9;]*m")


def _stderr_text(stderr: str | bytes | None) -> str:
    """ffmpeg stderr as text with ``\n`` line ends; undecodable tag bytes become U+FFFD."""
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", "replace")
    return _ANSI_SGR_RE.sub("", stderr or "").replace("\r\n", "\n").replace("\r", "\n")


def _run_cancellable(cmd: list[str], cancel_check: Callable[[], bool]) -> bytes:
    """Run ``cmd``; kill it and raise ``CancelledProgress`` once ``cancel_check()`` is true.

    Returns the start of what it wrote to stderr.

    A nonzero exit after a cancel was requested is the cancel too, not a failure: the
    child may have been stopped by the same interrupt (#1164).
    """
    with (
        tempfile.TemporaryFile() as err,
        spawn_or_too_long(popen, cmd, stdout=DEVNULL, stderr=err) as proc,
    ):
        try:
            while True:
                try:
                    rc = proc.wait(timeout=CANCEL_POLL_SEC)
                    break
                except TimeoutExpired:
                    raise_if_cancel_requested(cancel_check, ENCODE_CANCELLED)
        except BaseException:
            proc.kill()
            proc.wait()
            raise
        if rc != 0:
            raise_if_cancel_requested(cancel_check, ENCODE_CANCELLED)
            err.seek(0)
            raise CalledProcessError(rc, cmd, stderr=err.read())
        err.seek(0)
        return err.read(_LOG_BYTES)


def _capture_cancellable(argv: list[str], cancel_check: Callable[[], bool]) -> bytes:
    """Capture a desktop decode once; never publish the partial bytes of a cancelled child."""
    raise_if_cancel_requested(cancel_check)
    done = threading.Event()
    cancelled = threading.Event()
    with popen(argv, stdout=PIPE, stderr=PIPE) as proc:

        def watch() -> None:
            while not done.is_set():
                if proc.poll() is not None:
                    return
                if cancel_check():
                    try:
                        proc.kill()
                    except OSError:
                        if proc.poll() is None:
                            log.warning("could not stop speculative audio decode", exc_info=True)
                        return
                    cancelled.set()
                    return
                done.wait(CANCEL_POLL_SEC)

        watcher = threading.Thread(target=watch, name="speculative-decode-cancel")
        try:
            watcher.start()
            out, err = proc.communicate()
        except BaseException:
            done.set()
            proc.kill()
            proc.wait()
            raise
        finally:
            done.set()
            if watcher.ident is not None:
                watcher.join()
        if cancelled.is_set():
            raise CancelledProgress("Audio decode cancelled")
        if proc.returncode:
            raise CalledProcessError(proc.returncode, argv, output=out, stderr=err)
        return out


def _pcm_decode_error(code: int, timed_out: bool, timeout_sec: float, err: IO[bytes]) -> str:
    """``RuntimeError`` text for a failed PCM decode: exit code, watchdog, stderr tail."""
    msg = f"ffmpeg PCM decode failed (exit {code})"
    if timed_out:
        msg += f"; killed by the {timeout_sec:g} s watchdog"
    tail = _pcm_stderr_tail(err).decode("utf-8", "replace").strip()
    return f"{msg}: {tail}" if tail else msg


def _pcm_stderr_tail(err: IO[bytes]) -> bytes:
    """The last ``PCM_STDERR_TAIL_BYTES`` bytes of ffmpeg's stderr."""
    err.seek(0, 2)
    err.seek(max(0, err.tell() - PCM_STDERR_TAIL_BYTES))
    return err.read()
