"""Run one call's transcribe jobs side by side, each on its own model and engine state."""

from __future__ import annotations

import contextvars
import queue
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, TypeVar

from podcast_mcp.engines.models.whisper import WHISPER_SIZE_BYTES
from podcast_mcp.engines.whisper_device import WORKER_CPU_THREADS
from podcast_mcp.engines.word_align import DEFAULT_ALIGNER_THREADS
from podcast_mcp.util.hardware import available_ram_bytes, cpu_budget

if TYPE_CHECKING:
    from podcast_mcp.engines.transcribe import TranscriptionEngine

T = TypeVar("T")
J = TypeVar("J")

DEFAULT_WORKER_RAM_BYTES = 2_400_000_000
WORKER_OVERHEAD_BYTES = 800_000_000
AVAILABLE_RAM_FRACTION = 0.7


def _worker_ram_bytes(model_size: str) -> int:
    size = WHISPER_SIZE_BYTES.get(model_size)
    return DEFAULT_WORKER_RAM_BYTES if size is None else WORKER_OVERHEAD_BYTES + size


def transcribe_worker_count(
    model_size: str, job_count: int, worker_threads: int | None = None
) -> int:
    """Workers that fit the CPU budget and 70% of the RAM free now; 1 when either is short."""
    if job_count < 2:
        return 1
    per_worker = WORKER_CPU_THREADS if worker_threads is None else max(1, worker_threads)
    free = available_ram_bytes()
    by_memory = (
        1 if free is None else int(free * AVAILABLE_RAM_FRACTION) // _worker_ram_bytes(model_size)
    )
    return max(1, min(job_count, cpu_budget() // per_worker, by_memory))


def aligner_cpu_threads(workers: int = 1, cpu_threads: int | None = None) -> int:
    """Intra-op thread cap for the shared ONNX word aligner inside ``cpu_budget()``."""
    budget = max(1, cpu_budget())
    cap = min(DEFAULT_ALIGNER_THREADS, max(1, budget // max(1, workers)))
    if cpu_threads is not None:
        cap = min(cap, max(1, cpu_threads))
    return max(1, cap)


def run_jobs_concurrently(
    engine: TranscriptionEngine,
    jobs: Sequence[J],
    workers: int,
    run: Callable[[TranscriptionEngine, J], T],
) -> list[T]:
    """Results in job order; the earliest failing job's exception propagates once all stop."""
    owner = getattr(engine, "_owner", engine)
    prev_aligner_threads = getattr(owner, "_aligner_threads", None)
    owner._aligner_threads = aligner_cpu_threads(workers, engine.cpu_threads)
    try:
        slots: queue.SimpleQueue[TranscriptionEngine] = queue.SimpleQueue()
        for _ in range(workers):
            slots.put(engine.fork_worker(WORKER_CPU_THREADS))
        stop = threading.Event()
        state: list[dict[str, list[Any]] | None] = [None] * len(jobs)

        def work(index: int, job: J) -> T | None:
            if stop.is_set():
                return None
            worker = slots.get()
            try:
                return run(worker, job)
            except BaseException:
                stop.set()
                raise
            finally:
                state[index] = worker.take_run_state()
                slots.put(worker)

        futures: list[Future[T | None]] = []
        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="transcribe")

        def absorb() -> None:
            for entry in state:
                if entry is not None:
                    engine.absorb_run_state(entry)

        try:
            for index, job in enumerate(jobs):
                futures.append(pool.submit(contextvars.copy_context().run, work, index, job))
            pool.shutdown(wait=True)
        except BaseException:
            # KeyboardInterrupt lands in the wait above: drop the queued jobs, let running ones
            # end, and absorb their run state as the serial path's engine already holds it.
            stop.set()
            pool.shutdown(wait=True, cancel_futures=True)
            absorb()
            raise
        absorb()
    finally:
        owner._aligner_threads = prev_aligner_threads
    results: list[T] = []
    for future in futures:
        value = future.result()
        if value is not None:
            results.append(value)
    return results
