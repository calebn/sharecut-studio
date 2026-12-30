"""Tests for shared cross-process locked host preferences (``util/host_prefs.py``)."""

from __future__ import annotations

import bz2
import hashlib
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml

from podcast_mcp.engines.models.whisper import (
    bootstrap_whisper_model,
    persist_whisper_model,
    prefs_path,
    read_whisper_model_pref,
)
from podcast_mcp.engines.video_openh264 import OpenH264Platform
from podcast_mcp.services.media import (
    OpenH264HttpResponse,
    OpenH264PinnedDigest,
    OpenH264Service,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.host_prefs import (
    host_prefs_path,
    mutate_host_prefs,
    prefs_lock_path,
    read_host_prefs,
    read_host_prefs_best_effort,
)

_ELF_BYTES = b"\x7fELF\x02\x01\x01\x00" + bytes(range(256)) * 8


def _make_offline_openh264(cache_root: Path) -> OpenH264Service:
    archive = bz2.compress(_ELF_BYTES)
    digest = OpenH264PinnedDigest(
        archive_sha256=hashlib.sha256(archive).hexdigest(),
        library_sha256=hashlib.sha256(_ELF_BYTES).hexdigest(),
    )
    return OpenH264Service(
        cache_root=cache_root,
        platform=OpenH264Platform("linux", "x86_64"),
        hw_encoder_probe=lambda: False,
        transport=lambda _url, *, max_bytes, timeout_sec: OpenH264HttpResponse(200, {}, [archive]),
        pinned_digests={("linux", "x86_64"): digest},
    )


def test_paths_and_absent_read_creates_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_root = tmp_path / "fresh_cache"
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(cache_root))

    missing = tmp_path / "never_created" / "prefs.yaml"
    assert read_host_prefs(missing) == {}
    assert read_host_prefs_best_effort(missing) == {}
    assert not missing.parent.exists()
    assert not prefs_lock_path(missing).exists()

    assert host_prefs_path() == cache_root / "prefs.yaml"
    assert prefs_path() == host_prefs_path()
    assert prefs_lock_path(host_prefs_path()) == cache_root / "prefs.yaml.lock"
    assert read_whisper_model_pref() is None
    assert not prefs_lock_path(host_prefs_path()).exists()


def test_read_empty_and_non_string_keys_and_mutate(tmp_path: Path) -> None:
    path = tmp_path / "prefs.yaml"
    path.write_text("# comment only\n", encoding="utf-8")
    assert read_host_prefs(path) == {}

    path.write_text("123: numeric_key\nwhisper_model: base.en\n", encoding="utf-8")
    assert read_host_prefs(path) == {"whisper_model": "base.en"}

    updated, ret = mutate_host_prefs(path, lambda d: d.setdefault("video_ever_used", True))
    assert ret is True
    assert updated == {"video_ever_used": True, "whisper_model": "base.en"}
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == updated


@pytest.mark.parametrize(
    "raw_corrupt",
    [
        b"whisper_model: large-v3\n{not valid yaml",
        b":::broken:::\n\t[",
        b"- list\n- not a mapping\n",
        b"just a scalar\n",
        b"whisper_model: base.en\nbad_date: 2026-02-31\n",
        b"\xff\xfe\xfd",
    ],
)
def test_corrupt_prefs_fail_closed_on_write_and_recover_on_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    raw_corrupt: bytes,
) -> None:
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(cache_root))
    path = cache_root / "prefs.yaml"
    path.write_bytes(raw_corrupt)

    with pytest.raises(CodedValueError) as read_exc:
        read_host_prefs(path)
    assert read_exc.value.code == "host_prefs_corrupt"
    assert path.read_bytes() == raw_corrupt

    called = False

    def _updater(prefs: dict[str, Any]) -> None:
        nonlocal called
        called = True
        prefs["whisper_model"] = "tiny.en"

    with pytest.raises(CodedValueError) as mut_exc:
        mutate_host_prefs(path, _updater)
    assert mut_exc.value.code == "host_prefs_corrupt"
    assert called is False
    assert path.read_bytes() == raw_corrupt

    with pytest.raises(CodedValueError) as whisper_exc:
        persist_whisper_model("tiny.en")
    assert whisper_exc.value.code == "host_prefs_corrupt"
    assert path.read_bytes() == raw_corrupt

    svc = _make_offline_openh264(cache_root)
    with pytest.raises(CodedValueError) as mark_exc:
        svc.mark_video_used()
    assert mark_exc.value.code == "host_prefs_corrupt"
    assert path.read_bytes() == raw_corrupt

    with pytest.raises(CodedValueError) as enable_exc:
        svc.enable(acknowledged_cisco_notice=True)
    assert enable_exc.value.code == "host_prefs_corrupt"
    assert path.read_bytes() == raw_corrupt

    with caplog.at_level(logging.WARNING, logger="podcast_mcp.util.host_prefs"):
        recovered = read_host_prefs_best_effort(path)
    assert recovered == {}
    assert any("Ignoring unreadable host preferences" in rec.message for rec in caplog.records)
    assert path.read_bytes() == raw_corrupt


