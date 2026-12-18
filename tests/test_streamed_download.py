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
from textwrap import dedent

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
    download_object_to_file,
)
from podcast_mcp.util.coded_error import CodedError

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
        return download_object_to_file(self.client, KEY, self.dest, **kwargs)  # type: ignore[arg-type]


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


RSS_WORKER = dedent(
    """
    import json
    import resource
    import sys
    import threading
    from pathlib import Path

    from podcast_mcp.config.runtime import ObjectStoreConfig
    from podcast_mcp.services.media.streamed_download import download_object_to_file
    from podcast_mcp.util.object_store import ObjectStoreClient

    endpoint, key, size, sha, dest = sys.argv[1:6]
    cfg = ObjectStoreConfig(endpoint, "auto", "fake-bucket", "fake-key", "fake-secret")

    def current_bytes():
        try:
            with open("/proc/self/status") as status:
                for line in status:
                    if line.startswith("VmRSS:"):
                        return int(line.split()[1]) * 1024
        except OSError:
            pass
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return peak if sys.platform == "darwin" else peak * 1024

    highest = [current_bytes()]
    stop = threading.Event()

    def sample():
        while not stop.wait(0.005):
            highest[0] = max(highest[0], current_bytes())

    sampler = threading.Thread(target=sample, daemon=True)
    sampler.start()

    result = download_object_to_file(
        ObjectStoreClient(cfg),
        key,
        Path(dest),
        expected_size=int(size),
        expected_sha256=sha,
        max_bytes=1 << 40,
        ack=lambda _r: None,
        free_bytes=lambda _p: 1 << 60,
    )
    stop.set()
    sampler.join()
    print(json.dumps({"sha256": result.sha256, "peak_bytes": max(highest[0], current_bytes())}))
    """
)

RSS_LIMIT_BYTES = 300 * 10**6


def run_rss_worker(server: FakeS3Server, tmp_path: Path, size: int) -> dict[str, object]:
    server.add_generated_object(KEY, size, SEED)
    sha = synthetic_sha256(SEED, size)
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            RSS_WORKER,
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
