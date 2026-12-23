"""Run de-bleed blocks in child processes (#6590), and be that child.

The calling thread reads the blocks, waits, and hands results back in block order. Each child
has one thread that only moves bytes over its two pipes. At most ``workers + 1`` blocks are in
flight, so memory does not grow with the episode.

``python -P -m podcast_mcp.engines.debleed_workers`` is the child. It says ``"ready"`` on
stdout, reads a ``HybridBlockContext`` and then one block at a time from stdin, answers each
with ``("ok", result)`` or ``("error", traceback text)``, and exits as soon as its input ends,
even mid-block. A block that a child cannot give back is computed by the calling thread.
"""

from __future__ import annotations

import contextlib
import logging
import os
import pickle
import queue
import sys
import tempfile
import threading
import traceback
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future, wait
from contextlib import contextmanager
from functools import partial
from typing import IO, TYPE_CHECKING, Any, cast

from podcast_mcp import settings
from podcast_mcp.util import host_platform, process
from podcast_mcp.util.hardware import available_ram_bytes, cpu_budget
from podcast_mcp.util.parallel import SPARE_RAM_FRACTION

if TYPE_CHECKING:
    from podcast_mcp.engines.debleed_envelope import Block
    from podcast_mcp.engines.debleed_hybrid import (
        BlockRunner,
        HybridBlockContext,
        HybridDebleedResult,
    )

MAX_WORKERS = 4
_CHILD_BASE_BYTES = 256 << 20
_BYTES_PER_SAMPLE = 600
_BYTES_PER_TRACK_SAMPLE = 35
_START_SEC = 60.0
_ONE_THREAD_EACH = (
    "OPENBLAS_NUM_THREADS",
    "OMP_NUM_THREADS",
    "MKL_NUM_THREADS",
    "VECLIB_MAXIMUM_THREADS",
)
_POLL_SEC = 0.25
_REAP_SEC = 10.0
_LOG_TAIL_BYTES = 2000

_ENGINE = "podcast_mcp.engines."
_WIRE_GLOBALS = {
    "numpy": {"dtype", "ndarray"},
    "numpy._core.numeric": {"_frombuffer"},
    "numpy._core.multiarray": {"_reconstruct", "scalar"},
    "numpy.core.numeric": {"_frombuffer"},
    "numpy.core.multiarray": {"_reconstruct", "scalar"},
    _ENGINE + "debleed_doubletalk": {"DoubleTalkConfig"},
    _ENGINE + "debleed_envelope": {"PairBleedCoupling"},
    _ENGINE + "debleed_expander": {"LagExpanderConfig"},
    _ENGINE + "debleed_hybrid": {
        "HybridBlockContext",
        "HybridDebleedConfig",
        "HybridDebleedResult",
    },
    _ENGINE + "debleed_similarity": {"PairDirectionAssessment"},
    _ENGINE + "debleed_spectral": {"SpectralDebleedConfig", "SpectralPairReport"},
    _ENGINE + "level_profile": {"LevelProfile"},
}
_PIPE_ERRORS = (OSError, EOFError, pickle.UnpicklingError)

_log = logging.getLogger(__name__)


class _AllowlistUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str) -> Any:
        if name not in _WIRE_GLOBALS.get(module, ()):
            raise pickle.UnpicklingError(f"{module}.{name} is not a de-bleed wire type")
        return super().find_class(module, name)


def _send(stream: IO[bytes], message: object) -> None:
    pickle.dump(message, stream, protocol=5)
    stream.flush()


def _receive(stream: IO[bytes]) -> Any:
    return _AllowlistUnpickler(stream).load()


