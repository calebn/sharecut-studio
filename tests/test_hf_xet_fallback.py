"""A child that fails with a hf_xet error falls back to plain HTTP; nothing else does (#1998)."""

from __future__ import annotations

import errno
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from filelock import Timeout
from tests.polling import wait_for
from tests.test_hf_fetch_child import PIN, _payload_pin, _stub

from podcast_mcp.services.pipeline.install_failure import classify
from podcast_mcp.util import hf_fetch_child, model_manifest, process
from podcast_mcp.util.asset_sources import DownloadProgress
from podcast_mcp.util.host_platform import LINUX, MACOS, WINDOWS, HostPlatform, using
from podcast_mcp.util.model_manifest import (
    HubChildError,
    PinnedSnapshot,
    download_pinned_snapshot,
)
from podcast_mcp.util.progress import CancelledProgress

SHA = "c" * 64
HOUR = 3600.0
MARGIN = 120.0


@pytest.fixture(autouse=True)
def _child_mode(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("PODCAST_HF_IN_PROCESS", raising=False)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(model_manifest, "_POLL_SEC", 0.05)
    monkeypatch.setattr(model_manifest, "_dry_run_total", lambda *_a: 100)


REAL_XET_MESSAGE = (
    "Task error: File reconstruction error: CAS Client Error: Request error: HTTP status "
    "client error (401 Unauthorized), domain: "
    "https://cas-server.xethub.hf.co/v2/reconstructions/dc8d6759b5ee4be73e674a434ac73432b4cbc5027e8c2d86a24acda5e332001f"
)
"""Verbatim from huggingface_hub 2.4.0 + hf_xet when the Xet token is refused: a plain
``RuntimeError`` raised by ``session.new_file_download_group`` (no hf_xet frame, no hf_xet class)."""

XET_REMOTE_STORAGE = (
    "Task error: File reconstruction error: CAS Client Error: Request error: "
    "HTTP status server error (507 Insufficient Storage): No space left on device (os error 28)"
)


class XetAuthenticationError(Exception):
    """Looks like the hf_xet error a blocked Xet host raises."""


XetAuthenticationError.__module__ = "hf_xet"


class XetFoo(ValueError):
    """Named like a Xet class but defined here and wrapping an unrelated error type."""


class _FromHfXet(RuntimeError):
    pass


_FromHfXet.__module__ = "hf_xet.errors"


# ---- describe() -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("make", "kind", "xet"),
    [
        (lambda: XetAuthenticationError("blocked"), "network", True),
        (lambda: _FromHfXet("data processing error"), "network", True),
        (lambda: RuntimeError(REAL_XET_MESSAGE), "network", True),
        (lambda: RuntimeError("Task error: worker panicked"), "network", True),
        (lambda: RuntimeError("File reconstruction error: x"), "network", True),
        (lambda: RuntimeError("CAS Client Error: x"), "network", True),
        (lambda: RuntimeError("Data processing error: x"), "network", True),
        (lambda: XetFoo("wraps a bug"), "other", False),
        (lambda: RuntimeError("the Task error: is mid-message"), "other", False),
        (lambda: ValueError(REAL_XET_MESSAGE), "other", False),
        (lambda: RuntimeError("a bug"), "other", False),
        (lambda: ValueError("a bug"), "other", False),
        (lambda: ConnectionResetError("reset"), "network", False),
    ],
    ids=[
        "xet-class-name",
        "hf_xet-module",
        "real-message",
        "task-error",
        "reconstruction-error",
        "cas-error",
        "data-processing-error",
        "xet-named-value-error",
        "prefix-mid-message",
        "value-error-with-real-message",
        "runtime-error",
        "value-error",
        "plain-network",
    ],
)
def test_describe_marks_only_xet_class_failures(
    make: Callable[[], BaseException], kind: str, xet: bool
) -> None:
    line = hf_fetch_child.describe(make())

    assert (line["kind"], line["xet"]) == (kind, xet)


def test_describe_finds_a_status_wrapped_in_local_entry_not_found_via_cause() -> None:
    from huggingface_hub.errors import LocalEntryNotFoundError
    from tests.test_hf_fetch_child import _http_error

    try:
        raise LocalEntryNotFoundError("listing failed") from _http_error(404)
    except LocalEntryNotFoundError as exc:
        line = hf_fetch_child.describe(exc)

    assert (line["kind"], line["status"], line["xet"]) == ("http", 404, False)


def test_describe_keeps_disk_and_http_ahead_of_the_xet_rule() -> None:
    class XetDisk(OSError):
        pass

    line = hf_fetch_child.describe(XetDisk(errno.ENOSPC, "full"))

    assert (line["kind"], line["xet"]) == ("disk", False)


# ---- fallback on an hf_xet child failure ----------------------------------------------


def _xet_child(message: str) -> str:
    return (
        "import json, sys\n"
        "from podcast_mcp.util import hf_fetch_child\n"
        f"line = hf_fetch_child.describe(RuntimeError({message!r}))\n"
        "sys.stderr.write('xet-stderr-marker\\n')\n"
        "print(json.dumps(line)); sys.exit(1)\n"
    )


XET_CHILD = _xet_child(REAL_XET_MESSAGE)


def _hub(monkeypatch: pytest.MonkeyPatch, root: Path, *, report: int = 0) -> list[dict[str, Any]]:
    """An in-process hub; ``report`` bytes go through the progress bar like a real download."""
    import huggingface_hub

    calls: list[dict[str, Any]] = []

    def fake(*_args: object, **kwargs: Any) -> str:
        calls.append(dict(kwargs))
        if report and "tqdm_class" in kwargs:
            bar = kwargs["tqdm_class"](total=100, unit="B", desc="Reconstructing", initial=0)
            bar.update(report)
        root.mkdir(parents=True, exist_ok=True)
        (root / "model.bin").write_bytes(b"model")
        return str(root)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake)
    return calls


