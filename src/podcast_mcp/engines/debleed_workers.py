"""Run de-bleed blocks in child processes (#6590), and be that child.

The calling thread reads the blocks, waits, and hands results back in block order. Each child
has one thread that only moves bytes over its two pipes. At most ``workers + 1`` blocks are in
flight, so memory does not grow with the episode.

``python -P -m podcast_mcp.engines.debleed_workers`` is the child. It reads a
``HybridBlockContext`` and then one block at a time from stdin, answers each with
``("ok", result)`` or ``("error", traceback text)`` on stdout, and exits at end of input.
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
from concurrent.futures import Future, ThreadPoolExecutor, wait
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
WORKER_BYTES = 1 << 30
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


class DebleedWorkerError(RuntimeError):
    """A block raised inside a child; the message is the child's traceback."""


class _WireReader(pickle.Unpickler):
    """Builds only the types a block, its context and its result are made of."""

    def find_class(self, module: str, name: str) -> Any:
        if name not in _WIRE_GLOBALS.get(module, ()):
            raise pickle.UnpicklingError(f"{module}.{name} is not a de-bleed wire type")
        return super().find_class(module, name)


def _send(stream: IO[bytes], message: object) -> None:
    pickle.dump(message, stream, protocol=5)
    stream.flush()


def _receive(stream: IO[bytes]) -> Any:
    return _WireReader(stream).load()


def debleed_worker_count(n_blocks: int) -> int:
    """Child processes worth starting for ``n_blocks``; 1 means run them in this process."""
    if not host_platform.current().can_spawn_processes:
        return 1
    free = available_ram_bytes()
    if free is None:
        return 1
    by_memory = int(free * SPARE_RAM_FRACTION) // WORKER_BYTES
    return max(1, min(MAX_WORKERS, cpu_budget(), n_blocks, by_memory))


@contextmanager
def _stderr_file() -> Iterator[IO[bytes]]:
    with tempfile.TemporaryFile() as log:
        yield log


class _Child:
    """One worker process, its pipes and the file its stderr goes to."""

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
            _send(self._stdin, ctx)
            self._has_context = True
        _send(self._stdin, block)
        return _receive(self._stdout)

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


class _Children:
    """The worker processes of one run and the threads that talk to them."""

    def __init__(self) -> None:
        self._all: list[_Child] = []
        self._logs = contextlib.ExitStack()
        self._idle: queue.Queue[_Child | None] = queue.Queue()
        self._alive = 0
        self._lock = threading.Lock()
        self._closing = False
        self._threads: ThreadPoolExecutor | None = None

    def start(self, workers: int) -> bool:
        """Start up to ``workers`` children; False when not even one would start."""
        for _ in range(workers):
            try:
                child = _Child(self._logs.enter_context(_stderr_file()))
            except OSError as exc:
                _log.warning("a de-bleed worker could not start: %s", exc)
                break
            self._all.append(child)
            self._idle.put(child)
        self._alive = len(self._all)
        if self._all:
            self._threads = ThreadPoolExecutor(len(self._all), thread_name_prefix="debleed-pipe")
        return bool(self._all)

    def submit(self, ctx: HybridBlockContext, block: Block) -> Future[tuple[str, Any] | None]:
        assert self._threads is not None
        return self._threads.submit(self._exchange, ctx, block)

    def _exchange(self, ctx: HybridBlockContext, block: Block) -> tuple[str, Any] | None:
        """The child's reply, or None when no child could answer. Runs on a pipe thread."""
        child = self._idle.get()
        if child is None:
            self._idle.put(None)
            return None
        try:
            reply = child.exchange(ctx, block)
        except _PIPE_ERRORS as exc:
            self._drop(child, exc)
            return None
        except BaseException as exc:
            self._drop(child, exc)
            raise
        self._idle.put(child)
        return reply

    def _drop(self, child: _Child, exc: BaseException) -> None:
        child.kill()
        with self._lock:
            self._alive -= 1
            last = self._alive == 0
        if not self._closing:
            _log.warning(
                "de-bleed worker %s died (%r); its block runs here instead. stderr: %s",
                child.pid,
                exc,
                child.stderr_tail(),
            )
        if last:
            self._idle.put(None)

    def close(self) -> None:
        """Kill and reap every child, then join the pipe threads."""
        self._closing = True
        for child in self._all:
            child.kill()
        for child in self._all:
            child.wait()
        if self._threads is not None:
            self._threads.shutdown(wait=True, cancel_futures=True)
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

    if not children.start(workers):
        yield from serial_blocks(ctx, blocks, poll=poll)
        return
    pending: deque[tuple[Block, Future[tuple[str, Any] | None]]] = deque()

    def oldest() -> HybridDebleedResult:
        block, future = pending.popleft()
        poll()
        while not future.done():
            wait((future,), timeout=_POLL_SEC)
            poll()
        reply = future.result()
        if reply is None:
            poll()
            return run_hybrid_block(ctx, block)
        status, value = reply
        if status == "error":
            raise DebleedWorkerError(value)
        return value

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


def main() -> int:
    replies = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)
    from podcast_mcp.engines.debleed_hybrid import run_hybrid_block

    requests = sys.stdin.buffer
    try:
        ctx = _receive(requests)
        while True:
            block = _receive(requests)
            reply: tuple[str, object]
            try:
                reply = ("ok", run_hybrid_block(ctx, block))
            except Exception:
                reply = ("error", traceback.format_exc())
            _send(replies, reply)
    except _PIPE_ERRORS:
        return 0
    finally:
        with contextlib.suppress(OSError):
            replies.close()


if __name__ == "__main__":
    sys.exit(main())