def test_read_best_effort_handles_stat_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "locked_dir" / "prefs.yaml"
    real_is_file = Path.is_file

    def _refuse_stat(self: Path) -> bool:
        if self == path:
            raise PermissionError(13, "Permission denied", str(self))
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", _refuse_stat)
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.util.host_prefs"):
        assert read_host_prefs_best_effort(path) == {}
    assert any("Ignoring unreadable host preferences" in rec.message for rec in caplog.records)


def test_bootstrap_whisper_reports_corrupt_prefs_without_wiping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(cache_root))
    raw = b"video_ever_used: true\n{broken"
    path = cache_root / "prefs.yaml"
    path.write_bytes(raw)

    with patch("faster_whisper.WhisperModel", return_value=MagicMock()):
        out = bootstrap_whisper_model("tiny")

    assert out["ok"] is True
    assert out["persist_error"]
    assert path.read_bytes() == raw


def test_barrier_synchronized_multithread_concurrent_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(cache_root))
    path = cache_root / "prefs.yaml"
    path.write_text("custom_keep: preserved\n", encoding="utf-8")

    svc = _make_offline_openh264(cache_root)
    rounds = 15
    models = ("tiny.en", "base.en", "small.en")
    barrier = threading.Barrier(4)
    errors: list[BaseException] = []

    def _whisper_worker(worker_id: int) -> None:
        try:
            for step in range(rounds):
                barrier.wait(timeout=10.0)
                persist_whisper_model(models[(step + worker_id) % len(models)])
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    def _video_used_worker() -> None:
        try:
            for _ in range(rounds):
                barrier.wait(timeout=10.0)
                svc.mark_video_used()
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    def _openh264_state_worker() -> None:
        try:
            for step in range(rounds):
                barrier.wait(timeout=10.0)
                if step % 2 == 0:
                    svc.enable(acknowledged_cisco_notice=True)
                else:
                    svc.disable()
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            errors.append(exc)

    threads = [
        threading.Thread(target=_whisper_worker, args=(0,)),
        threading.Thread(target=_whisper_worker, args=(1,)),
        threading.Thread(target=_video_used_worker),
        threading.Thread(target=_openh264_state_worker),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30.0)
        assert not thread.is_alive()

    assert errors == []
    saved = read_host_prefs(path)
    assert saved["custom_keep"] == "preserved"
    assert saved["whisper_model"] in models
    assert saved["video_ever_used"] is True
    assert isinstance(saved["openh264"], dict)
    assert saved["openh264"]["status"] in {"enabled", "disabled"}


def test_cross_process_lock_contention_raises_host_prefs_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(cache_root))
    path = cache_root / "prefs.yaml"
    path.write_text("whisper_model: base.en\n", encoding="utf-8")

    holder_script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from podcast_mcp.util.file_locks import hold_shared_file_lock\n"
        "from podcast_mcp.util.host_prefs import mutate_host_prefs, prefs_lock_path\n"
        "prefs = Path(sys.argv[1])\n"
        "with hold_shared_file_lock(prefs_lock_path(prefs), timeout=10.0):\n"
        "    print('LOCKED', flush=True)\n"
        "    sys.stdin.readline()\n"
        "    mutate_host_prefs(prefs, lambda d: d.__setitem__('from_child', True))\n"
    )
    env = os.environ.copy()
    env["PODCAST_MCP_CACHE"] = str(cache_root)
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_script, str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        assert proc.stdout is not None and proc.stdin is not None
        ready = proc.stdout.readline().strip()
        assert ready == "LOCKED", proc.stderr.read() if proc.stderr else ""

        with pytest.raises(CodedValueError) as busy_exc:
            mutate_host_prefs(
                path,
                lambda d: d.__setitem__("from_parent", True),
                timeout=0.05,
            )
        assert busy_exc.value.code == "host_prefs_busy"
        assert yaml.safe_load(path.read_text(encoding="utf-8")) == {"whisper_model": "base.en"}

        proc.stdin.write("GO\n")
        proc.stdin.flush()
        out_err = proc.communicate(timeout=15.0)
        assert proc.returncode == 0, out_err[1]
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)

    mutate_host_prefs(path, lambda d: d.__setitem__("from_parent", True), timeout=5.0)
    final = read_host_prefs(path)
    assert final == {"from_child": True, "from_parent": True, "whisper_model": "base.en"}


