from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable, Hashable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import nullcontext
from functools import partial
from typing import Generic, TypeVar

from podcast_mcp.util.batch_scope import BatchState, carried, snapshot
from podcast_mcp.util.hardware import available_ram_bytes, cpu_budget
from podcast_mcp.util.heap import return_large_frees_to_os
from podcast_mcp.util.process import ChildProcesses, current_niceness, low_priority
from podcast_mcp.util.workspace_admission import borrow_workspace_operations

T = TypeVar("T")
R = TypeVar("R")
K = TypeVar("K", bound=Hashable)
_WAIT_SLICE_SEC = 0.1


def resolve_worker_count(configured: int | None, item_count: int) -> int:
    """Resolve how many worker threads to use for a batch of item_count tasks.

    0 or None = auto (cpu_budget-based, capped at 8); 1 = force serial;
    >1 = explicit cap, still bounded by item_count (no point spawning more
    workers than there is work).
    """
    if item_count <= 1:
        return 1
    if configured is None or configured == 0:
        auto = min(8, cpu_budget() + 2)
        return max(1, min(auto, item_count))
    return max(1, min(int(configured), item_count))


# The published minimum-spec machine has 4 cores (#4461). A fixed worker cap tuned there is
# scaled by ``spare_core_workers`` on a machine with more, so recommended-spec machines get faster.
FLOOR_CORES = 4
# Share of the RAM free now that extra whole-recording decodes may take (as the transcribe pool).
SPARE_RAM_FRACTION = 0.7
# The long-episode target (#4461): a 3-hour recording.
LONG_RECORDING_SEC = 3 * 3600


def long_recording_decode_bytes(sample_rate: int) -> int:
    """Peak bytes one worker needs to decode a 3-hour recording to float32 mono at ``sample_rate``.

    Twice the samples: the decoded array plus the decoder's buffers while it is built.
    """
    return 2 * LONG_RECORDING_SEC * int(sample_rate) * 4