@pytest.mark.parametrize("message", [REAL_XET_MESSAGE, XET_REMOTE_STORAGE], ids=["401", "507"])
def test_a_xet_error_before_any_bytes_falls_back_and_succeeds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture, message: str
) -> None:
    calls = _hub(monkeypatch, tmp_path / "snap")
    _stub(monkeypatch, _xet_child(message))

    with caplog.at_level("WARNING", logger=model_manifest.logger.name):
        path, mismatch = download_pinned_snapshot(
            _payload_pin(), tmp_path / "hub", on_progress=lambda _p: None
        )

    assert mismatch is None
    assert path == tmp_path / "snap"
    assert len(calls) == 1
    assert "xet-stderr-marker" in caplog.text
    assert not list((tmp_path / "hub").glob(".fetch-child-*"))


@pytest.mark.parametrize("force", [True, False])
def test_the_fallback_gets_the_same_force_download(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, force: bool
) -> None:
    calls = _hub(monkeypatch, tmp_path / "snap")
    _stub(monkeypatch, XET_CHILD)

    download_pinned_snapshot(_payload_pin(), tmp_path / "hub", force=force)

    assert [c["force_download"] for c in calls] == [force]


def test_the_fallback_runs_with_xet_turned_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import huggingface_hub
    from huggingface_hub import constants

    seen: list[object] = []

    def fake(*_a: object, **_k: object) -> str:
        seen.append(constants.HF_HUB_DISABLE_XET)
        root = tmp_path / "snap"
        root.mkdir(exist_ok=True)
        (root / "model.bin").write_bytes(b"model")
        return str(root)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake)
    _stub(monkeypatch, XET_CHILD)

    download_pinned_snapshot(_payload_pin(), tmp_path / "hub")

    assert seen == [True]
    assert model_manifest._plain_http_depth == 0


def _blob_child(then: str, *, size: int = 4) -> str:
    """Child code: complete a small blob in ``blobs/`` (a config over plain HTTP), then ``then``."""
    return (
        "import json, pathlib, sys\n"
        "from podcast_mcp.util import hf_fetch_child\n"
        "cache = json.load(open(sys.argv[1]))['cache_dir']\n"
        "blobs = pathlib.Path(cache) / 'models--acme--model' / 'blobs'\n"
        "blobs.mkdir(parents=True, exist_ok=True)\n"
        f"(blobs / {SHA!r}).write_bytes(b'x' * {size})\n" + then
    )


XET_AFTER_BLOB = (
    f"print(json.dumps(hf_fetch_child.describe(RuntimeError({REAL_XET_MESSAGE!r}))))\nsys.exit(1)\n"
)
NETWORK_AFTER_BLOB = (
    "print(json.dumps(hf_fetch_child.describe(ConnectionResetError('reset'))))\nsys.exit(1)\n"
)


def test_a_xet_failure_after_small_blobs_still_falls_back_and_succeeds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pin = _payload_pin()
    cache = tmp_path / "hub"
    calls = _hub(monkeypatch, tmp_path / "snap")
    _stub(monkeypatch, _blob_child(XET_AFTER_BLOB))

    path, mismatch = download_pinned_snapshot(pin, cache, on_progress=lambda _p: None)

    assert (path, mismatch) == (tmp_path / "snap", None)
    assert len(calls) == 1
    assert (model_manifest._blobs_dir(pin, cache) / SHA).read_bytes() == b"x" * 4


def test_a_plain_network_failure_after_small_blobs_never_falls_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _hub(monkeypatch, tmp_path / "snap")
    _stub(monkeypatch, _blob_child(NETWORK_AFTER_BLOB))

    with pytest.raises(HubChildError) as raised:
        download_pinned_snapshot(_payload_pin(), tmp_path / "hub", on_progress=lambda _p: None)

    assert (raised.value.kind, raised.value.xet) == ("network", False)
    assert calls == []


def test_a_plain_network_failure_with_no_bytes_never_falls_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _hub(monkeypatch, tmp_path / "snap")
    _stub(monkeypatch, _blob_child(NETWORK_AFTER_BLOB, size=0))

    with pytest.raises(HubChildError):
        download_pinned_snapshot(_payload_pin(), tmp_path / "hub")

    assert calls == []


def test_a_xet_error_that_surfaces_anyway_has_the_network_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import huggingface_hub

    def fail(*_a: object, **_k: object) -> str:
        raise HubChildError("network", "XetAuthenticationError: blocked", xet=True)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fail)
    _stub(monkeypatch, XET_CHILD)

    with pytest.raises(HubChildError) as raised:
        download_pinned_snapshot(_payload_pin(), tmp_path / "hub")

    failure = classify(raised.value, label="Whisper tiny.en", fix="podcast bootstrap")
    assert failure is not None
    assert failure.kind == "network"
    assert "Couldn't reach" in failure.plain


@pytest.mark.parametrize(
    "payload",
    [
        {"error": "GatedRepoError", "status": 403, "message": "m", "kind": "http", "xet": False},
        {"error": "OSError", "status": None, "message": "m", "kind": "disk", "errno": 28},
        {"error": "E", "status": 404, "message": "m", "kind": "http", "xet": True},
    ],
    ids=["http-403", "disk-enospc", "http-even-if-marked-xet"],
)
def test_http_and_disk_errors_do_not_fall_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: dict[str, Any]
) -> None:
    calls = _hub(monkeypatch, tmp_path / "snap")
    _stub(monkeypatch, f"import json,sys; print(json.dumps({payload!r})); sys.exit(1)")

    with pytest.raises(HubChildError) as raised:
        download_pinned_snapshot(PIN, tmp_path / "hub", on_progress=lambda _p: None)

    assert raised.value.kind == payload["kind"]
    assert calls == []


def test_a_force_mismatch_fetch_spawns_the_child_once_before_falling_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _hub(monkeypatch, tmp_path / "snap")
    pin = PinnedSnapshot("acme/model", "a" * 40, (("model.bin", "0" * 64),))  # never matches
    _stub(monkeypatch, XET_CHILD)
    spawned: list[Any] = []
    real = process.popen

    def recording(*args: Any, **kwargs: Any) -> Any:
        spawned.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(process, "popen", recording)

    _path, mismatch = download_pinned_snapshot(pin, tmp_path / "hub")

    assert mismatch is not None
    assert [c["force_download"] for c in calls] == [False, True]
    assert len(spawned) == 1