def test_cross_process_concurrent_whisper_and_openh264_writes_preserve_both(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cache_root = tmp_path / "cache"
    cache_root.mkdir()
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(cache_root))
    path = cache_root / "prefs.yaml"
    path.write_text("unrelated: kept\n", encoding="utf-8")

    whisper_script = (
        "import sys\n"
        "from podcast_mcp.engines.models.whisper import persist_whisper_model\n"
        "print('READY', flush=True)\n"
        "sys.stdin.readline()\n"
        "for model in ('tiny.en', 'base.en', 'small.en') * 5:\n"
        "    persist_whisper_model(model)\n"
    )
    openh264_script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from podcast_mcp.services.media import OpenH264Service\n"
        "svc = OpenH264Service(cache_root=Path(sys.argv[1]))\n"
        "print('READY', flush=True)\n"
        "sys.stdin.readline()\n"
        "for _ in range(15):\n"
        "    svc.mark_video_used()\n"
    )

    env = os.environ.copy()
    env["PODCAST_MCP_CACHE"] = str(cache_root)
    p_whisper = subprocess.Popen(
        [sys.executable, "-c", whisper_script],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    p_video = subprocess.Popen(
        [sys.executable, "-c", openh264_script, str(cache_root)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    try:
        for proc in (p_whisper, p_video):
            assert proc.stdout is not None and proc.stdin is not None
            assert proc.stdout.readline().strip() == "READY", (
                proc.stderr.read() if proc.stderr else ""
            )
        for proc in (p_whisper, p_video):
            assert proc.stdin is not None
            proc.stdin.write("GO\n")
            proc.stdin.flush()
        for proc in (p_whisper, p_video):
            _, stderr = proc.communicate(timeout=30.0)
            assert proc.returncode == 0, stderr
    finally:
        for proc in (p_whisper, p_video):
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5.0)

    final = read_host_prefs(path)
    assert final["unrelated"] == "kept"
    assert final["whisper_model"] == "small.en"
    assert final["video_ever_used"] is True


def test_read_host_prefs_byte_cache_invalidation_and_deepcopy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.util import host_prefs as hp_mod

    path = tmp_path / "prefs.yaml"
    path.write_text("whisper_model: base.en\nnested:\n  flag: true\n", encoding="utf-8")

    parses = 0
    real_load = yaml.safe_load

    def counted_load(text: str) -> Any:
        nonlocal parses
        parses += 1
        return real_load(text)

    monkeypatch.setattr(hp_mod.yaml, "safe_load", counted_load)

    first = read_host_prefs(path)
    assert parses == 1
    first["nested"]["flag"] = False
    first["extra"] = 123

    second = read_host_prefs(path)
    assert parses == 1
    assert second == {"whisper_model": "base.en", "nested": {"flag": True}}

    # Same-length edit invalidates immediately.
    path.write_text("whisper_model: tiny.en\nnested:\n  flag: true\n", encoding="utf-8")
    third = read_host_prefs(path)
    assert parses == 2
    assert third["whisper_model"] == "tiny.en"

    # Corrupt edit still fails closed without serving stale cached dict.
    path.write_bytes(b"whisper_model: [broken")
    with pytest.raises(CodedValueError) as exc:
        read_host_prefs(path)
    assert exc.value.code == "host_prefs_corrupt"


def test_read_host_prefs_best_effort_freezes_lock_inside_frozen_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.util import host_prefs as hp_mod
    from podcast_mcp.util.batch_scope import frozen_state

    path = tmp_path / "prefs.yaml"
    path.write_text("whisper_model: base.en\n", encoding="utf-8")

    locks = 0
    real_lock = hp_mod.hold_shared_file_lock

    def counted_lock(*args: Any, **kwargs: Any) -> Any:
        nonlocal locks
        locks += 1
        return real_lock(*args, **kwargs)

    monkeypatch.setattr(hp_mod, "hold_shared_file_lock", counted_lock)

    with frozen_state():
        for _ in range(5):
            got = read_host_prefs_best_effort(path)
            assert got == {"whisper_model": "base.en"}
            got["mutated"] = True
    assert locks == 1

    # External edit after frozen_state() is immediately visible.
    path.write_text("whisper_model: small.en\n", encoding="utf-8")
    assert read_host_prefs_best_effort(path) == {"whisper_model": "small.en"}
    assert locks == 2
