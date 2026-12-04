from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import nullcontext
from typing import TypeVar

from podcast_mcp.util.batch_scope import BatchState, carried, snapshot
from podcast_mcp.util.hardware import cpu_budget
from podcast_mcp.util.process import current_niceness, low_priority
from podcast_mcp.util.workspace_admission import borrow_workspace_operations

T = TypeVar("T")
R = TypeVar("R")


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
        # A lower process priority and the caller's batch scope reach the pool's threads; the
        # rest of the caller's context (a job's progress reporter) stays with the caller.
        niceness = current_niceness()
        shared = snapshot()
        worker = borrow_workspace_operations(fn)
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
    available (progress and cancel checks live there). Niceness and batch scope reach the workers
    as in ``run_parallel``. The first exception (a task's, or one raised by ``on_result``, such as
    a cancel) cancels the tasks not yet started, waits for the running ones, then re-raises.
    max_workers<=1 after resolution, or a single item, runs serially in-process with no pool.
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
    worker = borrow_workspace_operations(fn)
    in_flight: deque[Future[R]] = deque()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        try:
            for item in items:
                in_flight.append(pool.submit(_at_niceness, niceness, shared, worker, item))
                if len(in_flight) >= 2 * workers:
                    _collect(in_flight.popleft(), results, on_result)
            while in_flight:
                _collect(in_flight.popleft(), results, on_result)
        except BaseException:
            for future in in_flight:
                future.cancel()
            wait(in_flight)
            raise
    return results


def _collect(future: Future[R], results: list[R], on_result: Callable[[R], None] | None) -> None:
    result = future.result()
    results.append(result)
    if on_result is not None:
        on_result(result)


def _at_niceness(niceness: int, shared: BatchState, fn: Callable[[T], R], item: T) -> R:
    with carried(shared), low_priority(niceness) if niceness else nullcontext():
        return fn(item)
