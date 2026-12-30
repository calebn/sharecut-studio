from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from tests.fake_s3_server import (
    MIB,
    FakeS3Server,
    StoredObject,
    synthetic_bytes,
    synthetic_sha256,
)

from podcast_mcp.services.media import streamed_download as sd
from podcast_mcp.services.media.streamed_download import (
    DISK_RESERVE_BYTES,
    DownloadBusy,
    DownloadCancelled,
    DownloadHashMismatch,
    DownloadObjectChanged,
    DownloadObjectRejected,
    DownloadPaused,
    DownloadRangeFailed,
    DownloadResult,
    FetchPlan,
    download_object_to_file,
)
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.object_store import RangeReadError

KEY = "rec-uploads/s1/video/p_a/0/0-0123456789abcdef.mp4"
SEED = "download"
SMALL_RANGE = 4 * MIB
PLENTY = 1 << 60


@pytest.fixture
def small_ranges(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr(sd, "RANGE_BYTES", SMALL_RANGE)
    return SMALL_RANGE


@pytest.fixture
def no_sleep() -> list[float]:
    return []


class Run:
    def __init__(self, server: FakeS3Server, dest: Path, size: int, sleeps: list[float]) -> None:
        self.server = server
        self.client = server.client()
        self.dest = dest
        self.size = size
        self.sleeps = sleeps
        self.acked: list[DownloadResult] = []
        self.deleted: list[str] = []
        real_delete = self.client.delete_object

        def delete(key: str) -> None:
            self.deleted.append(key)
            real_delete(key)

        self.client.delete_object = delete  # type: ignore[method-assign]

    def go(self, **overrides: object) -> DownloadResult:
        kwargs: dict[str, object] = {
            "expected_size": self.size,
            "expected_sha256": synthetic_sha256(SEED, self.size),
            "max_bytes": 1 << 40,
            "ack": self.acked.append,
            "free_bytes": lambda _p: PLENTY,
            "sleep": self.sleeps.append,
        }
        kwargs.update(overrides)
        expected = sd.ExpectedObject(
            kwargs.pop("expected_size"),  # type: ignore[arg-type]
            kwargs.pop("expected_sha256"),  # type: ignore[arg-type]
            kwargs.pop("max_bytes"),  # type: ignore[arg-type]
        )
        return download_object_to_file(self.client, KEY, self.dest, expected=expected, **kwargs)  # type: ignore[arg-type]


def make_run(
    server: FakeS3Server, tmp_path: Path, size: int, sleeps: list[float], seed: str = SEED
) -> Run:
    server.add_generated_object(KEY, size, seed)
    return Run(server, tmp_path / "media" / "seg.mp4", size, sleeps)


def tree_hash(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        digest.update(str(path.relative_to(root)).encode())
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()


def test_ranged_download_is_byte_exact(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    size = 3 * small_ranges + 12_345
    run = make_run(s3, tmp_path, size, no_sleep)
    result = run.go()
    assert result == DownloadResult(run.dest, size, synthetic_sha256(SEED, size))
    assert run.dest.read_bytes() == synthetic_bytes(SEED, 0, run.size)
    assert not run.dest.with_name("seg.mp4.partial").exists()
    assert sorted(s3.get_order) == [i * small_ranges for i in range(4)]


def test_default_range_is_64_mib_and_the_window_is_two() -> None:
    assert sd.RANGE_BYTES == 64 * MIB
    assert sd.WINDOW == 2
    assert DISK_RESERVE_BYTES == 2 * 1024**3


def test_full_size_ranges_cross_the_64_mib_boundary(
    s3: FakeS3Server, tmp_path: Path, no_sleep: list[float]
) -> None:
    size = 2 * 64 * MIB + 5 * MIB
    run = make_run(s3, tmp_path, size, no_sleep)
    run.go()
    assert sorted(s3.get_order) == [0, 64 * MIB, 128 * MIB]
    assert hashlib.sha256(run.dest.read_bytes()).hexdigest() == synthetic_sha256(SEED, size)


def test_at_most_two_ranges_are_in_flight_and_the_window_slides_in_order(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    size = 6 * small_ranges
    run = make_run(s3, tmp_path, size, no_sleep)
    run.go()
    assert s3.max_get_concurrency <= 2
    order = s3.get_order
    starts = [i * small_ranges for i in range(6)]
    assert sorted(order) == starts
    for index in range(2, 6):
        assert order.index(starts[index]) > order.index(starts[index - 2])


def test_an_empty_object_lands_as_an_empty_file(
    s3: FakeS3Server, tmp_path: Path, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 0, no_sleep)
    result = run.go()
    assert result.size == 0
    assert run.dest.read_bytes() == b""
    assert len(run.acked) == 1


def test_effects_run_partial_fsync_rename_ack_then_delete(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = make_run(s3, tmp_path, 2 * small_ranges + 1, no_sleep)
    partial = run.dest.with_name("seg.mp4.partial")
    events: list[str] = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd: int) -> None:
        events.append("fsync-partial" if partial.exists() else "fsync-dir")
        real_fsync(fd)

    def replace(src: Path, dst: Path) -> None:
        assert Path(src).stat().st_size == run.size
        events.append("rename")
        real_replace(src, dst)

    def ack(result: DownloadResult) -> None:
        assert result.path.read_bytes() == synthetic_bytes(SEED, 0, run.size)
        assert not partial.exists()
        assert KEY in s3.objects
        events.append("ack")

    def delete(key: str) -> None:
        events.append("delete")
        del s3.objects[key]

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(run.client, "delete_object", delete)
    run.go(ack=ack)
    assert events == ["fsync-partial", "rename", "fsync-dir", "ack", "delete"]
    assert KEY not in s3.objects


def test_a_failing_ack_keeps_the_file_and_the_object(
    s3: FakeS3Server, tmp_path: Path, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, MIB, no_sleep)

    def ack(_result: DownloadResult) -> None:
        raise RuntimeError("keeper unreachable")

    with pytest.raises(RuntimeError, match="keeper unreachable"):
        run.go(ack=ack)
    assert run.dest.read_bytes() == synthetic_bytes(SEED, 0, run.size)
    assert run.deleted == []
    assert KEY in s3.objects


def test_a_failing_delete_is_logged_not_raised(
    s3: FakeS3Server,
    tmp_path: Path,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run = make_run(s3, tmp_path, MIB, no_sleep)

    def delete(_key: str) -> None:
        raise ConnectionError("secret-endpoint-detail")

    monkeypatch.setattr(run.client, "delete_object", delete)
    with caplog.at_level(logging.WARNING):
        result = run.go()
    assert result.path.exists()
    assert "ConnectionError" in caplog.text
    assert "secret-endpoint-detail" not in caplog.text


def test_a_hash_mismatch_rejects_deletes_the_object_and_leaves_no_file(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 2 * small_ranges, no_sleep)
    with pytest.raises(DownloadHashMismatch) as caught:
        run.go(expected_sha256=hashlib.sha256(b"other").hexdigest())
    assert caught.value.code == "download_sha256_mismatch"
    assert not run.dest.exists()
    assert not run.dest.with_name("seg.mp4.partial").exists()
    assert run.acked == []
    assert KEY not in s3.objects


def test_an_etag_change_mid_download_fails_cleanly(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = make_run(s3, tmp_path, 4 * small_ranges, no_sleep)
    real_get = run.client.get_range
    calls: list[int] = []
    gate = threading.Lock()

    def get_range(key: str, start: int, end: int, **kwargs: object) -> object:
        with gate:
            calls.append(start)
            if len(calls) == 2:
                old = s3.objects[key]
                s3.objects[key] = StoredObject(
                    old.size, "changedetag", old.sha256_hex, old.path, old.seed
                )
        return real_get(key, start, end, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(run.client, "get_range", get_range)
    with pytest.raises(DownloadObjectChanged) as caught:
        run.go()
    assert caught.value.code == "download_object_changed"
    assert not run.dest.exists()
    assert not run.dest.with_name("seg.mp4.partial").exists()
    assert run.acked == []
    assert run.deleted == []
    assert KEY in s3.objects


@pytest.mark.parametrize("change", ["etag", "size"])
def test_a_store_that_ignores_if_match_is_caught_by_the_total_and_etag_check(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    run = make_run(s3, tmp_path, 4 * small_ranges, no_sleep)
    s3.ignore_if_match = True
    real_get = run.client.get_range
    calls: list[int] = []
    gate = threading.Lock()

    def get_range(key: str, start: int, end: int, **kwargs: object) -> object:
        with gate:
            calls.append(start)
            if len(calls) == 2:
                old = s3.objects[key]
                grown = old.size + small_ranges if change == "size" else old.size
                s3.objects[key] = StoredObject(grown, "changedetag", old.sha256_hex, None, old.seed)
        return real_get(key, start, end, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(run.client, "get_range", get_range)
    with pytest.raises(DownloadObjectChanged):
        run.go(expected_sha256=hashlib.sha256(b"never reached").hexdigest())
    assert not run.dest.exists()
    assert not run.dest.with_name("seg.mp4.partial").exists()
    assert run.acked == []
    assert run.deleted == []
    assert KEY in s3.objects


def test_throttling_on_a_range_is_retried_like_a_dropped_connection(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, small_ranges, no_sleep)
    s3.inject(method="GET", path_contains=KEY, kind="status", status=429, times=3)
    run.go()
    assert run.dest.read_bytes() == synthetic_bytes(SEED, 0, run.size)
    assert len(no_sleep) == 1


@pytest.mark.parametrize("status", [403, 416])
def test_a_refused_range_fails_at_once_and_keeps_the_staged_object(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float], status: int
) -> None:
    run = make_run(s3, tmp_path, small_ranges, no_sleep)
    s3.inject(method="GET", path_contains=KEY, kind="status", status=status, times=50)
    with pytest.raises(DownloadRangeFailed):
        run.go()
    assert s3.count("GET", KEY) == 1
    assert no_sleep == []
    assert not run.dest.exists()
    assert not run.dest.with_name("seg.mp4.partial").exists()
    assert run.acked == []
    assert run.deleted == []
    assert KEY in s3.objects


def test_a_second_download_to_the_same_destination_is_refused_and_touches_nothing(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = make_run(s3, tmp_path, 2 * small_ranges, no_sleep)
    second = Run(s3, first.dest, first.size, [])
    entered = threading.Event()
    release = threading.Event()
    real_get = first.client.get_range

    def held(key: str, start: int, end: int, **kwargs: object) -> object:
        entered.set()
        assert release.wait(30)
        return real_get(key, start, end, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(first.client, "get_range", held)
    outcome: list[DownloadResult] = []
    worker = threading.Thread(target=lambda: outcome.append(first.go()))
    worker.start()
    try:
        assert entered.wait(30)
        partial = first.dest.with_name("seg.mp4.partial")
        assert partial.exists()
        lock = first.dest.with_name("seg.mp4.partial.lock")
        assert lock.exists()
        with pytest.raises(DownloadBusy) as caught:
            second.go()
        assert caught.value.code == "download_busy"
        assert partial.exists()
        assert lock.exists()
        assert second.acked == []
        assert second.deleted == []
        assert KEY in s3.objects
    finally:
        release.set()
        worker.join(30)
    assert len(outcome) == 1
    assert first.dest.read_bytes() == synthetic_bytes(SEED, 0, first.size)
    assert len(first.acked) == 1
    assert first.deleted == [KEY]
    assert second.acked == []
    assert second.deleted == []


posix_only = pytest.mark.skipif(os.name != "posix", reason="the download lock is POSIX only")


@posix_only
def test_the_sidecar_lock_holds_from_the_rename_until_after_ack_and_delete(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = make_run(s3, tmp_path, small_ranges, no_sleep)
    second = Run(s3, first.dest, first.size, [])
    lock = first.dest.with_name("seg.mp4.partial.lock")
    seen: list[str] = []
    real_delete = first.client.delete_object

    def refused(stage: str) -> None:
        assert first.dest.exists()
        assert lock.exists()
        with pytest.raises(DownloadBusy):
            second.go()
        seen.append(stage)

    def ack(result: DownloadResult) -> None:
        refused("ack")
        first.acked.append(result)

    def delete(key: str) -> None:
        refused("delete")
        real_delete(key)

    monkeypatch.setattr(first.client, "delete_object", delete)
    first.go(ack=ack)
    assert seen == ["ack", "delete"]
    assert second.acked == []
    assert second.deleted == []
    assert not lock.exists()
    assert not first.dest.with_name("seg.mp4.partial").exists()


@posix_only
def test_a_stale_lock_file_from_a_killed_run_does_not_block_the_next_run(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 2 * small_ranges, no_sleep)
    run.dest.parent.mkdir(parents=True)
    lock = run.dest.with_name("seg.mp4.partial.lock")
    lock.write_bytes(b"left by a killed run")
    run.dest.with_name("seg.mp4.partial").write_bytes(b"x" * (3 * small_ranges))
    run.go()
    assert run.dest.read_bytes() == synthetic_bytes(SEED, 0, run.size)
    assert not lock.exists()
    assert not run.dest.with_name("seg.mp4.partial").exists()


@posix_only
@pytest.mark.parametrize("failure", ["rename", "hash", "cancel"])
def test_the_partial_fd_is_closed_before_it_is_replaced_or_unlinked(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    run = make_run(s3, tmp_path, 2 * small_ranges, no_sleep)
    partial = run.dest.with_name("seg.mp4.partial")
    events: list[str] = []
    partial_fds: set[int] = set()
    real_open, real_close = os.open, os.close
    real_replace, real_unlink = os.replace, os.unlink

    def opened(path: object, *args: object, **kwargs: object) -> int:
        fd = real_open(path, *args, **kwargs)  # type: ignore[arg-type]
        if Path(str(path)) == partial:
            partial_fds.add(fd)
        return fd

    def closed(fd: int) -> None:
        if fd in partial_fds:
            partial_fds.discard(fd)
            events.append("close-partial")
        real_close(fd)

    def replace(src: object, dst: object) -> None:
        events.append("replace")
        assert partial_fds == set()
        real_replace(src, dst)  # type: ignore[arg-type]

    def unlink(path: object, *args: object, **kwargs: object) -> None:
        if Path(str(path)) == partial:
            events.append("unlink")
            assert partial_fds == set()
        real_unlink(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", opened)
    monkeypatch.setattr(os, "close", closed)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(os, "unlink", unlink)
    if failure == "rename":
        run.go()
        assert events == ["close-partial", "replace"]
        return
    overrides: dict[str, object] = (
        {"expected_sha256": "0" * 64} if failure == "hash" else {"cancel": lambda: True}
    )
    with pytest.raises(CodedError):
        run.go(**overrides)
    assert events == ["close-partial", "unlink"]
    assert not partial.exists()


def test_the_partial_is_opened_in_binary_mode(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_binary = 1 << 30
    monkeypatch.setattr(os, "O_BINARY", fake_binary, raising=False)
    run = make_run(s3, tmp_path, small_ranges, no_sleep)
    partial = run.dest.with_name("seg.mp4.partial")
    flags_seen: list[int] = []
    real_open = os.open

    def opened(path: object, flags: int, *args: object, **kwargs: object) -> int:
        if Path(str(path)) == partial:
            flags_seen.append(flags)
        return real_open(path, flags & ~fake_binary, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", opened)
    run.go()
    assert len(flags_seen) == 1
    assert flags_seen[0] & fake_binary


def test_a_finished_download_does_not_block_the_next_one_to_the_same_destination(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, small_ranges, no_sleep)
    run.go()
    s3.add_generated_object(KEY, small_ranges, SEED)
    run.go()
    assert run.dest.read_bytes() == synthetic_bytes(SEED, 0, run.size)
    assert not run.dest.with_name("seg.mp4.partial").exists()


def test_every_ranged_get_carries_if_match(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = make_run(s3, tmp_path, 3 * small_ranges, no_sleep)
    real_get = run.client.get_range
    seen: list[str] = []

    def get_range(key: str, start: int, end: int, **kwargs: object) -> object:
        seen.append(str(kwargs["if_match"]))
        return real_get(key, start, end, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(run.client, "get_range", get_range)
    run.go()
    assert len(seen) == 3
    assert len(set(seen)) == 1 and seen[0]


def test_a_dropped_connection_resumes_that_range(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    size = 3 * small_ranges
    run = make_run(s3, tmp_path, size, no_sleep)
    s3.inject(method="GET", path_contains=KEY, kind="drop", after_bytes=MIB, times=2)
    result = run.go()
    assert result.sha256 == synthetic_sha256(SEED, size)
    assert run.dest.read_bytes() == synthetic_bytes(SEED, 0, run.size)
    assert s3.count("GET", KEY) == 3 + 2
    assert len(no_sleep) == 2


def test_a_server_error_on_a_range_is_retried(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 2 * small_ranges, no_sleep)
    s3.inject(method="GET", path_contains=KEY, kind="status", status=503, times=1)
    run.go()
    assert run.dest.read_bytes() == synthetic_bytes(SEED, 0, run.size)


def test_a_range_that_keeps_dropping_fails_without_ack_or_delete(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 2 * small_ranges, no_sleep)
    s3.inject(method="GET", path_contains=KEY, kind="drop", after_bytes=MIB, times=50)
    with pytest.raises(DownloadRangeFailed):
        run.go()
    assert not run.dest.exists()
    assert not run.dest.with_name("seg.mp4.partial").exists()
    assert run.acked == []
    assert run.deleted == []
    assert KEY in s3.objects


def test_max_bytes_and_size_mismatch_are_refused_before_any_write(
    s3: FakeS3Server, tmp_path: Path, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 3 * MIB, no_sleep)
    with pytest.raises(DownloadObjectRejected):
        run.go(max_bytes=3 * MIB - 1)
    with pytest.raises(DownloadObjectRejected):
        run.go(expected_size=3 * MIB + 1)
    assert not run.dest.parent.exists() or list(run.dest.parent.iterdir()) == []
    assert s3.count("GET", KEY) == 0
    assert run.acked == [] and run.deleted == []


def test_a_callers_reserve_replaces_the_usual_one(
    s3: FakeS3Server, tmp_path: Path, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 5 * MIB, no_sleep)
    reserve = 3 * DISK_RESERVE_BYTES
    with pytest.raises(DownloadPaused) as caught:
        run.go(free_bytes=lambda _p: 5 * MIB + reserve - 1, plan=FetchPlan(reserve_bytes=reserve))
    assert caught.value.need_bytes == 5 * MIB + reserve
    run.go(free_bytes=lambda _p: 5 * MIB + reserve, plan=FetchPlan(reserve_bytes=reserve))
    assert run.dest.stat().st_size == 5 * MIB


def test_a_missing_object_is_refused(
    s3: FakeS3Server, tmp_path: Path, no_sleep: list[float]
) -> None:
    run = Run(s3, tmp_path / "media" / "seg.mp4", MIB, no_sleep)
    with pytest.raises(DownloadObjectRejected):
        run.go()


def test_cancel_between_ranges_removes_the_partial(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 4 * small_ranges, no_sleep)
    polls: list[int] = []

    def cancel() -> bool:
        polls.append(1)
        return len(polls) > 1

    with pytest.raises(DownloadCancelled):
        run.go(cancel=cancel)
    assert not run.dest.exists()
    assert not run.dest.with_name("seg.mp4.partial").exists()
    assert run.acked == [] and run.deleted == []


def test_preflight_pauses_when_free_space_is_below_size_plus_reserve(
    s3: FakeS3Server, tmp_path: Path, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 5 * MIB, no_sleep)
    free = 5 * MIB + DISK_RESERVE_BYTES - 1
    with pytest.raises(DownloadPaused) as caught:
        run.go(free_bytes=lambda _p: free)
    assert caught.value.code == "download_paused_disk_full"
    assert caught.value.need_bytes == 5 * MIB + DISK_RESERVE_BYTES
    assert caught.value.free_bytes == free
    assert list(run.dest.parent.iterdir()) == []
    assert s3.count("GET", KEY) == 0
    assert run.acked == [] and run.deleted == []
    assert KEY in s3.objects


def test_preflight_passes_with_exactly_size_plus_reserve(
    s3: FakeS3Server, tmp_path: Path, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 5 * MIB, no_sleep)
    run.go(free_bytes=lambda _p: 5 * MIB + DISK_RESERVE_BYTES)
    assert run.dest.exists()


def test_disk_full_mid_write_pauses_and_leaves_the_project_untouched(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path / "project"
    (project / "artifacts").mkdir(parents=True)
    (project / "episode.sharecut").write_text('{"clips": []}')
    (project / "artifacts" / "note.txt").write_text("keep me")
    before = tree_hash(project)
    run = make_run(s3, tmp_path, 4 * small_ranges, no_sleep)
    partial = run.dest.with_name("seg.mp4.partial")
    real_write = os.write
    writes: list[int] = []

    def write(fd: int, data: object) -> int:
        if partial.exists() and os.fstat(fd).st_ino == partial.stat().st_ino:
            writes.append(1)
            if len(writes) > 1:
                raise OSError(errno.ENOSPC, "No space left on device")
        return real_write(fd, data)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "write", write)
    with pytest.raises(DownloadPaused) as caught:
        run.go()
    assert caught.value.code == "download_paused_disk_full"
    assert not partial.exists()
    assert not run.dest.exists()
    assert run.acked == []
    assert run.deleted == []
    assert KEY in s3.objects
    assert tree_hash(project) == before

    monkeypatch.undo()
    monkeypatch.setattr(sd, "RANGE_BYTES", small_ranges)
    result = run.go()
    assert result.path.read_bytes() == synthetic_bytes(SEED, 0, run.size)
    assert len(run.acked) == 1


def test_a_quota_error_counts_as_disk_full(
    s3: FakeS3Server,
    tmp_path: Path,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = make_run(s3, tmp_path, MIB, no_sleep)

    def write(_fd: int, _data: object) -> int:
        raise OSError(errno.EDQUOT, "Disk quota exceeded")

    monkeypatch.setattr(os, "write", write)
    with pytest.raises(DownloadPaused):
        run.go()
    assert not run.dest.with_name("seg.mp4.partial").exists()


def test_another_write_error_is_not_a_pause(
    s3: FakeS3Server,
    tmp_path: Path,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = make_run(s3, tmp_path, MIB, no_sleep)

    def write(_fd: int, _data: object) -> int:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(os, "write", write)
    with pytest.raises(OSError) as caught:
        run.go()
    assert not isinstance(caught.value, CodedError)
    assert not run.dest.with_name("seg.mp4.partial").exists()
    assert run.deleted == []


def test_the_service_never_reaches_for_project_or_decode_caches() -> None:
    source = Path(sd.__file__).read_text()
    for name in ("pcm_cache", "decode_memo", "ProjectWorkspace", "project.io"):
        assert name not in source


RSS_WORKER = Path(__file__).with_name("rss_download_worker.py")

RSS_LIMIT_BYTES = 300 * 10**6


def run_rss_worker(server: FakeS3Server, tmp_path: Path, size: int) -> dict[str, object]:
    server.add_generated_object(KEY, size, SEED)
    sha = synthetic_sha256(SEED, size)
    done = subprocess.run(
        [
            sys.executable,
            str(RSS_WORKER),
            server.endpoint_url,
            KEY,
            str(size),
            sha,
            str(tmp_path / "out.mp4"),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=900,
    )
    report: dict[str, object] = json.loads(done.stdout.strip().splitlines()[-1])
    assert report["sha256"] == sha
    assert (tmp_path / "out.mp4").stat().st_size == size
    return report


def test_host_memory_stays_under_300_mb_for_a_multi_range_download(
    s3: FakeS3Server, tmp_path: Path
) -> None:
    report = run_rss_worker(s3, tmp_path, 5 * 64 * MIB + MIB)
    assert int(report["peak_bytes"]) < RSS_LIMIT_BYTES, report  # type: ignore[call-overload]


@pytest.mark.slow
@pytest.mark.skipif(
    not os.environ.get("PODCAST_TEST_LARGE_DOWNLOAD_GIB"),
    reason="set PODCAST_TEST_LARGE_DOWNLOAD_GIB (for example 1 or 4)",
)
def test_host_memory_stays_under_300_mb_for_a_large_object(tmp_path: Path) -> None:
    gib = float(os.environ.get("PODCAST_TEST_LARGE_DOWNLOAD_GIB", "1"))
    with FakeS3Server("s3", keep_object_bytes=False) as server:
        report = run_rss_worker(server, tmp_path, int(gib * 1024**3))
    assert int(report["peak_bytes"]) < RSS_LIMIT_BYTES, report  # type: ignore[call-overload]


def test_is_disk_full_names_only_space_and_quota_errors() -> None:
    from podcast_mcp.util.write_failure import is_disk_full

    assert is_disk_full(OSError(errno.ENOSPC, "full"))
    assert is_disk_full(OSError(errno.EDQUOT, "quota"))
    assert not is_disk_full(OSError(errno.EACCES, "denied"))
    assert not is_disk_full(RuntimeError("full"))


def _partial(run: Run) -> Path:
    return run.dest.with_name("seg.mp4.partial")


def _interrupted(run: Run, small_ranges: int, ranges: int) -> Path:
    """Cancel a resumable download once *ranges* whole ranges are written."""
    written = _partial(run)

    def cancel() -> bool:
        return written.exists() and written.stat().st_size >= ranges * small_ranges

    with pytest.raises(DownloadCancelled):
        run.go(resume=True, cancel=cancel)
    assert written.stat().st_size == ranges * small_ranges
    run.server.get_order.clear()
    return written


def _exact(run: Run, seed: str = SEED) -> None:
    assert run.dest.read_bytes() == synthetic_bytes(seed, 0, run.size)
    assert list(run.dest.parent.iterdir()) == [run.dest]


@pytest.mark.parametrize("failure", ["cancel", "drop"])
def test_an_interrupted_download_goes_on_where_it_stopped(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
    failure: str,
) -> None:
    run = make_run(s3, tmp_path, 4 * small_ranges + 7, no_sleep)
    etag = s3.objects[KEY].etag
    real_get = run.client.get_range
    if failure == "cancel":
        _interrupted(run, small_ranges, 2)
    else:

        def dropping(key: str, start: int, end: int, **kwargs: object) -> object:
            if start >= 2 * small_ranges:
                raise RangeReadError("gone")
            return real_get(key, start, end, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(run.client, "get_range", dropping)
        with pytest.raises(DownloadRangeFailed):
            run.go(resume=True)
        assert _partial(run).stat().st_size == 2 * small_ranges
        assert run.deleted == [] and run.acked == []
        s3.get_order.clear()
    matches: list[str] = []

    def seen(key: str, start: int, end: int, **kwargs: object) -> object:
        matches.append(str(kwargs["if_match"]))
        return real_get(key, start, end, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(run.client, "get_range", seen)
    result = run.go(resume=True)
    assert result.sha256 == synthetic_sha256(SEED, run.size)
    assert sorted(s3.get_order) == [i * small_ranges for i in (2, 3, 4)]
    assert matches == [f'"{etag}"'] * 3
    assert run.deleted == [KEY]
    _exact(run)


# Where a killed process can leave the partial, against ranges of R and an object of 4R + 7.
@pytest.mark.parametrize(
    ("ranges", "extra", "resumed_at"),
    [
        (0, 0, 0),
        (0, 1, 0),
        (1, -1, 0),
        (1, 0, 1),
        (1, 1, 1),
        (2, 12_345, 2),
        (4, 0, 4),
        (4, 6, 4),
        (4, 7, None),
        (4, 8, 0),
    ],
)
def test_a_partial_is_cut_to_a_whole_range(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    ranges: int,
    extra: int,
    resumed_at: int | None,
) -> None:
    run = make_run(s3, tmp_path, 4 * small_ranges + 7, no_sleep)
    partial = _interrupted(run, small_ranges, 1)
    length = ranges * small_ranges + extra
    partial.write_bytes(synthetic_bytes(SEED, 0, length))
    run.go(resume=True)
    expected = [] if resumed_at is None else list(range(resumed_at, 5))
    assert sorted(s3.get_order) == [i * small_ranges for i in expected]
    _exact(run)


def test_a_changed_object_starts_over(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    size = 3 * small_ranges
    run = make_run(s3, tmp_path, size, no_sleep, seed="before")
    with pytest.raises(DownloadCancelled):
        run.go(
            resume=True,
            expected_sha256=synthetic_sha256("before", size),
            cancel=lambda: _partial(run).exists() and _partial(run).stat().st_size > 0,
        )
    s3.add_generated_object(KEY, size, SEED)
    s3.get_order.clear()
    run.go(resume=True)
    assert sorted(s3.get_order) == [0, small_ranges, 2 * small_ranges]
    _exact(run)


def test_an_object_that_changes_under_a_resume_drops_the_partial(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = make_run(s3, tmp_path, 3 * small_ranges, no_sleep)
    _interrupted(run, small_ranges, 1)
    real_get = run.client.get_range

    def swapped(key: str, start: int, end: int, **kwargs: object) -> object:
        old = s3.objects[key]
        s3.objects[key] = StoredObject(old.size, "changedetag", old.sha256_hex, None, old.seed)
        return real_get(key, start, end, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(run.client, "get_range", swapped)
    with pytest.raises(DownloadObjectChanged):
        run.go(resume=True)
    assert list(run.dest.parent.iterdir()) == []
    assert KEY in s3.objects and run.deleted == []


def test_a_damaged_partial_is_fetched_again_from_zero_and_the_object_stays(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 3 * small_ranges, no_sleep)
    partial = _interrupted(run, small_ranges, 2)
    with partial.open("r+b") as handle:
        handle.write(b"\xff" * 16)
    run.go(resume=True)
    assert sorted(s3.get_order) == sorted([2 * small_ranges, 0, small_ranges, 2 * small_ranges])
    assert run.deleted == [KEY]
    assert len(run.acked) == 1
    _exact(run)


def test_an_object_that_is_bad_is_deleted_only_after_a_fetch_from_zero(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 3 * small_ranges, no_sleep)
    _interrupted(run, small_ranges, 2)
    with pytest.raises(DownloadHashMismatch):
        run.go(resume=True, expected_sha256="0" * 64)
    assert sorted(s3.get_order) == sorted([2 * small_ranges, 0, small_ranges, 2 * small_ranges])
    assert run.deleted == [KEY]
    assert list(run.dest.parent.iterdir()) == []


def test_without_an_etag_nothing_is_resumed(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    s3.omit_etag = True
    run = make_run(s3, tmp_path, 3 * small_ranges, no_sleep)
    _interrupted(run, small_ranges, 1)
    run.go(resume=True)
    assert sorted(s3.get_order) == [0, small_ranges, 2 * small_ranges]
    _exact(run)


def test_a_store_that_ignores_range_cannot_corrupt_a_resume(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 3 * small_ranges, no_sleep)
    partial = _interrupted(run, small_ranges, 1)
    s3.ignore_range = True
    with pytest.raises(DownloadRangeFailed):
        run.go(resume=True)
    assert partial.read_bytes() == synthetic_bytes(SEED, 0, small_ranges)
    assert not run.dest.exists()
    assert KEY in s3.objects and run.deleted == [] and run.acked == []


def test_a_store_that_cannot_be_asked_leaves_the_partial(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = make_run(s3, tmp_path, 3 * small_ranges, no_sleep)
    partial = _interrupted(run, small_ranges, 1)

    def offline(_key: str) -> None:
        raise ConnectionError("offline")

    monkeypatch.setattr(run.client, "head_object", offline)
    with pytest.raises(ConnectionError):
        run.go(resume=True)
    assert partial.stat().st_size == small_ranges


def test_the_disk_floor_counts_what_the_partial_already_holds(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 3 * small_ranges, no_sleep)
    partial = _interrupted(run, small_ranges, 2)
    partial.write_bytes(synthetic_bytes(SEED, 0, 2 * small_ranges + 99))
    # What is past the whole ranges is cut off before the free space is read.
    lengths: list[int] = []

    def exactly(_path: Path) -> int:
        lengths.append(partial.stat().st_size)
        return small_ranges + DISK_RESERVE_BYTES

    run.go(resume=True, free_bytes=exactly)
    assert lengths == [2 * small_ranges]
    _exact(run)


def test_a_download_paused_for_disk_space_gives_up_its_partial(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 3 * small_ranges, no_sleep)
    _interrupted(run, small_ranges, 2)
    with pytest.raises(DownloadPaused) as caught:
        run.go(resume=True, free_bytes=lambda _p: small_ranges + DISK_RESERVE_BYTES - 1)
    assert caught.value.need_bytes == small_ranges + DISK_RESERVE_BYTES
    assert list(run.dest.parent.iterdir()) == []
    assert s3.get_order == []


@pytest.mark.parametrize("error", [errno.ENOSPC, errno.EIO])
def test_a_resumable_download_gives_up_its_partial_when_the_disk_fails(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
    error: int,
) -> None:
    run = make_run(s3, tmp_path, 3 * small_ranges, no_sleep)
    _interrupted(run, small_ranges, 1)

    def write(_fd: int, _data: object) -> int:
        raise OSError(error, "failed")

    monkeypatch.setattr(os, "write", write)
    with pytest.raises(DownloadPaused if error == errno.ENOSPC else OSError):
        run.go(resume=True)
    assert list(run.dest.parent.iterdir()) == []


def test_a_cancel_while_the_partial_is_read_back_keeps_it(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float]
) -> None:
    run = make_run(s3, tmp_path, 3 * small_ranges, no_sleep)
    partial = _interrupted(run, small_ranges, 2)
    with pytest.raises(DownloadCancelled):
        run.go(resume=True, cancel=lambda: True)
    assert partial.stat().st_size == 2 * small_ranges
    assert s3.get_order == []


def test_a_second_resume_of_one_partial_is_refused_and_leaves_it(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = make_run(s3, tmp_path, 3 * small_ranges, no_sleep)
    partial = _interrupted(first, small_ranges, 1)
    second = Run(s3, first.dest, first.size, [])
    real_get = first.client.get_range
    refused: list[int] = []

    def held(key: str, start: int, end: int, **kwargs: object) -> object:
        if start == small_ranges and os.name == "posix":
            before = partial.read_bytes()
            with pytest.raises(DownloadBusy):
                second.go(resume=True)
            assert partial.read_bytes() == before
            refused.append(start)
        return real_get(key, start, end, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(first.client, "get_range", held)
    first.go(resume=True)
    assert refused == ([small_ranges] if os.name == "posix" else [])
    _exact(first)


@posix_only
@pytest.mark.parametrize("name", ["seg.mp4.partial", "seg.mp4.partial.meta"])
def test_a_link_where_the_partial_or_its_note_goes_is_not_followed(
    s3: FakeS3Server, tmp_path: Path, small_ranges: int, no_sleep: list[float], name: str
) -> None:
    run = make_run(s3, tmp_path, 2 * small_ranges, no_sleep)
    _interrupted(run, small_ranges, 1)
    elsewhere = tmp_path / "elsewhere"
    link = run.dest.with_name(name)
    elsewhere.write_bytes(link.read_bytes())
    before = elsewhere.read_bytes()
    link.unlink()
    link.symlink_to(elsewhere)
    run.go(resume=True)
    assert elsewhere.read_bytes() == before
    assert sorted(s3.get_order) == [0, small_ranges]
    _exact(run)


def test_the_resume_note_is_published_atomically(
    s3: FakeS3Server,
    tmp_path: Path,
    small_ranges: int,
    no_sleep: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = make_run(s3, tmp_path, 2 * small_ranges, no_sleep)
    note = run.dest.with_name("seg.mp4.partial.meta")
    replaces: list[tuple[Path, Path]] = []
    real_replace = os.replace

    def recording_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
        replaces.append((Path(src), Path(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(os, "replace", recording_replace)
    with pytest.raises(DownloadCancelled):
        run.go(resume=True, cancel=lambda: note.exists())

    assert len(replaces) == 1
    staged, target = replaces[0]
    assert target == note
    assert staged.parent == note.parent
    assert staged.name != note.name and staged.name.endswith(".tmp")
    assert not staged.exists()
    assert json.loads(note.read_text(encoding="utf-8")) == {
        "etag": f'"{s3.objects[KEY].etag}"',
        "size": run.size,
    }
    if os.name == "posix":
        assert (note.stat().st_mode & 0o777) == 0o600
    assert sorted(p.name for p in note.parent.iterdir()) == [
        "seg.mp4.partial",
        "seg.mp4.partial.meta",
    ]
