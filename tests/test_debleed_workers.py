"""De-bleed blocks run in child processes and give the serial run's samples (#6590)."""

from __future__ import annotations

import io
import logging
import os
import pickle
import signal
import sys
import textwrap
import threading
import time
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from debleed_support import BLOCKS, RATE, bleeding_voices, block_project
from podcast_mcp.engines import debleed_hybrid, debleed_workers
from podcast_mcp.engines.debleed_hybrid import (
    HybridBlockContext,
    HybridDebleedConfig,
    HybridDebleedResult,
    apply_hybrid_debleed,
    serial_blocks,
)
from podcast_mcp.engines.debleed_workers import block_runner, debleed_worker_count
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.debleed_prepare import prepare_debleed
from podcast_mcp.util import host_platform, process
from podcast_mcp.util.hardware import cpu_only_profile, use_hardware_profile
from podcast_mcp.util.progress import CancelledProgress, NullProgress

CONFIG = HybridDebleedConfig(block_sec=12.0)
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="signals a child with SIGKILL")


def _no_poll() -> None:
    return None


@pytest.fixture(scope="module")
def tracks() -> dict[str, np.ndarray]:
    return bleeding_voices()


@pytest.fixture(scope="module")
def serial(tracks) -> HybridDebleedResult:
    return apply_hybrid_debleed(tracks, RATE, config=CONFIG)


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list:
    children: list = []
    real = process.popen

    def spy(*args, **kwargs):
        child = real(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(debleed_workers.process, "popen", spy)
    return children


def _nothing_computes_here(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args):
        raise AssertionError("a block was computed in the parent")

    monkeypatch.setattr(debleed_hybrid, "run_hybrid_block", refuse)


def _assert_same(got: HybridDebleedResult, want: HybridDebleedResult) -> None:
    for tid in want.tracks:
        np.testing.assert_array_equal(got.tracks[tid], want.tracks[tid])
    assert got.stage2_regime == want.stage2_regime
    assert got.couplings == want.couplings
    assert got.spectral_reports == want.spectral_reports


def test_children_give_the_serial_samples_and_do_all_the_work(
    tracks, serial, started, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    _nothing_computes_here(monkeypatch)
    with caplog.at_level(logging.WARNING), block_runner(2, _no_poll) as run_blocks:
        global_pass = apply_hybrid_debleed(tracks, RATE, config=CONFIG, run_blocks=run_blocks)
    _assert_same(global_pass, serial)
    assert len(started) == 2
    assert not caplog.records
    assert all(child.returncode is not None for child in started)


def test_at_most_one_block_more_than_the_workers_is_read_ahead(tracks) -> None:
    drawn = 0
    ahead = []

    def counted(blocks):
        nonlocal drawn
        for block in blocks:
            drawn += 1
            yield block

    with block_runner(2, _no_poll) as run_blocks:

        def watched(ctx, blocks):
            for done, result in enumerate(run_blocks(ctx, counted(blocks))):
                ahead.append(drawn - done)
                yield result

        apply_hybrid_debleed(tracks, RATE, config=CONFIG, run_blocks=watched)
    assert max(ahead) == 3


def _in_each_child(monkeypatch: pytest.MonkeyPatch, path: Path, code: str) -> None:
    """Run ``code`` as each de-bleed child starts, before the child's own code."""
    body = textwrap.indent(textwrap.dedent(code), "    ")
    (path / "sitecustomize.py").write_text(
        "import sys\nif 'podcast_mcp.engines.debleed_workers' in sys.orig_argv:\n" + body
    )
    old = os.environ.get("PYTHONPATH")
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, (str(path), old))))


def _compute_is(body: str) -> str:
    return (
        "import os, sys, threading\n"
        "from podcast_mcp.engines import debleed_hybrid\n"
        "def compute(*_):\n"
        f"{textwrap.indent(body, '    ')}\n"
        "debleed_hybrid.run_hybrid_block = compute\n"
    )


