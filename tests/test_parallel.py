from __future__ import annotations

import dataclasses
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

import pytest

from podcast_mcp.util import parallel
from podcast_mcp.util.hardware import cpu_only_profile, use_hardware_profile
from podcast_mcp.util.parallel import (
    long_recording_decode_bytes,
    resolve_worker_count,
    run_parallel,
    spare_core_workers,
)


def test_resolve_worker_count_single_item_is_serial():
    assert resolve_worker_count(None, 1) == 1
    assert resolve_worker_count(0, 1) == 1
    assert resolve_worker_count(4, 1) == 1


def test_resolve_worker_count_zero_items_is_serial():
    assert resolve_worker_count(None, 0) == 1


def _budget(cores: int):
    return use_hardware_profile(dataclasses.replace(cpu_only_profile(cores), effective_cores=cores))


def test_resolve_worker_count_auto_uses_the_cpu_budget():
    with _budget(4):
        assert resolve_worker_count(None, 100) == 6
        assert resolve_worker_count(0, 100) == 6


def test_resolve_worker_count_auto_follows_a_container_limit_below_the_logical_cores():
    profile = dataclasses.replace(cpu_only_profile(16), effective_cores=2)
    with use_hardware_profile(profile):
        assert resolve_worker_count(None, 100) == 4


def test_resolve_worker_count_auto_caps_at_eight():
    with _budget(64):
        assert resolve_worker_count(None, 100) == 8


def test_resolve_worker_count_auto_bounded_by_item_count():
    with _budget(16):
        assert resolve_worker_count(None, 3) == 3


def test_resolve_worker_count_explicit_serial_override():
    assert resolve_worker_count(1, 100) == 1


def test_resolve_worker_count_explicit_cap():
    assert resolve_worker_count(3, 100) == 3
    assert resolve_worker_count(20, 5) == 5


def test_run_parallel_empty_list():
    assert run_parallel([], lambda x: x) == []


def test_run_parallel_preserves_order_regardless_of_completion_time():
    completion_order: list[int] = []
    release = [Event() for _ in range(5)]

    class CompletionTrackingExecutor(ThreadPoolExecutor):
        def submit(self, fn, /, *args, **kwargs):
            future = super().submit(fn, *args, **kwargs)
            position = args[-1]

            def record_completion(_future):
                # Done callbacks run only after the Future has completed.
                completion_order.append(position)
                if position:
                    release[position - 1].set()

            future.add_done_callback(record_completion)
            return future

    def gated_identity(i: int) -> int:
        assert release[i].wait(timeout=2), f"item {i} was never released"
        return i

    release[-1].set()
    with patch("podcast_mcp.util.parallel.ThreadPoolExecutor", CompletionTrackingExecutor):
        result = run_parallel(list(range(5)), gated_identity, max_workers=5)

    assert completion_order == [4, 3, 2, 1, 0]
    assert result == [0, 1, 2, 3, 4]


def test_run_parallel_serial_mode_runs_in_process(monkeypatch):
    calls: list[int] = []

    def record(i: int) -> int:
        calls.append(i)
        return i * 2

    result = run_parallel([1, 2, 3], record, max_workers=1)
    assert result == [2, 4, 6]
    assert calls == [1, 2, 3]


def test_run_parallel_propagates_first_exception():
    def boom(i: int) -> int:
        if i == 1:
            raise ValueError(f"bad item {i}")
        return i

    with pytest.raises(ValueError, match="bad item 1"):
        run_parallel([0, 1, 2], boom, max_workers=3)


def test_run_parallel_serial_mode_propagates_exception():
    def boom(i: int) -> int:
        if i == 1:
            raise ValueError("bad")
        return i

    with pytest.raises(ValueError, match="bad"):
        run_parallel([0, 1, 2], boom, max_workers=1)


def test_run_parallel_matches_serial_output_for_pure_function():
    def square(i: int) -> int:
        return i * i

    items = list(range(20))
    serial = run_parallel(items, square, max_workers=1)
    parallel = run_parallel(items, square, max_workers=4)
    assert serial == parallel == [i * i for i in items]


