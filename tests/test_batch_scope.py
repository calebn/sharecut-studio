"""A batch of edits decodes each stem once: Approve all must not redo the ffmpeg pass per edit."""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines import ffmpeg
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.util import batch_scope as batch_scope_mod
from podcast_mcp.util.batch_scope import (
    batch_scope,
    carried,
    carry_context_var,
    frozen,
    frozen_reader,
    frozen_state,
    scoped_by_file,
    shared_while_batching,
    snapshot,
)
from podcast_mcp.util.binaries import FFmpegPair


@pytest.fixture
def decodes(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    seen: list[Path] = []

    def fake(
        self: ffmpeg.FFmpegEngine, path: Path, *, sample_rate: int, layout: list[str]
    ) -> np.ndarray:
        seen.append(path)
        return np.zeros(4, dtype=np.float32)

    monkeypatch.setattr(
        ffmpeg.runtime,
        "resolve_ffmpeg_pair",
        lambda *args, **kwargs: FFmpegPair(
            "/admitted/ffmpeg", "/admitted/ffprobe", (9, 0, 2), "explicit"
        ),
    )
    monkeypatch.setattr(ffmpeg.FFmpegEngine, "decode_full_f32", fake)
    return seen


def test_decodes_each_file_once_inside_the_scope(tmp_path: Path, decodes: list[Path]) -> None:
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"x")
    with batch_scope():
        first = load_mono_full(wav, sample_rate=8000)
        second = load_mono_full(wav, sample_rate=8000)
    assert second is first
    assert decodes == [wav]


def test_other_rates_and_files_decode_separately(tmp_path: Path, decodes: list[Path]) -> None:
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    a.write_bytes(b"x")
    b.write_bytes(b"x")
    with batch_scope():
        load_mono_full(a, sample_rate=8000)
        load_mono_full(a, sample_rate=16000)
        load_mono_full(b, sample_rate=8000)
    assert decodes == [a, a, b]


def test_a_changed_file_is_decoded_again(tmp_path: Path, decodes: list[Path]) -> None:
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"x")
    with batch_scope():
        load_mono_full(wav)
        wav.write_bytes(b"xyz")
        load_mono_full(wav)
    assert decodes == [wav, wav]


def test_nothing_is_kept_outside_or_after_a_scope(tmp_path: Path, decodes: list[Path]) -> None:
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"x")
    load_mono_full(wav)
    load_mono_full(wav)
    with batch_scope():
        load_mono_full(wav)
    with batch_scope():
        load_mono_full(wav)
    assert decodes == [wav] * 4


def test_a_nested_scope_shares_the_outer_decodes(tmp_path: Path, decodes: list[Path]) -> None:
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"x")
    with batch_scope():
        load_mono_full(wav)
        with batch_scope():
            load_mono_full(wav)
    assert decodes == [wav]


def test_a_path_is_resolved_once_inside_the_scope_and_every_time_outside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.util import workspace_paths

    calls: list[str] = []
    real = workspace_paths._resolve_within

    def counting(root: Path, stored: str, base: Path | None) -> Path:
        calls.append(stored)
        return real(root, stored, base)

    monkeypatch.setattr(workspace_paths, "_resolve_within", counting)
    (tmp_path / "a.wav").write_bytes(b"x")

    first = workspace_paths.resolve_within(tmp_path, "a.wav")
    assert workspace_paths.resolve_within(tmp_path, "a.wav") == first
    assert calls == ["a.wav", "a.wav"]

    calls.clear()
    with batch_scope():
        workspace_paths.resolve_within(tmp_path, "a.wav")
        workspace_paths.resolve_within(tmp_path, "a.wav")
        workspace_paths.resolve_within(tmp_path, "b.wav")
    assert calls == ["a.wav", "b.wav"]


def test_an_escaping_path_is_refused_inside_the_scope_too(tmp_path: Path) -> None:
    from podcast_mcp.util.workspace_paths import resolve_within

    with batch_scope(), pytest.raises(ValueError, match="escapes"):
        resolve_within(tmp_path, "../outside.wav")


def test_resolve_within_key_includes_root_and_base(tmp_path: Path) -> None:
    from podcast_mcp.util.workspace_paths import resolve_within

    (tmp_path / "x").mkdir()
    (tmp_path / "y").mkdir()
    with batch_scope():
        a = resolve_within(tmp_path, "f.wav", base=tmp_path / "x")
        b = resolve_within(tmp_path, "f.wav", base=tmp_path / "y")
        assert a != b
        with pytest.raises(ValueError, match="escapes"):
            resolve_within(tmp_path, "../o.wav")
        with pytest.raises(ValueError, match="escapes"):
            resolve_within(tmp_path, "../o.wav")