def debleed_worker_count(n_blocks: int, block_samples: int, n_tracks: int) -> int:
    """Child processes worth starting for ``n_blocks``; 1 means run them in this process."""
    if not host_platform.current().can_spawn_processes:
        return 1
    free = available_ram_bytes()
    if free is None:
        return 1
    per_child = _CHILD_BASE_BYTES + block_samples * (
        _BYTES_PER_SAMPLE + _BYTES_PER_TRACK_SAMPLE * n_tracks
    )
    by_memory = int(free * SPARE_RAM_FRACTION) // per_child
    return max(1, min(MAX_WORKERS, cpu_budget(), n_blocks, by_memory))


@contextmanager
def _stderr_file() -> Iterator[IO[bytes]]:
    with tempfile.TemporaryFile() as log:
        yield log


class _Child:
    def __init__(self, log: IO[bytes]) -> None:
        env = {**settings.environ(), **dict.fromkeys(_ONE_THREAD_EACH, "1")}
        self._log = log
        with process.detached_children():
            self._proc = process.popen(
                [sys.executable, "-P", "-m", "podcast_mcp.engines.debleed_workers"],
                stdin=process.PIPE,
                stdout=process.PIPE,
                stderr=log,
                start_new_session=True,
                env=env,
            )
        self._stdin = cast("IO[bytes]", self._proc.stdin)
        self._stdout = cast("IO[bytes]", self._proc.stdout)
        self.pid = self._proc.pid
        self._has_context = False

    def exchange(self, ctx: HybridBlockContext, block: Block) -> tuple[str, Any]:
        if not self._has_context:
            self._await_ready()
            _send(self._stdin, ctx)
            self._has_context = True
        _send(self._stdin, block)
        return _receive(self._stdout)

    def _await_ready(self) -> None:
        """Wait for the child to start, and kill one that has not after ``_START_SEC``."""
        stalled = threading.Timer(_START_SEC, self.kill)
        stalled.daemon = True
        stalled.start()
        try:
            _receive(self._stdout)
        finally:
            stalled.cancel()

    def stderr_tail(self) -> str:
        self._log.seek(max(0, self._log.seek(0, os.SEEK_END) - _LOG_TAIL_BYTES))
        return self._log.read().decode("utf-8", "replace").strip()

    def kill(self) -> None:
        process.kill_child(self._proc)

    def wait(self) -> None:
        with contextlib.suppress(OSError, process.SubprocessError):
            self._proc.wait(timeout=_REAP_SEC)

    def close(self) -> None:
        for stream in (self._stdin, self._stdout):
            with contextlib.suppress(OSError):
                stream.close()


_Reply = tuple[str, Any] | None


class _Children:
    """The children and one daemon thread for each, so that no exit waits on a pipe."""

    def __init__(self) -> None:
        self._all: list[_Child] = []
        self._logs = contextlib.ExitStack()
        self._work: queue.SimpleQueue[tuple[Future[_Reply], HybridBlockContext, Block] | None] = (
            queue.SimpleQueue()
        )
        self._alive = 0
        self._lock = threading.Lock()
        self._closing = False
        self._threads: list[threading.Thread] = []

    def start_any(self, workers: int) -> bool:
        try:
            for _ in range(workers):
                self._all.append(_Child(self._logs.enter_context(_stderr_file())))
        except OSError as exc:
            _log.warning("a de-bleed worker could not start: %s", exc)
        self._alive = len(self._all)
        for child in self._all:
            thread = threading.Thread(
                target=self._serve, args=(child,), name="debleed-pipe", daemon=True
            )
            thread.start()
            self._threads.append(thread)
        return bool(self._all)

    def submit(self, ctx: HybridBlockContext, block: Block) -> Future[_Reply]:
        future: Future[_Reply] = Future()
        self._work.put((future, ctx, block))
        return future

    def _serve(self, child: _Child) -> None:
        """Move blocks through ``child``. The last thread left without one answers None."""
        usable = True
        while (job := self._work.get()) is not None:
            future, ctx, block = job
            reply: _Reply = None
            if usable:
                try:
                    reply = child.exchange(ctx, block)
                # Broad: an escape would end this thread and leave its future unresolved.
                except Exception as exc:
                    usable = False
                    last = self._drop(child)
                    if not self._closing:
                        _log.warning(
                            "de-bleed worker %s died (%r); its block runs here instead. stderr: %s",
                            child.pid,
                            exc,
                            child.stderr_tail(),
                            exc_info=True,
                        )
                    if not last:
                        future.set_result(None)
                        return
            future.set_result(reply)

    def _drop(self, child: _Child) -> bool:
        """Kill a failed child; True when it was the last one."""
        child.kill()
        with self._lock:
            self._alive -= 1
            return self._alive == 0

    def close(self) -> None:
        self._closing = True
        for child in self._all:
            child.kill()
        for child in self._all:
            child.wait()
        for _ in self._threads:
            self._work.put(None)
        for thread in self._threads:
            thread.join(_REAP_SEC)
        for child in self._all:
            child.close()
        self._logs.close()