def test_run_parallel_tasks_keep_the_callers_niceness_and_nothing_else():
    import contextvars

    from podcast_mcp.util.process import current_niceness, low_priority

    marker: contextvars.ContextVar[str] = contextvars.ContextVar("marker", default="unset")
    marker.set("caller")

    def probe(_item: int) -> tuple[int, str]:
        return current_niceness(), marker.get()

    with low_priority(7):
        assert run_parallel([1, 2, 3], probe, max_workers=3) == [(7, "unset")] * 3
    assert run_parallel([1, 2], probe, max_workers=2) == [(0, "unset")] * 2


def test_run_parallel_workers_share_the_callers_batch_scope():
    from podcast_mcp.util.batch_scope import batch_scope, frozen, frozen_state, scoped

    made: list[int] = []

    def read(i: int) -> tuple[int, int]:
        shared = scoped(("key",), lambda: made.append(i) or i)
        return shared, frozen(("frozen",), lambda: i)

    with batch_scope(), frozen_state():
        first = read(0)
        results = run_parallel([1, 2, 3, 4], read, max_workers=4)

    assert results == [first] * 4
    assert made == [0]
    # Outside a scope the workers share nothing.
    assert run_parallel([1, 2], read, max_workers=2) == [(1, 1), (2, 2)]


def test_map_in_order_keeps_input_order_and_calls_back_in_order_on_the_caller():
    import threading

    from podcast_mcp.util.parallel import map_in_order

    caller = threading.get_ident()
    seen: list[tuple[int, int]] = []
    chained = 4
    done = [threading.Event() for _ in range(chained + 1)]
    done[chained].set()

    def finishes_in_reverse(i: int) -> int:
        # The first four tasks run together and finish last-to-first; the rest finish at once.
        if i < chained:
            assert done[i + 1].wait(timeout=10)
            done[i].set()
        return i * 10

    out = map_in_order(
        list(range(10)),
        finishes_in_reverse,
        max_workers=chained,
        on_result=lambda r: seen.append((r, threading.get_ident())),
    )
    assert out == [i * 10 for i in range(10)]
    assert seen == [(i * 10, caller) for i in range(10)]


def test_map_in_order_serial_for_one_worker_or_one_item_uses_no_pool():
    import threading

    from podcast_mcp.util.parallel import map_in_order

    caller = threading.get_ident()
    assert map_in_order([1, 2, 3], lambda _: threading.get_ident(), max_workers=1) == [caller] * 3
    assert map_in_order([1], lambda _: threading.get_ident(), max_workers=8) == [caller]
    assert map_in_order([], lambda _: 1, max_workers=8) == []


def test_map_in_order_propagates_the_first_task_error():
    from podcast_mcp.util.parallel import map_in_order

    def boom(i: int) -> int:
        if i == 3:
            raise ValueError("bad 3")
        return i

    with pytest.raises(ValueError, match="bad 3"):
        map_in_order(list(range(20)), boom, max_workers=3)


class _Cancelled(Exception):
    pass


@pytest.mark.parametrize("error", [_Cancelled, KeyboardInterrupt])
def test_map_in_order_a_raising_callback_cancels_queued_tasks_and_leaks_no_threads(error):
    import threading

    from podcast_mcp.util.parallel import map_in_order

    workers = 3
    release = threading.Event()
    lock = threading.Lock()
    started: list[int] = []
    all_running = threading.Event()

    def work(i: int) -> int:
        with lock:
            started.append(i)
            if len(started) == workers + 1:  # item 0 plus the workers blocked behind it
                all_running.set()
        if i:
            release.wait(5)
        return i

    def on_result(result: int) -> None:
        # Raise only once every worker is busy, so exactly the queued tasks are left to cancel.
        assert all_running.wait(5)
        raise error

    # The blocked workers are let go after the raise; a cancelled task must then never start.
    releaser = threading.Timer(0.3, release.set)
    before = set(threading.enumerate())
    releaser.start()
    with pytest.raises(error):
        map_in_order(list(range(200)), work, max_workers=workers, on_result=on_result)
    releaser.join()
    # Item 0 raised the error and the `workers` running tasks finished; items 4 and 5 were
    # queued (2x workers are in flight at the raise) and were cancelled before they started.
    assert sorted(started) == [0, 1, 2, 3]
    assert not set(threading.enumerate()) - before