def test_scoped_by_file_key_includes_extra(tmp_path: Path) -> None:
    f = tmp_path / "a.wav"
    f.write_bytes(b"x")
    with batch_scope():
        one = scoped_by_file("k", f, (16000, "ffmpeg", ("mono",)), lambda: object())
        two = scoped_by_file("k", f, (48000, "ffmpeg", ("mono",)), lambda: object())
        again = scoped_by_file("k", f, (16000, "ffmpeg", ("mono",)), lambda: object())
    assert one is again
    assert one is not two


def test_a_fresh_observation_does_not_reuse_or_replace_an_outer_value() -> None:
    with frozen_state():
        outer = frozen("value", object)
        with frozen_state(fresh=True):
            fresh = frozen("value", object)
            assert fresh is not outer
            with frozen_state():
                assert frozen("value", object) is fresh
        assert frozen("value", object) is outer


def test_two_batches_at_once_share_a_value_and_the_last_to_end_frees_it() -> None:
    made: list[int] = []

    def make() -> int:
        made.append(1)
        return len(made)

    assert shared_while_batching("k", make) == 1 and len(made) == 1  # no scope: not kept
    with batch_scope():
        first = shared_while_batching("k", make)
        seen: list[int] = []

        def other() -> None:
            with batch_scope():
                seen.append(shared_while_batching("k", make))

        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
        assert seen == [first]
    with batch_scope():
        assert shared_while_batching("k", make) != first


def test_carry_context_var_snapshots_and_resets_extra_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(batch_scope_mod, "_extra_vars", [])
    extra: ContextVar[str | None] = ContextVar("extra_test_var", default=None)
    carry_context_var(extra)
    carry_context_var(extra)  # deduplicated
    assert batch_scope_mod._extra_vars == [extra]

    # None is omitted from snapshot extras.
    assert snapshot()[2] == ()

    tok = extra.set("outer")
    try:
        state = snapshot()
    finally:
        extra.reset(tok)

    assert extra.get() is None
    with carried(state):
        assert extra.get() == "outer"
    assert extra.get() is None


def test_scoped_is_thread_safe_for_same_key_and_concurrent_distinct_keys() -> None:
    from podcast_mcp.util.batch_scope import scoped
    from podcast_mcp.util.parallel import run_parallel

    same_key_builds = 0
    same_key_lock = threading.Lock()
    start_same = threading.Barrier(4, timeout=5)

    def build_same(idx: int) -> object:
        start_same.wait()

        def make() -> object:
            nonlocal same_key_builds
            with same_key_lock:
                same_key_builds += 1
            return object()

        return scoped("shared-key", make)

    distinct_barrier = threading.Barrier(2, timeout=5)

    def build_distinct(key: str) -> str:
        def make() -> str:
            # Both distinct keys must enter make() concurrently or this barrier times out.
            distinct_barrier.wait()
            return f"built:{key}"

        return scoped(("distinct", key), make)

    with batch_scope():
        same_results = run_parallel([0, 1, 2, 3], build_same, max_workers=4)
        distinct_results = run_parallel(["a", "b"], build_distinct, max_workers=2)

    assert same_key_builds == 1
    assert all(result is same_results[0] for result in same_results)
    assert distinct_results == ["built:a", "built:b"]


def test_scoped_nested_parallel_workers_and_error_recovery_do_not_deadlock() -> None:
    from podcast_mcp.util.batch_scope import scoped
    from podcast_mcp.util.parallel import run_parallel

    attempts = 0
    attempts_lock = threading.Lock()
    fail_first_entered = threading.Event()
    release_fail = threading.Event()

    def build_nested() -> list[int]:
        return run_parallel([1, 2], lambda i: scoped(("inner", i), lambda: i * 10), max_workers=2)

    def flaky(idx: int) -> str:
        def make() -> str:
            nonlocal attempts
            with attempts_lock:
                attempts += 1
                current = attempts
            if current == 1:
                fail_first_entered.set()
                release_fail.wait(timeout=5)
                raise ValueError("transient boom")
            return "recovered"

        if idx == 1:
            assert fail_first_entered.wait(timeout=5)
            release_fail.set()
        try:
            return scoped("flaky", make)
        except ValueError:
            return "failed"

    with batch_scope():
        assert scoped("outer", build_nested) == [10, 20]
        outcomes = run_parallel([0, 1], flaky, max_workers=2)

    assert sorted(outcomes) == ["failed", "recovered"]
    assert attempts == 2