def spare_core_workers(
    floor_workers: int,
    *,
    item_count: int | None = None,
    bytes_per_worker: int | None = None,
) -> int:
    """Workers for heavy local work whose count was tuned on the 4-core floor machine.

    ``floor_workers`` is the count the floor runs (and any machine runs at least, as before).
    A machine with more cores runs proportionally more, ``cpu_budget() * floor_workers // 4``,
    so 8 cores double it. Workers above ``floor_workers`` are added only while 70% of the RAM
    free now holds ``bytes_per_worker`` for each worker; when the platform will not say how much
    is free, none are added. Never more than ``item_count``, and RAM is not read when the
    items already hold the count at or under ``floor_workers``. Each caller budgets against
    the same free RAM on its own; they rarely run at once.
    """
    floor = max(1, floor_workers)
    workers = max(floor, cpu_budget() * floor // FLOOR_CORES)
    if item_count is not None:
        workers = min(workers, max(1, item_count))
        floor = min(floor, workers)
    if workers > floor and bytes_per_worker:
        free = available_ram_bytes()
        by_memory = 0 if free is None else int(free * SPARE_RAM_FRACTION) // bytes_per_worker
        workers = max(floor, min(workers, by_memory))
    return workers


_MAX_RAM_BOUNDED_WORKERS = 4


def ram_bounded_workers(items: int, bytes_per_worker: int) -> int:
    """Threads for ``items`` analyses that each hold ``bytes_per_worker`` while they run.

    At most 4, the CPU budget, the item count, and what 70% of the RAM free now holds.
    1 (serial) when the platform will not say how much is free. Before more than one, the
    allocator is told to give freed buffers back (``return_large_frees_to_os``).
    """
    free = available_ram_bytes()
    if free is None:
        return 1
    by_memory = int(free * SPARE_RAM_FRACTION) // max(1, bytes_per_worker)
    workers = max(1, min(_MAX_RAM_BOUNDED_WORKERS, cpu_budget(), items, by_memory))
    if workers > 1:
        return_large_frees_to_os()
    return workers


def _pool_worker(fn: Callable[[T], R]) -> Callable[[T], R]:
    worker = borrow_workspace_operations(fn)
    owner = ChildProcesses.current()
    return owner.track()(worker) if owner is not None else worker


def run_parallel(
    items: list[T],
    fn: Callable[[T], R],
    *,
    max_workers: int | None = None,
) -> list[R]:
    """Run fn(item) for each item, returning results in the SAME order as items
    regardless of completion order.

    max_workers<=1 (after resolve_worker_count) runs strictly serially in-process
    (no thread pool at all) - used for single-item batches and for tests/debugging
    that need deterministic single-threaded reproduction.

    The first exception raised by any task propagates to the caller (via
    Future.result()), matching the pre-existing behavior of a single failing
    step aborting the whole pipeline run.
    """
    if not items:
        return []
    workers = resolve_worker_count(max_workers, len(items))
    if workers <= 1:
        return [fn(item) for item in items]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        niceness = current_niceness()
        shared = snapshot()
        worker = _pool_worker(fn)
        futures = [pool.submit(_at_niceness, niceness, shared, worker, item) for item in items]
        return [f.result() for f in futures]


def map_in_order(
    items: Sequence[T],
    fn: Callable[[T], R],
    *,
    max_workers: int | None = None,
    on_result: Callable[[R], None] | None = None,
) -> list[R]:
    """``fn`` over ``items`` on a pool, results in input order, at most ~2x workers in flight.

    ``on_result`` runs on the CALLING thread, once per result, in input order, as results become
    available (progress and cancel checks live there). Process ownership, niceness and batch scope reach workers
    as in ``run_parallel``. The first exception (a task's, or one raised by ``on_result``, such as
    a cancel) cancels the tasks not yet started, waits for the running ones, then re-raises.
    max_workers<=1 after resolution, or a single item, runs serially in-process with no pool.
    When the pool refuses a task (Python takes none once the main thread has finished, while a
    job thread may still be running; or no thread can start), the rest run serially. No item
    runs twice.
    """
    workers = resolve_worker_count(max_workers, len(items))
    results: list[R] = []
    if workers <= 1:
        for item in items:
            result = fn(item)
            results.append(result)
            if on_result is not None:
                on_result(result)
        return results
    niceness = current_niceness()
    shared = snapshot()
    worker = _pool_worker(fn)
    in_flight: deque[Future[R]] = deque()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        try:
            submitted = 0
            for item in items:
                future: Future[R] = Future()
                call = partial(_at_niceness, niceness, shared, worker, item)
                try:
                    pool.submit(_settle, future, call)
                except RuntimeError:
                    # The item may be queued already (no new thread to start), and a running
                    # worker may have taken it. Cancelling succeeds only if none has.
                    if not future.cancel():
                        in_flight.append(future)
                        submitted += 1
                    break
                in_flight.append(future)
                submitted += 1
                if len(in_flight) >= 2 * workers:
                    _collect(in_flight.popleft(), results, on_result)
            while in_flight:
                _collect(in_flight.popleft(), results, on_result)
            for item in items[submitted:]:
                results.append(fn(item))
                if on_result is not None:
                    on_result(results[-1])
        except BaseException:
            for future in in_flight:
                future.cancel()
            wait(in_flight)
            raise
    return results


def _settle(future: Future[R], call: Callable[[], R]) -> None:
    """Run ``call`` into ``future``, unless the caller cancelled it first."""
    if not future.set_running_or_notify_cancel():
        return
    try:
        future.set_result(call())
    except BaseException as exc:
        future.set_exception(exc)
        raise  # the pool keeps it on its own future, which nothing reads


def _collect(future: Future[R], results: list[R], on_result: Callable[[R], None] | None) -> None:
    result = future.result()
    results.append(result)
    if on_result is not None:
        on_result(result)


def _at_niceness(niceness: int, shared: BatchState, fn: Callable[[T], R], item: T) -> R:
    with carried(shared), low_priority(niceness) if niceness else nullcontext():
        return fn(item)


class _Stopped(RuntimeError):
    pass


class Ahead(Generic[K, R]):
    def __init__(self, fn: Callable[[K, Callable[[], None]], R], check: Callable[[], None]) -> None:
        self._fn = fn
        self._check = check
        self._stop = threading.Event()
        self._pool: ThreadPoolExecutor | None = None
        self._jobs: dict[K, Future[R]] = {}

    def __enter__(self) -> Ahead[K, R]:
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        if self._pool is not None:
            self._pool.shutdown(cancel_futures=True)
        self._jobs.clear()

    def _stopped(self) -> None:
        if self._stop.is_set():
            raise _Stopped

    def start(self, item: K) -> None:
        if item in self._jobs or cpu_budget() <= 1:
            return
        self._pool = self._pool or ThreadPoolExecutor(max_workers=1)
        future: Future[R] = Future()
        call = partial(
            _at_niceness,
            current_niceness(),
            snapshot(),
            _pool_worker(lambda key: self._fn(key, self._stopped)),
            item,
        )
        try:
            self._pool.submit(_settle, future, call)
        except RuntimeError:
            if future.cancel():
                return
        self._jobs[item] = future

    def get(self, item: K) -> R:
        job = self._jobs.get(item)
        if job is None:
            return self._fn(item, self._check)
        while not wait([job], timeout=_WAIT_SLICE_SEC).done:
            self._check()
        return job.result()
