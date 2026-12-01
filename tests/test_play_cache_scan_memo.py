from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

import podcast_mcp.services.document.play_cache as play_module
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document.play_cache import _PlayCache

HOUR_NS = 3600 * 10**9


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(play_module, "_monotonic", fake)
    return fake


@pytest.fixture
def scans(monkeypatch) -> list[Path]:
    """Every ``_cache_last_used`` call; the scan makes two per unprotected file."""
    calls: list[Path] = []
    real = play_module._cache_last_used

    def counting(path: Path) -> float:
        calls.append(path)
        return real(path)

    monkeypatch.setattr(play_module, "_cache_last_used", counting)
    return calls


def _backdate(directory: Path, hours: int = 1) -> None:
    stamp = time.time_ns() - hours * HOUR_NS
    os.utime(directory, ns=(stamp, stamp))


def _populate(cache: _PlayCache, count: int = 3) -> tuple[Path, list[Path]]:
    out_dir = cache.project.artifacts_dir() / "play_cache"
    out_dir.mkdir(parents=True, exist_ok=True)
    files = [out_dir / f"compose_{index}.wav" for index in range(count)]
    for path in files:
        path.write_bytes(b"x")
    return out_dir, files


@pytest.fixture
def cache(minimal_project) -> _PlayCache:
    return _PlayCache(ProjectWorkspace.open(minimal_project))


@pytest.fixture
def memoised(cache, scans, clock) -> tuple[_PlayCache, Path, list[Path]]:
    out_dir, files = _populate(cache)
    cache._play_cache_dir()
    play_module._SCAN_MEMO.clear()
    _backdate(out_dir)
    cache._play_cache_dir()
    assert scans
    scans.clear()
    return cache, out_dir, files


def test_unchanged_backdated_dir_skips_scan_but_refreshes_leases(memoised, scans) -> None:
    cache, out_dir, files = memoised
    stamp = time.time_ns() - 1000 * 10**9
    os.utime(files[0], ns=(stamp, stamp))
    before = out_dir.stat().st_mtime_ns
    cache._play_cache_dir(files[0])
    assert scans == []
    assert files[0].stat().st_atime_ns > stamp
    assert out_dir.stat().st_mtime_ns == before


def test_elapsed_interval_forces_scan(memoised, scans, clock) -> None:
    cache, _, _ = memoised
    clock.now += play_module._PLAY_CACHE_SCAN_INTERVAL_SEC - 1
    cache._play_cache_dir()
    assert scans == []
    clock.now += 2
    cache._play_cache_dir()
    assert scans


def test_put_forces_scan(memoised, scans) -> None:
    cache, out_dir, _ = memoised
    (out_dir / "compose_new.wav").write_bytes(b"x")
    cache._play_cache_dir()
    assert scans


def _assert_rescan_then_memoise(cache: _PlayCache, out_dir: Path, scans: list[Path]) -> None:
    cache._play_cache_dir()
    assert scans
    scans.clear()
    _backdate(out_dir, hours=2)
    cache._play_cache_dir()
    assert scans
    scans.clear()
    cache._play_cache_dir()
    assert scans == []


def test_delete_forces_scan(memoised, scans) -> None:
    cache, out_dir, files = memoised
    before = out_dir.stat().st_mtime_ns
    files[0].unlink()
    assert out_dir.stat().st_mtime_ns != before
    _assert_rescan_then_memoise(cache, out_dir, scans)


def test_rename_forces_scan(memoised, scans) -> None:
    cache, out_dir, files = memoised
    before = out_dir.stat().st_mtime_ns
    files[0].rename(out_dir / "compose_renamed.wav")
    assert out_dir.stat().st_mtime_ns != before
    _assert_rescan_then_memoise(cache, out_dir, scans)


def test_fresh_dir_is_never_memoised(cache, scans) -> None:
    _populate(cache)
    cache._play_cache_dir()
    first = len(scans)
    assert first
    cache._play_cache_dir()
    assert len(scans) == 2 * first
    assert len(play_module._SCAN_MEMO) == 0


def test_atime_only_change_does_not_force_scan(memoised, scans) -> None:
    cache, _, files = memoised
    stat = files[1].stat()
    os.utime(files[1], ns=(time.time_ns(), stat.st_mtime_ns))
    cache._play_cache_dir()
    assert scans == []


def test_changed_caps_force_scan(memoised, scans, monkeypatch) -> None:
    cache, _, _ = memoised
    monkeypatch.setattr(play_module, "_PLAY_CACHE_MAX_FILES", 100)
    cache._play_cache_dir()
    assert scans


def test_scan_that_removed_files_is_not_memoised(cache, scans, monkeypatch) -> None:
    out_dir, _ = _populate(cache)
    cache._play_cache_dir()
    _backdate(out_dir)
    monkeypatch.setattr(play_module, "_PLAY_CACHE_MAX_FILES", 1)
    monkeypatch.setattr(
        play_module,
        "_cache_last_used",
        lambda path: time.time() - 2 * play_module._PLAY_CACHE_MIN_EVICT_AGE_SEC,
    )
    cache._play_cache_dir()
    assert len(list(out_dir.glob("*.wav"))) == 1
    assert len(play_module._SCAN_MEMO) == 0
    _backdate(out_dir, hours=2)
    cache._play_cache_dir()
    assert len(play_module._SCAN_MEMO) == 1