def test_scoped_get_reads_without_inserting() -> None:
    from podcast_mcp.util.batch_scope import scoped, scoped_get

    assert scoped_get("missing") is None
    assert scoped_get("missing", "fallback") == "fallback"

    with batch_scope():
        assert scoped_get("k") is None
        built = scoped("k", lambda: "value")
        assert built == "value"
        assert scoped_get("k") == "value"


class _FakeReader:
    def __init__(self, label: str) -> None:
        self.label = label
        self.closed = 0

    def close(self) -> None:
        self.closed += 1


def test_frozen_reader_outside_block_returns_none() -> None:
    created = 0

    def make() -> _FakeReader:
        nonlocal created
        created += 1
        return _FakeReader("outside")

    assert frozen_reader("k", make) is None
    assert created == 0


def test_frozen_reader_reuses_and_closes_on_exit_and_exception() -> None:
    created: list[_FakeReader] = []

    def make(label: str) -> _FakeReader:
        reader = _FakeReader(label)
        created.append(reader)
        return reader

    with frozen_state():
        r1 = frozen_reader(("file", "a"), lambda: make("a"))
        r2 = frozen_reader(("file", "a"), lambda: make("a2"))
        r3 = frozen_reader(("file", "b"), lambda: make("b"))
        assert r1 is r2 and r1 is not None
        assert r3 is not None and r3 is not r1
        assert all(r.closed == 0 for r in created)
    assert [r.closed for r in created] == [1, 1]

    created.clear()
    with pytest.raises(RuntimeError, match="boom"), frozen_state():
        r4 = frozen_reader(("file", "c"), lambda: make("c"))
        assert r4 is not None
        raise RuntimeError("boom")
    assert len(created) == 1 and created[0].closed == 1
    assert frozen_reader(("file", "c"), lambda: make("after")) is None


def test_frozen_reader_nested_fresh_isolates_and_closes_inner_readers() -> None:
    outer_readers: list[_FakeReader] = []
    inner_readers: list[_FakeReader] = []

    with frozen_state():
        outer = frozen_reader(
            "k", lambda: outer_readers.append(_FakeReader("outer")) or outer_readers[-1]
        )
        assert outer is not None
        with frozen_state(fresh=True):
            inner = frozen_reader(
                "k", lambda: inner_readers.append(_FakeReader("inner")) or inner_readers[-1]
            )
            assert inner is not None and inner is not outer
            assert outer.closed == 0
        assert inner_readers[0].closed == 1
        assert outer.closed == 0
        assert frozen_reader("k", lambda: _FakeReader("unused")) is outer
    assert outer_readers[0].closed == 1


def test_frozen_reader_carried_keeps_readers_thread_local_and_closes_on_worker_exit() -> None:
    from podcast_mcp.util.parallel import run_parallel

    # Without frozen_state(), carried() must leave _frozen_readers untouched.
    no_block_state = snapshot()
    with carried(no_block_state):
        assert frozen_reader("k", lambda: _FakeReader("none")) is None

    created_by_thread: list[tuple[int, _FakeReader]] = []
    lock = threading.Lock()

    def worker(idx: int) -> _FakeReader | None:
        r1 = frozen_reader("shared-key", lambda: _FakeReader(f"w{idx}"))
        r2 = frozen_reader("shared-key", lambda: _FakeReader(f"w{idx}-2"))
        assert r1 is r2
        assert r1 is not None and r1.closed == 0
        with lock:
            created_by_thread.append((threading.get_ident(), r1))
        if idx == 1:
            raise ValueError("worker fail")
        return r1

    with frozen_state():
        main_reader = frozen_reader("shared-key", lambda: _FakeReader("main"))
        assert main_reader is not None
        state = snapshot()
        with pytest.raises(ValueError, match="worker fail"):
            run_parallel([0, 1], lambda i: _run_carried(state, worker, i), max_workers=2)
        assert main_reader.closed == 0
        assert len(created_by_thread) == 2
        assert all(reader is not main_reader for _, reader in created_by_thread)
        assert all(reader.closed == 1 for _, reader in created_by_thread)
    assert main_reader.closed == 1


def _run_carried(
    state: batch_scope_mod.BatchState, fn: Callable[[int], _FakeReader | None], arg: int
) -> _FakeReader | None:
    with carried(state):
        return fn(arg)