def _pooled_blocks(
    children: _Children,
    workers: int,
    poll: Callable[[], None],
    ctx: HybridBlockContext,
    blocks: Iterator[Block],
) -> Iterator[HybridDebleedResult]:
    from podcast_mcp.engines.debleed_hybrid import run_hybrid_block, serial_blocks

    if not children.start_any(workers):
        yield from serial_blocks(ctx, blocks, poll=poll)
        return
    pending: deque[tuple[Block, Future[_Reply]]] = deque()

    def oldest() -> HybridDebleedResult:
        block, future = pending.popleft()
        poll()
        while not future.done():
            wait((future,), timeout=_POLL_SEC)
            poll()
        reply = future.result()
        if reply is not None:
            status, value = reply
            if status == "ok":
                return value
            _log.warning("a de-bleed block raised in a worker; it runs here instead. %s", value)
        poll()
        return run_hybrid_block(ctx, block)

    for block in blocks:
        pending.append((block, children.submit(ctx, block)))
        if len(pending) > workers:
            yield oldest()
    while pending:
        yield oldest()


@contextmanager
def block_runner(workers: int, poll: Callable[[], None]) -> Iterator[BlockRunner]:
    """A ``BlockRunner`` over ``workers`` child processes, or over this one when under 2.

    ``poll`` runs on the calling thread while it waits, and raises to cancel. Leaving the
    block kills every child, however it is left.
    """
    from podcast_mcp.engines.debleed_hybrid import serial_blocks

    if workers < 2:
        yield partial(serial_blocks, poll=poll)
        return
    children = _Children()
    try:
        yield partial(_pooled_blocks, children, workers, poll)
    finally:
        children.close()


def _read_requests(requests: IO[bytes], inbox: queue.SimpleQueue[Any]) -> None:
    """Queue what the parent sends; end the process, mid-block too, when the input ends."""
    status = 1
    try:
        while True:
            inbox.put(_receive(requests))
    except _PIPE_ERRORS:
        status = 0
    # Broad: ``finally`` ends the process, which would discard an unlogged error.
    except BaseException:
        _log.error("a de-bleed worker could not read its input", exc_info=True)
    finally:
        os._exit(status)


def main() -> int:
    replies = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    from podcast_mcp.engines.debleed_hybrid import run_hybrid_block

    inbox: queue.SimpleQueue[Any] = queue.SimpleQueue()
    requests = os.fdopen(os.dup(0), "rb")
    threading.Thread(target=_read_requests, args=(requests, inbox), daemon=True).start()
    with contextlib.suppress(*_PIPE_ERRORS):
        _send(replies, "ready")
        ctx = inbox.get()
        while True:
            block = inbox.get()
            reply: tuple[str, object]
            try:
                reply = ("ok", run_hybrid_block(ctx, block))
            except MemoryError:
                raise
            # Broad: whatever the block raised, the parent reruns it and raises it there.
            except Exception:
                _log.debug("a de-bleed block raised; the parent reruns it", exc_info=True)
                reply = ("error", traceback.format_exc())
            _send(replies, reply)
    with contextlib.suppress(OSError):
        replies.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