def test_map_in_order_workers_keep_the_callers_niceness_and_batch_scope():
    from podcast_mcp.util.batch_scope import batch_scope, frozen_state, scoped
    from podcast_mcp.util.parallel import map_in_order
    from podcast_mcp.util.process import current_niceness, low_priority

    made: list[int] = []

    def probe(i: int) -> tuple[int, int]:
        return current_niceness(), scoped(("k",), lambda: made.append(i) or i)

    with low_priority(7), batch_scope(), frozen_state():
        first = scoped(("k",), lambda: made.append(0) or 0)
        assert map_in_order([1, 2, 3, 4], probe, max_workers=3) == [(7, first)] * 4
    assert made == [0]
    assert map_in_order([1, 2], probe, max_workers=2) == [(0, 1), (0, 2)]


GB = 2**30


@pytest.mark.parametrize("accepted", [0, 3])
def test_map_in_order_finishes_serially_when_the_pool_refuses_tasks(monkeypatch, accepted):
    real = ThreadPoolExecutor.submit
    calls = []

    def submit(pool, *args):
        calls.append(args)
        if len(calls) > accepted:
            raise RuntimeError("cannot schedule new futures after interpreter shutdown")
        return real(pool, *args)

    monkeypatch.setattr(ThreadPoolExecutor, "submit", submit)
    seen = []

    got = parallel.map_in_order(
        list(range(8)), lambda x: x * 2, max_workers=4, on_result=seen.append
    )

    assert got == seen == [x * 2 for x in range(8)]


def test_spare_core_workers_keeps_the_floor_count_on_the_floor_machine(monkeypatch):
    monkeypatch.setattr(parallel, "available_ram_bytes", lambda: 64 * GB)
    with _budget(4):
        assert [spare_core_workers(n) for n in (1, 2, 3, 4)] == [1, 2, 3, 4]


def test_spare_core_workers_scales_with_cores_above_the_floor(monkeypatch):
    monkeypatch.setattr(parallel, "available_ram_bytes", lambda: 64 * GB)
    with _budget(8):
        assert spare_core_workers(2) == 4
        assert spare_core_workers(3, bytes_per_worker=GB) == 6
    with _budget(16):
        assert spare_core_workers(2) == 8
        assert spare_core_workers(4, bytes_per_worker=GB) == 16


def test_spare_core_workers_never_drops_below_the_floor_count_on_a_smaller_machine():
    with _budget(1):
        assert spare_core_workers(2) == 2
    with _budget(2):
        assert spare_core_workers(3) == 3