def test_cancel_during_the_fallback_is_honoured_while_the_hub_is_paused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import threading

    import huggingface_hub

    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    outcome: list[str] = []
    snap = tmp_path / "snap"

    def paused_hub(*_a: object, **kwargs: Any) -> str:
        bar = kwargs["tqdm_class"](total=100, unit="B", desc="Reconstructing", initial=0)
        started.set()
        release.wait(10)
        try:
            bar.update(5)  # the next byte after the pause: stops here once Cancel was raised
            snap.mkdir(exist_ok=True)
            (snap / "model.bin").write_bytes(b"model")
            outcome.append("completed")
        except CancelledProgress:
            outcome.append("stopped")
        finally:
            finished.set()
        return str(snap)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", paused_hub)
    _stub(monkeypatch, XET_CHILD)

    def sink(_progress: DownloadProgress) -> None:
        if started.is_set():
            raise CancelledProgress("cancel")

    pin = _payload_pin()
    cache = tmp_path / "hub"
    contender = model_manifest._snapshot_download_lock(pin, cache)
    try:
        t0 = time.monotonic()
        with pytest.raises(CancelledProgress):
            download_pinned_snapshot(pin, cache, on_progress=sink)
        assert time.monotonic() - t0 < 5.0
        assert not release.is_set()
        with pytest.raises(Timeout), contender.acquire(timeout=0):
            pass
    finally:
        release.set()
    assert finished.wait(5.0)
    assert outcome == ["stopped"]
    assert not (snap / "model.bin").exists()
    assert wait_for(lambda: model_manifest._plain_http_depth == 0, timeout=5.0)
    with contender.acquire(timeout=5.0):
        pass


def test_cancel_during_the_size_lookup_keeps_the_lease_until_the_probe_exits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import threading

    import huggingface_hub

    caller = threading.current_thread()
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    cancelled = CancelledProgress("cancel while reading size")

    def paused_probe(*_args: object) -> int:
        started.set()
        try:
            assert release.wait(5.0), "the caller did not cancel while the size lookup was pending"
            return 100
        finally:
            finished.set()

    def unexpected_transfer(*_args: object, **_kwargs: object) -> None:
        pytest.fail("the cancelled install must not start a file transfer")

    def cancel(progress: DownloadProgress) -> None:
        assert started.wait(5.0)
        assert threading.current_thread() is caller
        assert progress == DownloadProgress(0, None)
        raise cancelled

    monkeypatch.setattr(model_manifest, "_dry_run_total", paused_probe)
    monkeypatch.setattr(model_manifest, "_child_allowed", lambda: True)
    monkeypatch.setattr(model_manifest, "_run_child", unexpected_transfer)
    monkeypatch.setattr(huggingface_hub, "snapshot_download", unexpected_transfer)

    pin = _payload_pin()
    cache = tmp_path / "hub"
    contender = model_manifest._snapshot_download_lock(pin, cache)
    try:
        with pytest.raises(CancelledProgress) as raised:
            download_pinned_snapshot(pin, cache, on_progress=cancel)
        assert raised.value is cancelled
        assert not finished.is_set()
        with pytest.raises(Timeout), contender.acquire(timeout=0):
            pass
    finally:
        release.set()
    with contender.acquire(timeout=5.0):
        assert finished.is_set()


def test_waiting_for_the_same_cache_and_repo_is_cancellable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache = tmp_path / "hub"
    pin = _payload_pin()
    next_revision = PinnedSnapshot(pin.hf_repo, "b" * 40, pin.file_sha256)
    another_repo = PinnedSnapshot("acme/other", pin.revision, pin.file_sha256)

    def unexpected_probe(*_args: Any) -> None:
        pytest.fail("the waiting caller must not reach the Hub")

    def cancel(progress: DownloadProgress) -> None:
        assert progress == DownloadProgress(0, None)
        raise CancelledProgress("cancel while waiting")

    monkeypatch.setattr(model_manifest, "_dry_run_total", unexpected_probe)
    with model_manifest._hold_snapshot_download(pin, cache, None):
        # A different ref of the same repository and an alias of the cache are still shared.
        with pytest.raises(CancelledProgress, match="cancel while waiting"):
            download_pinned_snapshot(next_revision, cache / ".." / "hub", on_progress=cancel)
        with model_manifest._snapshot_download_lock(another_repo, cache):
            pass
        with model_manifest._snapshot_download_lock(pin, tmp_path / "other-cache"):
            pass