def test_an_error_raised_in_a_child_is_the_serial_error(tracks, started) -> None:
    ctx = HybridBlockContext(RATE, {}, CONFIG, None, None)
    block = {tid: arr[:RATE] for tid, arr in tracks.items()}
    with pytest.raises(KeyError) as serial_error:
        list(serial_blocks(ctx, iter([block])))
    with pytest.raises(KeyError) as pooled, block_runner(2, _no_poll) as run:
        list(run(ctx, iter([block])))
    assert str(pooled.value) == str(serial_error.value)
    assert all(child.returncode is not None for child in started)


def test_a_child_out_of_memory_costs_nothing_but_a_warning(
    tracks, serial, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    _in_each_child(monkeypatch, tmp_path, _compute_is("raise MemoryError('no room')"))
    with caplog.at_level(logging.WARNING), block_runner(2, _no_poll) as run_blocks:
        got = apply_hybrid_debleed(tracks, RATE, config=CONFIG, run_blocks=run_blocks)
    _assert_same(got, serial)
    assert "MemoryError: no room" in caplog.text


def test_a_child_that_never_starts_is_given_up_on(
    tracks, serial, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog, started
) -> None:
    _in_each_child(monkeypatch, tmp_path, "import threading\nthreading.Event().wait()\n")
    monkeypatch.setattr(debleed_workers, "_START_SEC", 0.5)
    polls = 0

    def give_up_eventually() -> None:
        nonlocal polls
        polls += 1
        assert polls < 200, "still waiting for a child that never started"

    with caplog.at_level(logging.WARNING), block_runner(2, give_up_eventually) as run_blocks:
        got = apply_hybrid_debleed(tracks, RATE, config=CONFIG, run_blocks=run_blocks)
    _assert_same(got, serial)
    assert caplog.text.count("died") == 2
    assert all(child.returncode is not None for child in started)


def test_a_child_mid_block_exits_when_its_input_closes(
    tracks, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = "print('computing', file=sys.stderr, flush=True)\nthreading.Event().wait()"
    _in_each_child(monkeypatch, tmp_path, _compute_is(body))
    ctx = HybridBlockContext(RATE, {}, CONFIG, None, None)
    block = {tid: arr[:RATE] for tid, arr in tracks.items()}
    child = _child_given(pickle.dumps(ctx, protocol=5) + pickle.dumps(block, protocol=5))
    try:
        assert child.stderr.readline().strip() == b"computing"
        child.stdin.close()
        assert child.wait(timeout=60) == 0
    finally:
        child.kill()
        child.wait(timeout=60)
        child.stdout.close()
        child.stderr.close()


_PARENT = """
import sys, threading
from pathlib import Path
import numpy as np
from debleed_support import RATE, bleeding_voices
from podcast_mcp.engines.debleed_hybrid import HybridDebleedConfig, apply_hybrid_debleed
from podcast_mcp.engines.debleed_workers import block_runner

def pooled():
    with block_runner(2, lambda: None) as run:
        return apply_hybrid_debleed(
            bleeding_voices(), RATE, config=HybridDebleedConfig(block_sec=12.0), run_blocks=run
        )
"""


def _run_parent(tmp_path: Path, script: str) -> str:
    """Run ``script`` after ``_PARENT`` in a new interpreter, and give what it printed."""
    (tmp_path / "parent.py").write_text(_PARENT + script)
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(Path(__file__).parent), env.get("PYTHONPATH")))
    )
    done = process.run(
        [sys.executable, str(tmp_path / "parent.py"), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
        check=True,
    )
    return done.stdout


@posix_only
def test_an_exiting_parent_waits_for_no_block_and_leaves_no_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = f"open({str(tmp_path)!r} + f'/computing-{{os.getpid()}}', 'w').close()\n"
    _in_each_child(monkeypatch, tmp_path, _compute_is(body + "threading.Event().wait()"))
    out = _run_parent(
        tmp_path,
        """
threading.Thread(target=pooled, daemon=True).start()
while len(marks := list(Path(sys.argv[1]).glob("computing-*"))) < 2:
    threading.Event().wait(0.05)
print(*(mark.name.partition("-")[2] for mark in marks))
""",
    )
    pids = [int(pid) for pid in out.split()]
    assert len(pids) == 2
    deadline = time.monotonic() + 30
    while any(map(process.pid_is_alive, pids)) and time.monotonic() < deadline:
        threading.Event().wait(0.05)
    assert not any(map(process.pid_is_alive, pids))


def test_a_job_that_outlives_the_main_thread_still_finishes(tmp_path: Path) -> None:
    out = _run_parent(
        tmp_path,
        """
def job():
    threading.main_thread().join()
    got = pooled().tracks
    want = apply_hybrid_debleed(
        bleeding_voices(), RATE, config=HybridDebleedConfig(block_sec=12.0)
    ).tracks
    print("same", all(np.array_equal(got[tid], want[tid]) for tid in want))

threading.Thread(target=job).start()
""",
    )
    assert out.split() == ["same", "True"]


@posix_only
def test_cancel_while_children_work_kills_every_one(tracks, started) -> None:
    polls = 0

    def cancel_on_the_second_poll() -> None:
        nonlocal polls
        polls += 1
        if polls == 2:
            raise CancelledProgress("cancelled")

    with pytest.raises(CancelledProgress), block_runner(2, cancel_on_the_second_poll) as run:
        apply_hybrid_debleed(tracks, RATE, config=CONFIG, run_blocks=run)
    assert [child.returncode for child in started] == [-signal.SIGKILL] * 2


@posix_only
@pytest.mark.parametrize("lost", [1, 2])
def test_a_killed_child_costs_nothing_but_a_warning(
    tracks, serial, monkeypatch: pytest.MonkeyPatch, caplog, lost: int
) -> None:
    real = process.popen
    spawned: list = []

    def kill_the_first(*args, **kwargs):
        child = real(*args, **kwargs)
        spawned.append(child)
        if len(spawned) <= lost:
            os.kill(child.pid, signal.SIGKILL)
        return child

    monkeypatch.setattr(debleed_workers.process, "popen", kill_the_first)
    with caplog.at_level(logging.WARNING), block_runner(2, _no_poll) as run_blocks:
        got = apply_hybrid_debleed(tracks, RATE, config=CONFIG, run_blocks=run_blocks)
    _assert_same(got, serial)
    assert [r.getMessage().count("died") for r in caplog.records] == [1] * lost


def test_a_refused_spawn_runs_serially(
    tracks, serial, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    def refused(*_args, **_kwargs):
        raise process.SpawnUnavailableError("no spawn")

    monkeypatch.setattr(debleed_workers.process, "popen", refused)
    with caplog.at_level(logging.WARNING), block_runner(2, _no_poll) as run_blocks:
        got = apply_hybrid_debleed(tracks, RATE, config=CONFIG, run_blocks=run_blocks)
    _assert_same(got, serial)
    assert "could not start" in caplog.text


def test_under_two_workers_nothing_is_started(tracks, serial, started) -> None:
    with block_runner(1, _no_poll) as run_blocks:
        assert run_blocks.func is serial_blocks
        got = apply_hybrid_debleed(tracks, RATE, config=CONFIG, run_blocks=run_blocks)
    _assert_same(got, serial)
    assert not started


_BLOCK_48K = 24 * 48000


@pytest.mark.parametrize(
    ("cores", "blocks", "free_gb", "want"),
    [
        (4, 9, 64, 4),
        (16, 9, 64, 4),
        (2, 9, 64, 2),
        (4, 3, 64, 3),
        (4, 9, 4, 2),
        (4, 9, 2, 1),
        (4, 1, 64, 1),
        (1, 9, 64, 1),
        (4, 9, None, 1),
    ],
)
def test_worker_count(
    monkeypatch: pytest.MonkeyPatch, cores: int, blocks: int, free_gb: int | None, want: int
) -> None:
    free = None if free_gb is None else free_gb << 30
    monkeypatch.setattr(debleed_workers, "available_ram_bytes", lambda: free)
    with use_hardware_profile(cpu_only_profile(cores)):
        assert debleed_worker_count(blocks, _BLOCK_48K, 4) == want


@pytest.mark.parametrize(
    ("rate", "block_sec", "n_tracks", "peak_mib"),
    [
        (48000, 24, 2, 669),
        (48000, 24, 4, 857),
        (48000, 24, 8, 1034),
        (96000, 24, 4, 1520),
        (192000, 24, 4, 2858),
        (48000, 60, 4, 1848),
    ],
)
def test_each_child_is_budgeted_above_its_measured_peak(
    monkeypatch: pytest.MonkeyPatch, rate: int, block_sec: int, n_tracks: int, peak_mib: int
) -> None:
    def count(free_bytes: float) -> int:
        monkeypatch.setattr(debleed_workers, "available_ram_bytes", lambda: int(free_bytes))
        with use_hardware_profile(cpu_only_profile(4)):
            return debleed_worker_count(9, block_sec * rate, n_tracks)

    two_peaks = 2 * (peak_mib << 20) / 0.7
    assert count(two_peaks) == 1
    assert count(two_peaks * 1.6) >= 2


def test_a_host_that_cannot_spawn_runs_serially(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(debleed_workers, "available_ram_bytes", lambda: 64 << 30)
    with host_platform.using(host_platform.IOS), use_hardware_profile(cpu_only_profile(4)):
        assert debleed_worker_count(9, _BLOCK_48K, 4) == 1


def test_the_wire_refuses_any_other_type() -> None:
    with pytest.raises(pickle.UnpicklingError, match="not a de-bleed wire type"):
        debleed_workers._receive(io.BytesIO(pickle.dumps(os.system, protocol=5)))


def _child_given(requests: bytes) -> process.Child | process.Popen:
    child = process.popen(
        [sys.executable, "-P", "-m", "podcast_mcp.engines.debleed_workers"],
        stdin=process.PIPE,
        stdout=process.PIPE,
        stderr=process.PIPE,
    )
    child.stdin.write(requests)
    child.stdin.flush()
    return child


@pytest.mark.parametrize("cut", [0, 7])
def test_a_child_whose_parent_goes_away_exits(tracks, cut: int) -> None:
    profiles = {tid: LevelProfile(-60.0, -20.0, -15.0) for tid in tracks}
    ctx = HybridBlockContext(RATE, profiles, replace(CONFIG, block_sec=0.0), None, None)
    block = {tid: arr[:RATE] for tid, arr in tracks.items()}
    message = pickle.dumps(ctx, protocol=5) + pickle.dumps(block, protocol=5)
    child = _child_given(message[: len(message) - cut])
    child.stdout.close()
    child.stdin.close()
    assert child.wait(timeout=120) == 0
    assert b"Traceback" not in child.stderr.read()
    child.stderr.close()


@posix_only
def test_cancel_reaches_the_children_from_a_prepare_run(
    tmp_path: Path, started, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(debleed_workers, "available_ram_bytes", lambda: 64 << 30)
    reported: list[str] = []

    class Progress(NullProgress):
        def message(self, task_id: str, text: str, *, phase: str | None = None) -> None:
            reported.append(text)

    path = block_project(tmp_path / "ep")
    with use_hardware_profile(cpu_only_profile(2)), pytest.raises(CancelledProgress):
        prepare_debleed(
            ProjectWorkspace.open(path),
            "DebleedTracks",
            {"force": True},
            progress=Progress(),
            cancel_check=lambda: any("block 1 of" in text for text in reported),
        )
    assert f"Removing bleed, block 1 of {BLOCKS}" in reported
    assert not any("block 2 of" in text for text in reported)
    assert [child.returncode for child in started] == [-signal.SIGKILL] * 2
    assert not list((path.parent / "artifacts" / "debleed").iterdir())