def test_spare_core_workers_adds_only_the_workers_free_ram_holds(monkeypatch):
    with _budget(16):
        # 10 GB free: 70% holds 7 one-GB workers, between the floor's 3 and the cores' 12.
        monkeypatch.setattr(parallel, "available_ram_bytes", lambda: 10 * GB)
        assert spare_core_workers(3, bytes_per_worker=GB) == 7
        monkeypatch.setattr(parallel, "available_ram_bytes", lambda: GB // 2)
        assert spare_core_workers(3, bytes_per_worker=GB) == 3
        monkeypatch.setattr(parallel, "available_ram_bytes", lambda: None)
        assert spare_core_workers(3, bytes_per_worker=GB) == 3


def test_spare_core_workers_never_exceeds_the_items():
    with _budget(16):
        assert spare_core_workers(4, item_count=2) == 2
        assert spare_core_workers(4, item_count=0) == 1


def test_spare_core_workers_skips_the_ram_read_when_the_items_fit_the_floor(monkeypatch):
    def no_read():
        raise AssertionError("RAM read for a count the floor already covers")

    monkeypatch.setattr(parallel, "available_ram_bytes", no_read)
    with _budget(16):
        assert spare_core_workers(4, item_count=3, bytes_per_worker=GB) == 3
        assert spare_core_workers(4, item_count=4, bytes_per_worker=GB) == 4


def test_long_recording_decode_bytes_covers_a_three_hour_float32_decode_twice():
    assert long_recording_decode_bytes(16000) == 2 * 3 * 3600 * 16000 * 4


def test_peer_profile_prefetch_runs_four_on_the_floor_and_scales_with_cores(monkeypatch):
    from podcast_mcp.edits.windowed_source_cache import peer_profile_workers

    monkeypatch.setattr(parallel, "available_ram_bytes", lambda: 64 * GB)
    with _budget(4):
        assert peer_profile_workers(6) == 4
        assert peer_profile_workers(3) == 3
    with _budget(8):
        assert peer_profile_workers(10) == 8
        assert peer_profile_workers(10, max_workers=2) == 2
        monkeypatch.setattr(parallel, "available_ram_bytes", lambda: GB // 2)
        assert peer_profile_workers(10) == 4


@pytest.mark.parametrize(
    ("free", "cores", "items", "expected"),
    [
        (None, 16, 12, 1),
        (100, 16, 12, 1),
        (30_000, 16, 12, 2),
        (10**12, 16, 12, 4),
        (10**12, 16, 3, 3),
        (10**12, 2, 12, 2),
        (10**12, 16, 0, 1),
    ],
)
def test_ram_bounded_workers(monkeypatch, free, cores, items, expected):
    monkeypatch.setattr(parallel, "available_ram_bytes", lambda: free)
    monkeypatch.setattr(parallel, "cpu_budget", lambda: cores)

    assert parallel.ram_bounded_workers(items, 10_000) == expected


@pytest.mark.parametrize("worker_takes_it_first", [False, True])
def test_map_in_order_runs_each_item_once_when_a_thread_cannot_start(
    monkeypatch, worker_takes_it_first
):
    # ThreadPoolExecutor queues an item before it starts a thread for it, so the running
    # worker can still take the item of a submit that raised.
    real_start = threading.Thread.start
    started: list[str] = []
    second_item_running = threading.Event()
    release = threading.Event()
    runs: Counter[int] = Counter()

    def start(thread):
        if thread.name.startswith("ThreadPoolExecutor"):
            started.append(thread.name)
            if len(started) > 1:
                if worker_takes_it_first:
                    release.set()
                    assert second_item_running.wait(5)
                raise RuntimeError("can't start new thread")
        real_start(thread)

    def work(i: int) -> int:
        runs[i] += 1
        if i == 1:
            second_item_running.set()
        if i == 0:
            # Hold the only worker until the failing submit has had its turn.
            release.wait(5 if worker_takes_it_first else 0.2)
        return i * 2

    monkeypatch.setattr(threading.Thread, "start", start)
    seen: list[int] = []

    got = parallel.map_in_order(list(range(6)), work, max_workers=4, on_result=seen.append)

    assert got == seen == [i * 2 for i in range(6)]
    assert runs == dict.fromkeys(range(6), 1)


def _cores(count: int):
    return patch.object(parallel, "cpu_budget", lambda: count)


def _doubled(item: int, check) -> tuple[int, int]:
    check()
    return item * 2, threading.get_ident()


@pytest.mark.parametrize("cores", [1, 4])
def test_ahead_gives_the_same_results_on_one_core_as_on_several(cores: int) -> None:
    with _cores(cores), parallel.Ahead(_doubled, lambda: None) as ahead:
        ahead.start(1)
        ahead.start(2)
        results = [ahead.get(item) for item in (2, 1, 3)]

    assert [value for value, _ in results] == [4, 2, 6]
    here = threading.get_ident()
    assert [thread == here for _, thread in results] == [cores == 1, cores == 1, True]


def test_ahead_keeps_an_error_until_that_item_is_asked_for() -> None:
    def fail(item: int, check) -> int:
        raise OSError(f"no {item}")

    with _cores(4):
        with parallel.Ahead(fail, lambda: None) as unused:
            unused.start(1)
        with parallel.Ahead(fail, lambda: None) as ahead:
            ahead.start(2)
            with pytest.raises(OSError, match="no 2"):
                ahead.get(2)


@pytest.mark.parametrize("waited_for", [True, False])
def test_ahead_stops_its_job_when_the_caller_is_cancelled(waited_for: bool) -> None:
    running, ended = Event(), Event()

    def until_stopped(item: int, check) -> None:
        running.set()
        try:
            while True:
                check()
        finally:
            ended.set()

    def cancelled() -> None:
        raise RuntimeError("cancelled")

    with _cores(4), pytest.raises(RuntimeError, match="cancelled"):
        with parallel.Ahead(until_stopped, cancelled) as ahead:
            ahead.start(1)
            assert running.wait(10)
            if waited_for:
                ahead.get(1)
            cancelled()

    assert ended.is_set()


def test_ahead_job_keeps_the_callers_niceness() -> None:
    from podcast_mcp.util.process import current_niceness, low_priority

    with (
        _cores(4),
        low_priority(7),
        parallel.Ahead(lambda item, check: current_niceness(), lambda: None) as ahead,
    ):
        ahead.start(1)
        assert ahead.get(1) == 7