def test_a_force_refetch_after_the_fallback_still_honours_cancel_on_a_paused_hub(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The mismatch refetch (``fetch(True)``) runs plain HTTP with no child: it needs the heartbeat too."""
    import threading

    import huggingface_hub

    release = threading.Event()
    calls: list[bool] = []
    snap = tmp_path / "snap"
    pin = PinnedSnapshot("acme/model", "a" * 40, (("model.bin", "0" * 64),))  # never matches

    def hub(*_a: object, **kwargs: Any) -> str:
        calls.append(bool(kwargs["force_download"]))
        snap.mkdir(exist_ok=True)
        (snap / "model.bin").write_bytes(b"model")
        if kwargs["force_download"]:
            release.wait(10)  # the paused hub: no byte, so no bar update
        return str(snap)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", hub)
    _stub(monkeypatch, XET_CHILD)

    def sink(_progress: DownloadProgress) -> None:
        if calls == [False, True]:
            raise CancelledProgress("cancel")

    try:
        t0 = time.monotonic()
        with pytest.raises(CancelledProgress):
            download_pinned_snapshot(pin, tmp_path / "hub", on_progress=sink)
        assert time.monotonic() - t0 < 5.0
        assert not release.is_set()
    finally:
        release.set()
    assert wait_for(lambda: model_manifest._plain_http_depth == 0, timeout=5.0)


def test_a_keyboard_interrupt_in_join_stops_the_worker_at_its_next_update(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import threading

    started, release, outcome = threading.Event(), threading.Event(), []
    stop = model_manifest._Stop()
    report = model_manifest._MonotonicProgress(lambda _p: None, 100)
    guarded = stop.guard(report)

    def download() -> Path:
        started.set()
        release.wait(10)
        try:
            guarded(DownloadProgress(5, 100))  # the next byte after the pause
            outcome.append("completed")
        except KeyboardInterrupt:
            outcome.append("stopped")
        return Path()

    real_join = threading.Thread.join

    def interrupted(self: threading.Thread, timeout: float | None = None) -> None:
        if self.name == "plain-http-fallback" and started.wait(5.0):
            raise KeyboardInterrupt
        real_join(self, timeout)

    monkeypatch.setattr(threading.Thread, "join", interrupted)
    worker_done = threading.Event()

    def call() -> Path:
        try:
            return download()
        finally:
            worker_done.set()

    try:
        pin = _payload_pin()
        with pytest.raises(KeyboardInterrupt):
            with model_manifest._hold_snapshot_download(pin, tmp_path, None) as lease:
                model_manifest._run_with_heartbeat(call, report, stop, lease)
        assert isinstance(stop.error, KeyboardInterrupt)
    finally:
        release.set()
    assert worker_done.wait(5.0)
    assert outcome == ["stopped"]


@pytest.mark.parametrize("position", ["before-launch", "before-admission", "after-admission"])
def test_a_keyboard_interrupt_during_worker_start_releases_the_repository_lock(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, position: str
) -> None:
    import threading

    admitted, release, finished = threading.Event(), threading.Event(), threading.Event()
    real_start, real_run = threading.Thread.start, threading.Thread.run

    def interrupted_start(thread: threading.Thread) -> None:
        if thread.name != "plain-http-fallback":
            real_start(thread)
            return
        if position != "before-launch":
            real_start(thread)
            if position == "after-admission":
                assert admitted.wait(5.0)
        raise KeyboardInterrupt

    def run(thread: threading.Thread) -> None:
        if thread.name != "plain-http-fallback":
            real_run(thread)
            return
        try:
            if position == "before-admission":
                assert release.wait(5.0)
            real_run(thread)
        finally:
            finished.set()

    def download() -> Path:
        admitted.set()
        assert release.wait(5.0)
        return tmp_path

    monkeypatch.setattr(threading.Thread, "start", interrupted_start)
    monkeypatch.setattr(threading.Thread, "run", run)
    pin = _payload_pin()
    contender = model_manifest._snapshot_download_lock(pin, tmp_path)
    stop = model_manifest._Stop()
    report = model_manifest._MonotonicProgress(lambda _p: None, 100)
    try:
        with (
            pytest.raises(KeyboardInterrupt),
            model_manifest._hold_snapshot_download(pin, tmp_path, None) as lease,
        ):
            model_manifest._run_with_heartbeat(download, report, stop, lease)
        if position == "after-admission":
            with pytest.raises(Timeout), contender.acquire(timeout=0):
                pass
        else:
            with contender.acquire(timeout=0):
                pass
    finally:
        release.set()
    if position != "before-launch":
        assert finished.wait(5.0)
    assert admitted.is_set() == (position == "after-admission")
    with contender.acquire(timeout=0):
        pass
    assert isinstance(stop.error, KeyboardInterrupt)


def test_a_child_that_left_no_result_falls_back_but_a_force_refetch_may_spawn_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Only a real Xet failure turns the child off for the rest of the download."""
    calls = _hub(monkeypatch, tmp_path / "snap")
    pin = PinnedSnapshot("acme/model", "a" * 40, (("model.bin", "0" * 64),))  # never matches
    _stub(monkeypatch, "import sys; sys.exit(3)")
    spawned: list[Any] = []
    real = process.popen

    def recording(*args: Any, **kwargs: Any) -> Any:
        spawned.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(process, "popen", recording)

    download_pinned_snapshot(pin, tmp_path / "hub")

    assert [c["force_download"] for c in calls] == [False, True]
    assert len(spawned) == 2


def test_the_fallback_progress_never_goes_backwards_after_the_child_showed_bytes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _hub(monkeypatch, tmp_path / "snap", report=20)
    _stub(monkeypatch, _blob_child(XET_AFTER_BLOB, size=50))
    events: list[int] = []

    download_pinned_snapshot(
        _payload_pin(), tmp_path / "hub", on_progress=lambda p: events.append(p.bytes)
    )

    assert events[0] == 0
    assert 50 in events
    assert events == sorted(events)
    assert events[-1] >= 50


# ---- the progress bar's first event -----------------------------------------------------


def test_the_first_progress_event_is_zero_bytes_against_the_total(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot = tmp_path / "snap"
    snapshot.mkdir()
    (snapshot / "model.bin").write_bytes(b"model")
    _stub(monkeypatch, f"import json; print(json.dumps({{'path': {str(snapshot)!r}}}))")
    monkeypatch.setattr(model_manifest, "_dry_run_total", lambda *_a: 4321)
    events: list[DownloadProgress] = []

    download_pinned_snapshot(_payload_pin(), tmp_path / "hub", on_progress=events.append)

    assert events[0] == DownloadProgress(0, 4321)


# ---- Cancel on BaseException ------------------------------------------------------------


@pytest.mark.parametrize("stop", [KeyboardInterrupt, SystemExit, CancelledProgress])
def test_a_base_exception_from_the_sink_kills_the_child_and_never_falls_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stop: type[BaseException]
) -> None:
    calls = _hub(monkeypatch, tmp_path / "snap")
    _stub(monkeypatch, "import threading; threading.Event().wait(60)")
    procs: list[Any] = []
    real = process.popen

    def recording(*args: Any, **kwargs: Any) -> Any:
        procs.append(real(*args, **kwargs))
        return procs[-1]

    monkeypatch.setattr(process, "popen", recording)
    ticks = 0

    def sink(_progress: DownloadProgress) -> None:
        nonlocal ticks
        ticks += 1
        if ticks == 3:
            raise stop("stop")

    try:
        with pytest.raises(stop):
            download_pinned_snapshot(_payload_pin(), tmp_path / "hub", on_progress=sink)
        assert procs[0].poll() is not None
        assert wait_for(lambda: not process.pid_is_alive(procs[0].pid), timeout=5.0)
        assert calls == []
    finally:
        for proc in procs:
            process.kill_child(proc)


# ---- the child honours force_download ---------------------------------------------------


@pytest.mark.parametrize("force", [True, False])
def test_the_child_passes_force_download_to_the_hub(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, force: bool
) -> None:
    import huggingface_hub

    seen: dict[str, Any] = {}

    def fake(*args: object, **kwargs: Any) -> str:
        seen.update(kwargs)
        return str(tmp_path)

    monkeypatch.setattr(huggingface_hub, "snapshot_download", fake)

    hf_fetch_child.run(
        {
            "repo": "acme/model",
            "revision": "a" * 40,
            "allow_patterns": ["model.bin"],
            "cache_dir": str(tmp_path),
            "force_download": force,
        }
    )

    assert seen["force_download"] is force
    assert seen["allow_patterns"] == ["model.bin"]


# ---- the stale sweeps' one-hour boundary ------------------------------------------------


def _age(path: Path, seconds: float) -> None:
    then = time.time() - seconds
    os.utime(path, (then, then))


def _done_child(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    snapshot = tmp_path / "snap"
    snapshot.mkdir(exist_ok=True)
    (snapshot / "model.bin").write_bytes(b"model")
    _stub(monkeypatch, f"import json; print(json.dumps({{'path': {str(snapshot)!r}}}))")


def test_a_partial_just_over_an_hour_old_is_swept_and_just_under_is_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pin = _payload_pin()
    cache = tmp_path / "hub"
    blobs = model_manifest._blobs_dir(pin, cache)
    blobs.mkdir(parents=True)
    over = blobs / f"{SHA}.over1.incomplete"
    under = blobs / f"{SHA}.under.incomplete"
    for path, age in ((over, HOUR + MARGIN), (under, HOUR - MARGIN)):
        path.write_bytes(b"x")
        _age(path, age)
    _done_child(monkeypatch, tmp_path)

    download_pinned_snapshot(pin, cache)

    assert not over.exists()
    assert under.exists()


def test_a_scratch_file_just_over_an_hour_old_is_swept_and_just_under_is_kept(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache = tmp_path / "hub"
    cache.mkdir()
    over = cache / ".fetch-child-over.log"
    under = cache / ".fetch-child-under.log"
    for path, age in ((over, HOUR + MARGIN), (under, HOUR - MARGIN)):
        path.write_text("x")
        _age(path, age)
    _done_child(monkeypatch, tmp_path)

    download_pinned_snapshot(_payload_pin(), cache)

    assert not over.exists()
    assert under.exists()


# ---- cleanup never deletes what the child finished --------------------------------------


def _completes_a_blob(go: Path, then: str) -> str:
    """Child code: finish ``<sha>`` and leave a ``<sha>.new1.incomplete`` partial, then ``then``."""
    return (
        "import json, pathlib, sys, threading\n"
        "cache = json.load(open(sys.argv[1]))['cache_dir']\n"
        "blobs = pathlib.Path(cache) / 'models--acme--model' / 'blobs'\n"
        "blobs.mkdir(parents=True, exist_ok=True)\n"
        f"(blobs / {SHA!r}).write_bytes(b'done')\n"
        f"(blobs / {SHA + '.new1.incomplete'!r}).write_bytes(b'part')\n"
        f"pathlib.Path({str(go)!r}).touch()\n" + then
    )


def test_cancel_deletes_the_partial_but_never_a_blob_the_child_completed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pin = _payload_pin()
    cache = tmp_path / "hub"
    blobs = model_manifest._blobs_dir(pin, cache)
    go = tmp_path / "go"
    _stub(monkeypatch, _completes_a_blob(go, "threading.Event().wait(60)\n"))

    def sink(progress: DownloadProgress) -> None:
        if go.exists() and progress.bytes > 0:
            raise CancelledProgress("cancel")

    with pytest.raises(CancelledProgress):
        download_pinned_snapshot(pin, cache, on_progress=sink)

    assert (blobs / SHA).read_bytes() == b"done"
    assert not (blobs / f"{SHA}.new1.incomplete").exists()


def test_a_failure_after_the_child_completed_a_blob_keeps_that_blob(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pin = _payload_pin()
    cache = tmp_path / "hub"
    blobs = model_manifest._blobs_dir(pin, cache)
    payload = {"error": "ConnectError", "message": "m", "kind": "network"}
    _stub(
        monkeypatch,
        _completes_a_blob(tmp_path / "go", f"print(json.dumps({payload!r})); sys.exit(1)\n"),
    )

    with pytest.raises(HubChildError):
        download_pinned_snapshot(pin, cache, on_progress=lambda _p: None)

    assert (blobs / SHA).read_bytes() == b"done"
    assert not (blobs / f"{SHA}.new1.incomplete").exists()


def test_a_successful_child_fetch_runs_no_cleanup_and_deletes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pin = _payload_pin()
    cache = tmp_path / "hub"
    blobs = model_manifest._blobs_dir(pin, cache)
    snapshot = tmp_path / "snap"
    snapshot.mkdir()
    (snapshot / "model.bin").write_bytes(b"model")
    _stub(
        monkeypatch,
        _completes_a_blob(tmp_path / "go", f"print(json.dumps({{'path': {str(snapshot)!r}}}))\n"),
    )
    removed: list[object] = []
    monkeypatch.setattr(model_manifest, "_remove_new_partials", lambda *a: removed.append(a))

    download_pinned_snapshot(pin, cache, on_progress=lambda _p: None)

    assert removed == []
    assert (blobs / SHA).exists()
    assert (blobs / f"{SHA}.new1.incomplete").exists()


# ---- a disk-full error raised inside hf_xet is a disk error (#1998) ----------------------


@pytest.mark.parametrize(
    "message",
    [
        "Task error: File reconstruction error: No space left on device (os error 28)",
        "Data processing error: ENOSPC while writing the shard",
        "CAS Client Error: disk full",
        "Task error: IO Error: No space left on device (os error 28) while writing "
        "'Request error: HTTP status server error (507)'",
    ],
    ids=["no-space-left", "enospc", "disk-full", "status-in-local-path"],
)
def test_describe_classifies_a_disk_full_message_inside_hf_xet_as_disk(message: str) -> None:
    line = hf_fetch_child.describe(RuntimeError(message))

    assert (line["kind"], line["xet"], line["errno"]) == ("disk", False, errno.ENOSPC)


XET_DISK_FULL = (
    "Task error: File reconstruction error: IO Error: No space left on device (os error 28)"
)
NETWORK_TEXT = "Couldn't reach the download server. Check your internet connection and try again."
DISK_FULL_TEXT = "There isn't enough free disk space to save the test model."


def _describe(message: str, row: HostPlatform = LINUX) -> dict[str, Any]:
    with using(row):
        return hf_fetch_child.describe(RuntimeError(message))


def _task(*parts: str) -> str:
    return "Task error: " + ": ".join(parts)


_STRONG_POSIX = [
    (errno.ENOSPC, errno.ENOSPC),
    (errno.EDQUOT, errno.EDQUOT),
    (errno.EROFS, errno.EROFS),
]
_STRONG_WINDOWS = [(112, errno.ENOSPC), (39, errno.ENOSPC), (1295, errno.EDQUOT), (19, errno.EROFS)]
_TRANSPORT_WORDS = [
    "http status",
    "request error",
    "connection",
    "connect error",
    "tcp connect",
    "dns error",
    "timed out",
    "timeout",
]


@pytest.mark.parametrize("row", [LINUX, MACOS], ids=["linux", "macos"])
@pytest.mark.parametrize(("number", "expected"), _STRONG_POSIX)
def test_a_posix_strong_code_is_a_disk_error(row: HostPlatform, number: int, expected: int) -> None:
    line = _describe(_task(f"write failed (os error {number})"), row)

    assert (line["kind"], line["errno"]) == ("disk", expected)


@pytest.mark.parametrize(("number", "expected"), _STRONG_WINDOWS)
def test_a_windows_strong_code_is_a_disk_error(number: int, expected: int) -> None:
    line = _describe(_task(f"write failed (os error {number})"), WINDOWS)

    assert (line["kind"], line["errno"]) == ("disk", expected)


@pytest.mark.parametrize("row", [LINUX, MACOS], ids=["linux", "macos"])
def test_a_posix_eacces_alone_is_a_disk_error(row: HostPlatform) -> None:
    line = _describe(_task(f"Permission denied (os error {errno.EACCES})"), row)

    assert (line["kind"], line["errno"]) == ("disk", errno.EACCES)


def test_a_windows_access_denied_alone_is_a_disk_error() -> None:
    line = _describe(_task("Access is denied. (os error 5)"), WINDOWS)

    assert (line["kind"], line["errno"]) == ("disk", errno.EACCES)


@pytest.mark.parametrize("number", [112, 39, 1295, 5, 2])
def test_a_number_that_is_not_a_posix_disk_code_is_neutral_on_linux(number: int) -> None:
    line = _describe(_task(f"Host is down (os error {number})"), LINUX)

    assert (line["kind"], line["xet"], line["errno"]) == ("network", True, None)


@pytest.mark.parametrize(
    "message",
    [
        "Task error: Host is down (os error 112)",
        "Task error: Request error: tcp connect error: Permission denied (os error 13)",
        "Task error: Request error: HTTP status server error (507) disk full",
    ],
)
def test_a_network_failure_that_looks_like_disk_is_network_on_linux(message: str) -> None:
    line = _describe(message, LINUX)

    assert (line["kind"], line["xet"], line["errno"]) == ("network", True, None)


@pytest.mark.parametrize("number", [13, 30])
def test_windows_13_and_30_are_neutral(number: int) -> None:
    line = _describe(_task(f"The data is invalid (os error {number})"), WINDOWS)

    assert (line["kind"], line["xet"], line["errno"]) == ("network", True, None)


def test_windows_access_denied_on_connect_wording_is_network() -> None:
    line = _describe(_task("Request error: tcp connect error: Access denied (os error 5)"), WINDOWS)

    assert (line["kind"], line["xet"], line["errno"]) == ("network", True, None)


def test_a_full_disk_followed_by_a_cleanup_failure_stays_enospc() -> None:
    line = _describe(_task("write failed (os error 28): cleanup failed (os error 2)"))

    assert (line["kind"], line["errno"]) == ("disk", errno.ENOSPC)


@pytest.mark.parametrize(
    "message",
    [
        _task("write failed (os error 28): cleanup failed (os error 2)"),
        _task("cleanup failed (os error 2): write failed (os error 28)"),
        _task("Request error: connection reset (os error 104): write failed (os error 28)"),
        _task("Request error: write failed (os error 28): timed out (os error 110)"),
    ],
    ids=["first", "last", "with-transport-after", "with-transport-before"],
)
def test_a_full_disk_anywhere_in_the_chain_is_disk(message: str) -> None:
    line = _describe(message)

    assert (line["kind"], line["errno"]) == ("disk", errno.ENOSPC)


def test_the_last_strong_code_wins() -> None:
    line = _describe(_task(f"a (os error {errno.ENOSPC}): b (os error {errno.EROFS})"))

    assert line["errno"] == errno.EROFS


def test_the_last_weak_code_wins() -> None:
    line = _describe(
        _task(f"a (os error {errno.EACCES}): b (os error 2): c (os error {errno.EACCES})")
    )

    assert line["errno"] == errno.EACCES


def test_a_weak_code_beats_a_text_marker() -> None:
    line = _describe(_task(f"disk full (os error {errno.EACCES})"))

    assert (line["kind"], line["errno"]) == ("disk", errno.EACCES)


def test_a_quota_error_is_edquot() -> None:
    line = _describe(_task(f"Disk quota exceeded (os error {errno.EDQUOT})"), LINUX)

    assert (line["kind"], line["errno"]) == ("disk", errno.EDQUOT)


def test_the_posix_table_keys_come_from_errno() -> None:
    assert set(hf_fetch_child._POSIX_STRONG) == {errno.ENOSPC, errno.EDQUOT, errno.EROFS}


@pytest.mark.parametrize("number", [28, 122])
def test_windows_posix_numbers_are_neutral(number: int) -> None:
    line = _describe(_task(f"write failed (os error {number})"), WINDOWS)

    assert (line["kind"], line["xet"], line["errno"]) == ("network", True, None)


@pytest.mark.parametrize("marker", ["No space left on device", "ENOSPC"])
@pytest.mark.parametrize("order", ["transport-first", "marker-first"])
def test_a_strong_text_marker_beats_a_transport_word(marker: str, order: str) -> None:
    parts = ["connection reset", marker]
    message = _task(*(parts if order == "transport-first" else parts[::-1]))

    line = _describe(message)

    assert (line["kind"], line["errno"]) == ("disk", errno.ENOSPC)


def test_reqwest_wording_keeps_a_permission_denied_connect_failure_network() -> None:
    message = _task(
        "error sending request for url (https://cas): error trying to connect: "
        "Permission denied (os error 13)"
    )

    line = _describe(message, LINUX)

    assert (line["kind"], line["xet"], line["errno"]) == ("network", True, None)


@pytest.mark.parametrize("phrase", ["error sending request", "error trying to connect"])
def test_reqwest_wording_keeps_a_disk_full_marker_message_network(phrase: str) -> None:
    line = _describe(_task(f"{phrase}: disk full"))

    assert (line["kind"], line["xet"], line["errno"]) == ("network", True, None)


@pytest.mark.parametrize("word", _TRANSPORT_WORDS)
def test_a_transport_word_keeps_a_disk_full_marker_message_network(word: str) -> None:
    line = _describe(_task(f"{word} failed: disk full"))

    assert (line["kind"], line["xet"], line["errno"]) == ("network", True, None)


def test_a_marker_alone_is_a_full_disk() -> None:
    line = _describe(_task("shard write: disk full"))

    assert (line["kind"], line["errno"]) == ("disk", errno.ENOSPC)


def test_a_direct_oserror_is_not_read_by_the_xet_rule() -> None:
    with using(LINUX):
        assert hf_fetch_child._xet_disk_errno(OSError("Task error: x (os error 28)")) is None
        line = hf_fetch_child.describe(OSError("Task error: write failed (os error 28)"))

    assert line["errno"] is None
    assert line["kind"] != "disk"


@pytest.mark.parametrize(
    "exc",
    [
        ConnectionError("CAS 507 body: disk full on shard"),
        RuntimeError("CAS 507 insufficient storage: disk full"),
        ValueError("No space left on device (os error 28)"),
        RuntimeError("Task error: connection reset (os error 104)"),
    ],
    ids=["network", "non-xet-runtime", "unrelated", "xet-other-os-error"],
)
def test_a_disk_message_outside_a_xet_error_keeps_its_kind(exc: BaseException) -> None:
    line = hf_fetch_child.describe(exc)

    assert line["kind"] != "disk"
    assert line["errno"] is None


def test_a_disk_full_xet_error_does_not_fall_back_and_is_worded_as_disk_full(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _hub(monkeypatch, tmp_path / "snap")
    child = (
        "import json, sys\n"
        "from podcast_mcp.util import hf_fetch_child\n"
        f"line = hf_fetch_child.describe(RuntimeError({XET_DISK_FULL!r}))\n"
        "print(json.dumps(line)); sys.exit(1)\n"
    )
    _stub(monkeypatch, child)
    notices: list[str] = []

    with pytest.raises(HubChildError) as raised:
        download_pinned_snapshot(
            _payload_pin(), tmp_path / "hub", on_progress=lambda _p: None, on_notice=notices.append
        )

    assert (raised.value.kind, raised.value.errno) == ("disk", errno.ENOSPC)
    failure = classify(raised.value, label="the test model", fix="fix")
    assert failure is not None
    assert (failure.kind, failure.plain) == ("disk", DISK_FULL_TEXT)
    assert calls == []
    assert notices == []


def test_a_child_disk_error_without_an_errno_is_still_disk_full() -> None:
    failure = classify(HubChildError("disk", "m"), label="the test model", fix="fix")

    assert failure is not None
    assert (failure.kind, failure.plain) == ("disk", DISK_FULL_TEXT)


def test_a_cas_507_disk_full_from_a_non_xet_error_stays_a_network_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _hub(monkeypatch, tmp_path / "snap")
    child = (
        "import json, sys\n"
        "from podcast_mcp.util import hf_fetch_child\n"
        "line = hf_fetch_child.describe(ConnectionError('CAS 507: disk full on shard'))\n"
        "print(json.dumps(line)); sys.exit(1)\n"
    )
    _stub(monkeypatch, child)

    with pytest.raises(HubChildError) as raised:
        download_pinned_snapshot(_payload_pin(), tmp_path / "hub", on_progress=lambda _p: None)

    assert (raised.value.kind, raised.value.errno, raised.value.xet) == ("network", None, False)
    failure = classify(raised.value, label="the test model", fix="fix")
    assert failure is not None
    assert (failure.kind, failure.plain) == ("network", NETWORK_TEXT)
    assert calls == []


def test_a_disk_error_the_child_marks_xet_never_falls_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _hub(monkeypatch, tmp_path / "snap")
    payload = {"error": "RuntimeError", "status": None, "message": "m", "kind": "disk", "xet": True}
    _stub(monkeypatch, f"import json,sys; print(json.dumps({payload!r})); sys.exit(1)")

    with pytest.raises(HubChildError) as raised:
        download_pinned_snapshot(_payload_pin(), tmp_path / "hub", on_progress=lambda _p: None)

    assert raised.value.kind == "disk"
    assert calls == []


@pytest.mark.parametrize("marker", ["yes", 1, "true", [1]], ids=["str", "int", "true-str", "list"])
def test_a_truthy_xet_value_that_is_not_true_does_not_fall_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, marker: object
) -> None:
    calls = _hub(monkeypatch, tmp_path / "snap")
    payload = {"error": "E", "status": None, "message": "m", "kind": "network", "xet": marker}
    _stub(monkeypatch, f"import json,sys; print(json.dumps({payload!r})); sys.exit(1)")

    with pytest.raises(HubChildError) as raised:
        download_pinned_snapshot(_payload_pin(), tmp_path / "hub", on_progress=lambda _p: None)

    assert raised.value.xet is False
    assert calls == []


def test_status_does_not_follow_the_implicit_context() -> None:
    from tests.test_hf_fetch_child import _http_error

    try:
        try:
            raise _http_error(404)
        except Exception:
            raise ValueError("a bug in our own code")  # noqa: B904 - the implicit __context__ is the point
    except ValueError as exc:
        caught = exc
    line = hf_fetch_child.describe(caught)

    assert caught.__cause__ is None
    assert isinstance(caught.__context__, BaseException)
    assert hf_fetch_child._status(caught) is None
    assert (line["status"], line["kind"]) == (None, "other")


# ---- Cancel reaches the plain download through stop.guard -------------------------------


def test_cancel_raised_by_the_heartbeat_stops_the_hub_through_the_stop_guard(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The sink raises only on the caller's tick, never on the hub's own thread, so the hub's
    next byte update raises solely because ``stop.guard`` hands it the Cancel."""
    import threading

    import huggingface_hub

    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    outcome: list[str] = []

    def paused_hub(*_a: object, **kwargs: Any) -> str:
        bar = kwargs["tqdm_class"](total=100, unit="B", desc="Reconstructing", initial=0)
        started.set()
        release.wait(10)
        try:
            bar.update(5)
            outcome.append("completed")
        except CancelledProgress:
            outcome.append("stopped")
        finally:
            finished.set()
        return str(tmp_path / "snap")

    monkeypatch.setattr(huggingface_hub, "snapshot_download", paused_hub)
    _stub(monkeypatch, XET_CHILD)

    def sink(_progress: DownloadProgress) -> None:
        if started.is_set() and threading.current_thread().name != "plain-http-fallback":
            raise CancelledProgress("cancel")

    try:
        with pytest.raises(CancelledProgress):
            download_pinned_snapshot(_payload_pin(), tmp_path / "hub", on_progress=sink)
    finally:
        release.set()
    assert finished.wait(5.0)
    assert outcome == ["stopped"]
    assert wait_for(lambda: model_manifest._plain_http_depth == 0, timeout=5.0)


# ---- the fallback notice ------------------------------------------------------------------


def test_the_fallback_gives_one_notice_with_no_path_url_or_setting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _hub(monkeypatch, tmp_path / "snap")
    _stub(monkeypatch, XET_CHILD)
    notices: list[str] = []

    download_pinned_snapshot(
        _payload_pin(), tmp_path / "hub", on_progress=lambda _p: None, on_notice=notices.append
    )

    assert notices == [model_manifest.FALLBACK_NOTICE]
    assert notices[0] == (
        "the fast transfer failed, so it is retrying over the standard connection, which is slower."
    )
    assert not any(bad in notices[0] for bad in ("/", "http", "HF_", "xet", str(tmp_path)))


def test_a_force_refetch_after_the_fallback_gives_no_second_notice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _hub(monkeypatch, tmp_path / "snap")
    _stub(monkeypatch, XET_CHILD)
    checks: list[int] = []

    def mismatch_once(*_a: object) -> str | None:
        checks.append(1)
        return "model.bin sha" if len(checks) == 1 else None

    monkeypatch.setattr(model_manifest, "manifest_mismatch", mismatch_once)
    notices: list[str] = []

    download_pinned_snapshot(_payload_pin(), tmp_path / "hub", on_notice=notices.append)

    assert len(checks) == 2
    assert len(notices) == 1


def test_a_clean_child_download_gives_no_notice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    snapshot = tmp_path / "snap"
    snapshot.mkdir()
    (snapshot / "model.bin").write_bytes(b"model")
    _stub(monkeypatch, f"import json; print(json.dumps({{'path': {str(snapshot)!r}}}))")
    notices: list[str] = []

    download_pinned_snapshot(
        _payload_pin(), tmp_path / "hub", on_progress=lambda _p: None, on_notice=notices.append
    )

    assert notices == []


# ---- the last progress value after a fallback is the total ---------------------------------


def test_the_final_progress_after_a_mid_way_fallback_is_the_total(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The hub's plain path skips blobs the child finished, so its own bar stops short of the
    total (the live run ended at 75,537,502 of 78,090,594)."""
    _hub(monkeypatch, tmp_path / "snap", report=20)
    _stub(monkeypatch, _blob_child(XET_AFTER_BLOB, size=50))
    events: list[DownloadProgress] = []

    download_pinned_snapshot(_payload_pin(), tmp_path / "hub", on_progress=events.append)

    assert max(e.bytes for e in events[:-1]) < 100
    assert events[-1] == DownloadProgress(100, 100)


def test_a_host_down_xet_error_falls_back_to_plain_http_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls = _hub(monkeypatch, tmp_path / "snap")
    child = (
        "import json, sys\n"
        "from podcast_mcp.util import hf_fetch_child\n"
        "from podcast_mcp.util.host_platform import LINUX, using\n"
        "with using(LINUX):\n"
        "    line = hf_fetch_child.describe(RuntimeError('Task error: Host is down (os error 112)'))\n"
        "print(json.dumps(line)); sys.exit(1)\n"
    )
    _stub(monkeypatch, child)

    path, mismatch = download_pinned_snapshot(
        _payload_pin(), tmp_path / "hub", on_progress=lambda _p: None
    )

    assert mismatch is None
    assert path == tmp_path / "snap"
    assert len(calls) == 1