def test_exception_mid_scan_leaves_no_memo(memoised, scans, monkeypatch) -> None:
    cache, _, _ = memoised

    def boom(path: Path) -> float:
        raise RuntimeError("stat failed")

    with monkeypatch.context() as patch:
        patch.setattr(play_module, "_PLAY_CACHE_MAX_FILES", 100)
        patch.setattr(play_module, "_cache_last_used", boom)
        with pytest.raises(RuntimeError):
            cache._play_cache_dir()
    assert len(play_module._SCAN_MEMO) == 0
    scans.clear()
    cache._play_cache_dir()
    assert scans
    assert len(play_module._SCAN_MEMO) == 1


def test_prune_existing_false_early_return_and_fall_through(cache, scans) -> None:
    out_dir, files = _populate(cache)
    cache._play_cache_dir()
    play_module._SCAN_MEMO.clear()
    _backdate(out_dir)
    scans.clear()
    cache._play_cache_dir(files[0], prune_existing=False)
    assert scans == []
    assert len(play_module._SCAN_MEMO) == 0
    missing = out_dir / "compose_missing.wav"
    cache._play_cache_dir(missing, prune_existing=False)
    assert scans
    assert len(play_module._SCAN_MEMO) == 1
    memo = {key: play_module._SCAN_MEMO.get(key) for key in play_module._SCAN_MEMO}
    scans.clear()
    cache._play_cache_dir(files[0], prune_existing=False)
    cache._play_cache_dir(missing, prune_existing=False)
    assert scans == []
    assert {key: play_module._SCAN_MEMO.get(key) for key in play_module._SCAN_MEMO} == memo


def test_instances_of_one_project_share_memo(memoised, scans) -> None:
    cache, _, _ = memoised
    other = _PlayCache(cache.ws)
    other._play_cache_dir()
    assert scans == []


def test_different_projects_do_not_share_memo(memoised, scans, tmp_path) -> None:
    cache, _, _ = memoised
    project = EpisodeProject.create("second", str(tmp_path / "second"))
    project.ensure_dirs()
    other = _PlayCache(ProjectWorkspace.open(save_project(project)))
    out_dir, _ = _populate(other)
    other._play_cache_dir()
    _backdate(out_dir)
    other._play_cache_dir()
    assert scans
    scans.clear()
    cache._play_cache_dir()
    other._play_cache_dir()
    assert scans == []


def test_pinned_age_change_is_seen_after_the_interval(memoised, scans, clock, monkeypatch) -> None:
    cache, _, files = memoised
    ancient = time.time() - 8 * 24 * 3600
    real = play_module._cache_last_used
    monkeypatch.setattr(
        play_module,
        "_cache_last_used",
        lambda path: ancient if path == files[0] else real(path),
    )
    cache._play_cache_dir()
    assert files[0].exists()
    clock.now += play_module._PLAY_CACHE_SCAN_INTERVAL_SEC + 1
    cache._play_cache_dir()
    assert not files[0].exists()


def test_protected_then_unprotected_old_file_is_evicted_after_interval(
    cache, scans, clock, monkeypatch
) -> None:
    out_dir, files = _populate(cache)
    cache._play_cache_dir()
    play_module._SCAN_MEMO.clear()
    _backdate(out_dir)
    ancient = time.time() - 8 * 24 * 3600
    real = play_module._cache_last_used
    monkeypatch.setattr(
        play_module,
        "_cache_last_used",
        lambda path: ancient if path == files[0] else real(path),
    )
    cache._play_cache_dir(files[0])
    assert files[0].exists()
    assert len(play_module._SCAN_MEMO) == 1
    scans.clear()
    cache._play_cache_dir()
    assert scans == []
    assert files[0].exists()
    clock.now += play_module._PLAY_CACHE_SCAN_INTERVAL_SEC + 1
    cache._play_cache_dir()
    assert not files[0].exists()


def test_session_sibling_json_follows_wav_only_on_scan(cache, scans, clock, monkeypatch) -> None:
    out_dir, _ = _populate(cache)
    session_wav = out_dir / "session_abc.wav"
    session_json = out_dir / "session_abc.json"
    session_wav.write_bytes(b"x")
    session_json.write_text("{}")
    cache._play_cache_dir()
    play_module._SCAN_MEMO.clear()
    _backdate(out_dir)
    cache._play_cache_dir()
    assert len(play_module._SCAN_MEMO) == 1
    ancient = time.time() - 8 * 24 * 3600
    real = play_module._cache_last_used
    monkeypatch.setattr(
        play_module,
        "_cache_last_used",
        lambda path: ancient if path == session_wav else real(path),
    )
    scans.clear()
    cache._play_cache_dir()
    assert scans == []
    assert session_wav.exists()
    assert session_json.exists()
    clock.now += play_module._PLAY_CACHE_SCAN_INTERVAL_SEC + 1
    cache._play_cache_dir()
    assert not session_wav.exists()
    assert not session_json.exists()
