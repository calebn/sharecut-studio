from __future__ import annotations

import json
import os
import subprocess
import sys
import unicodedata
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

import pytest

from podcast_mcp.util import atomic_file, host_platform
from podcast_mcp.util.atomic_json import copy_file_atomic, write_text_atomic
from podcast_mcp.util.host_platform import MACOS, WINDOWS


def test_atomic_write_uses_unique_siblings_and_replaces(tmp_path: Path) -> None:
    dest = tmp_path / "nested" / "project.json"
    names: list[str] = []

    def fill(handle) -> None:
        names.append(Path(handle.name).name)
        handle.write(b"new")

    dest.parent.mkdir()
    dest.write_bytes(b"corrupt")
    assert atomic_file.atomic_write(dest, fill) == dest
    assert atomic_file.atomic_write(dest, fill) == dest
    assert len(set(names)) == 2
    assert all(name.startswith(".project.json.") and name.endswith(".tmp") for name in names)
    assert dest.read_bytes() == b"new"
    assert list(dest.parent.iterdir()) == [dest]


def test_atomic_write_failure_leaves_destination_and_cleans_temp(tmp_path: Path) -> None:
    dest = tmp_path / "state.json"
    dest.write_bytes(b"old")

    def fail(handle) -> None:
        handle.write(b"partial")
        raise RuntimeError("write failed")

    with pytest.raises(RuntimeError, match="write failed"):
        atomic_file.atomic_write(dest, fail)
    with (
        patch.object(atomic_file.os, "replace", side_effect=OSError("replace failed")),
        pytest.raises(OSError, match="replace failed"),
    ):
        atomic_file.atomic_write(dest, lambda handle: handle.write(b"new"))
    assert dest.read_bytes() == b"old"
    assert list(tmp_path.glob(".state.json.*.tmp")) == []


def test_failed_zip_member_preserves_the_previous_archive(tmp_path: Path) -> None:
    dest = tmp_path / "session.zip"
    atomic_file.write_zip_atomic(dest, lambda archive: archive.writestr("session.rpp", b"saved"))

    def fail(archive: ZipFile) -> None:
        archive.writestr("other.rpp", b"unfinished")
        raise OSError("media unavailable")

    with pytest.raises(OSError, match="media unavailable"):
        atomic_file.write_zip_atomic(dest, fail)
    with ZipFile(dest) as archive:
        assert archive.namelist() == ["session.rpp"]
        assert archive.read("session.rpp") == b"saved"
    assert list(tmp_path.iterdir()) == [dest]


def test_atomic_write_fsyncs_before_publishing_mode_zero(tmp_path: Path) -> None:
    dest = tmp_path / "private.bin"
    atomic_file.atomic_write(dest, lambda handle: handle.write(b"secret"), mode=0)
    assert dest.stat().st_mode & 0o777 == 0
    dest.chmod(0o600)
    assert dest.read_bytes() == b"secret"


def test_publish_completed_file_fsyncs_then_calls_hook_then_replaces(tmp_path: Path) -> None:
    temp = tmp_path / "render.partial.wav"
    dest = tmp_path / "render.wav"
    temp.write_bytes(b"RIFF")
    events: list[str] = []
    real_fsync = os.fsync
    real_replace = os.replace

    def fsync(fd: int) -> None:
        events.append("fsync")
        real_fsync(fd)

    def replace(src: Path, target: Path) -> None:
        events.append("replace")
        real_replace(src, target)

    with (
        patch.object(atomic_file.os, "fsync", side_effect=fsync),
        patch.object(atomic_file.os, "replace", side_effect=replace),
    ):
        atomic_file.publish_completed_file(temp, dest, before_replace=lambda: events.append("hook"))
    assert events == ["fsync", "hook", "replace", "fsync"]
    assert dest.read_bytes() == b"RIFF"
    assert not temp.exists()


def test_publish_completed_file_preserves_old_dest_on_hook_error(tmp_path: Path) -> None:
    temp = tmp_path / "render.partial.wav"
    dest = tmp_path / "render.wav"
    temp.write_bytes(b"new")
    dest.write_bytes(b"old")

    def fail() -> None:
        raise ValueError("stale source")

    with pytest.raises(ValueError, match="stale source"):
        atomic_file.publish_completed_file(temp, dest, before_replace=fail)
    assert dest.read_bytes() == b"old"
    assert not temp.exists()


def test_publish_completed_file_keeps_old_dest_when_file_fsync_fails(tmp_path: Path) -> None:
    temp = tmp_path / "render.partial.wav"
    dest = tmp_path / "render.wav"
    temp.write_bytes(b"new")
    dest.write_bytes(b"old")
    with (
        patch.object(atomic_file.os, "fsync", side_effect=OSError("sync failed")),
        pytest.raises(OSError, match="sync failed"),
    ):
        atomic_file.publish_completed_file(temp, dest)
    assert dest.read_bytes() == b"old"
    assert not temp.exists()


def test_atomic_write_cancellation_keeps_primary_error(tmp_path: Path) -> None:
    dest = tmp_path / "state.json"
    dest.write_bytes(b"old")

    def cancel(handle) -> None:
        handle.write(b"partial")
        raise KeyboardInterrupt("cancelled")

    with pytest.raises(KeyboardInterrupt, match="cancelled"):
        atomic_file.atomic_write(dest, cancel)
    assert dest.read_bytes() == b"old"
    assert list(tmp_path.glob(".state.json.*.tmp")) == []


def test_publish_directory_sync_failure_is_best_effort(tmp_path: Path) -> None:
    temp = tmp_path / "render.partial.wav"
    dest = tmp_path / "render.wav"
    temp.write_bytes(b"new")
    with patch.object(atomic_file.os, "open", side_effect=OSError("directory unavailable")):
        assert atomic_file.publish_completed_file(temp, dest) == dest
    assert dest.read_bytes() == b"new"


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX descriptor flags")
def test_windows_publication_syncs_writable_descriptor(tmp_path: Path, host) -> None:
    import fcntl

    temp = tmp_path / "completed.tmp"
    dest = tmp_path / "published.bin"
    temp.write_bytes(b"new")
    real_fsync = os.fsync

    def require_writable(fd: int) -> None:
        assert fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDWR
        real_fsync(fd)

    windows_os = Mock(wraps=os)
    windows_os.fsync = require_writable
    host(WINDOWS)
    with patch.object(atomic_file, "os", windows_os):
        assert atomic_file.publish_completed_file(temp, dest) == dest
    assert dest.read_bytes() == b"new"


@pytest.mark.skipif(os.name != "posix", reason="POSIX read-only temp contract")
def test_posix_publication_accepts_read_only_completed_temp(tmp_path: Path) -> None:
    temp = tmp_path / "completed.tmp"
    dest = tmp_path / "published.bin"
    temp.write_bytes(b"read only")
    temp.chmod(0o400)
    assert atomic_file.publish_completed_file(temp, dest) == dest
    assert dest.read_bytes() == b"read only"
    assert dest.stat().st_mode & 0o777 == 0o400


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX umask")
@pytest.mark.parametrize(("mask", "public_mode"), [("022", 0o644), ("027", 0o640), ("077", 0o600)])
def test_creation_modes_follow_caller_policy_under_umask(
    tmp_path: Path, mask: str, public_mode: int
) -> None:
    script = """
import json
import os
import sys
from pathlib import Path
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.atomic_json import copy_file_atomic, write_text_atomic

root = Path(sys.argv[1])
os.umask(int(sys.argv[2], 8))
atomic_write(root / "private", lambda handle: handle.write(b"private"))
atomic_write(root / "public", lambda handle: handle.write(b"public"), creation_mode=0o666)
write_text_atomic(root / "text", "text", creation_mode=0o666)
source = root / "source"
source.write_bytes(b"source")
source.chmod(0o640)
copy_file_atomic(source, root / "copy")
assert (root / "private").read_bytes() == b"private"
assert (root / "public").read_bytes() == b"public"
assert (root / "text").read_text() == "text"
assert (root / "copy").read_bytes() == b"source"
print(json.dumps({name: (root / name).stat().st_mode & 0o777
                  for name in ("private", "public", "text", "copy")}))
"""
    result = subprocess.check_output([sys.executable, "-c", script, str(tmp_path), mask], text=True)
    assert json.loads(result) == {
        "private": 0o600,
        "public": public_mode,
        "text": public_mode,
        "copy": 0o640,
    }


def test_temp_sibling_name_preserves_normal_names_and_bounds_long_utf8_and_nfd() -> None:
    suffix_id = "0000111122223333"
    for normal in ("project.json", ".journal.json", "a" * 158):
        assert atomic_file._temp_sibling_name(normal, suffix_id) == f".{normal}.{suffix_id}.tmp"

    for long_name in (
        "é" * 120 + ".wav",
        "é" * 79,
        "한" * 100 + ".wav",
        "a" * 157 + ".wav",
        "a" * 245,
    ):
        temp_name = atomic_file._temp_sibling_name(long_name, suffix_id)
        assert temp_name.startswith(".")
        assert temp_name.endswith(f".{suffix_id}.tmp")
        assert not temp_name.endswith(f"..{suffix_id}.tmp")
        assert len(temp_name.encode("utf-8")) <= 180
        assert len(unicodedata.normalize("NFD", temp_name).encode("utf-8")) <= 255

    assert atomic_file._temp_sibling_name("", suffix_id) == f".{suffix_id}.tmp"
    assert atomic_file._temp_sibling_name("." * 200, suffix_id) == f".{suffix_id}.tmp"
    huge_suffix = "x" * 200
    assert atomic_file._temp_sibling_name("foo.wav", huge_suffix) == f".{huge_suffix}.tmp"


def test_atomic_helpers_succeed_on_near_name_max_destinations(tmp_path: Path) -> None:
    def near_limit_name(tag: str) -> str:
        prefix = "é" * 10 + f"-{tag}-"
        suffix = ".partial.wav"
        pad = 245 - len(prefix.encode("utf-8")) - len(suffix.encode("utf-8"))
        name = f"{prefix}{'a' * pad}{suffix}"
        assert len(name.encode("utf-8")) == 245
        assert len(unicodedata.normalize("NFD", name).encode("utf-8")) <= 255
        return name

    seen_temp_names: list[str] = []
    raw_dest = tmp_path / near_limit_name("raw")

    def fill(handle) -> None:
        seen_temp_names.append(Path(handle.name).name)
        handle.write(b"RIFF-RAW")

    assert atomic_file.atomic_write(raw_dest, fill) == raw_dest
    assert raw_dest.read_bytes() == b"RIFF-RAW"
    assert len(seen_temp_names) == 1
    assert len(seen_temp_names[0].encode("utf-8")) <= 180
    assert len(unicodedata.normalize("NFD", seen_temp_names[0]).encode("utf-8")) <= 255

    text_dest = tmp_path / near_limit_name("txt")
    assert write_text_atomic(text_dest, "hello near limit\n") == text_dest
    assert text_dest.read_text(encoding="utf-8") == "hello near limit\n"

    src = tmp_path / "source.wav"
    src.write_bytes(b"RIFF-COPY")
    copy_dest = tmp_path / near_limit_name("cpy")
    assert copy_file_atomic(src, copy_dest) == copy_dest
    assert copy_dest.read_bytes() == b"RIFF-COPY"

    assert list(tmp_path.glob("*.tmp")) == []
    assert list(tmp_path.glob(".*.tmp")) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
        [raw_dest.name, text_dest.name, copy_dest.name, src.name]
    )


def test_write_zip_atomic_supports_compression_and_creation_mode(tmp_path: Path) -> None:
    stored = tmp_path / "stored.zip"
    deflated = tmp_path / "deflated.zip"
    payload = b"ABCD" * 256

    previous = os.umask(0o022) if os.name == "posix" else None
    try:
        atomic_file.write_zip_atomic(stored, lambda archive: archive.writestr("a.txt", payload))
        atomic_file.write_zip_atomic(
            deflated,
            lambda archive: archive.writestr("a.txt", payload),
            compression=ZIP_DEFLATED,
            creation_mode=0o644,
        )
    finally:
        if previous is not None:
            os.umask(previous)

    with ZipFile(stored) as archive:
        assert archive.getinfo("a.txt").compress_type == ZIP_STORED
        assert archive.read("a.txt") == payload
    with ZipFile(deflated) as archive:
        info = archive.getinfo("a.txt")
        assert info.compress_type == ZIP_DEFLATED
        assert info.compress_size < len(payload)
        assert archive.read("a.txt") == payload
    if os.name == "posix":
        assert stored.stat().st_mode & 0o777 == 0o600
        assert deflated.stat().st_mode & 0o777 == 0o644
    assert list(tmp_path.glob(".*.tmp")) == []


def test_atomic_create_new_publishes_a_file_and_leaves_no_staged_sibling(tmp_path: Path) -> None:
    dest = tmp_path / "raw" / "a.wav"

    atomic_file.atomic_create_new(dest, lambda handle: handle.write(b"fresh"))

    assert dest.read_bytes() == b"fresh"
    assert [p.name for p in dest.parent.iterdir()] == ["a.wav"]


def test_publish_no_clobber_keeps_a_file_that_is_already_there(tmp_path: Path) -> None:
    dest = tmp_path / "a.wav"
    dest.write_bytes(b"theirs")
    staged = tmp_path / ".a.wav.staged"
    staged.write_bytes(b"ours")

    with pytest.raises(FileExistsError):
        atomic_file.publish_no_clobber(staged, dest)

    assert dest.read_bytes() == b"theirs"
    assert [p.name for p in tmp_path.iterdir()] == ["a.wav"]


def test_atomic_create_new_keeps_a_file_created_during_fsync(tmp_path: Path) -> None:
    dest = tmp_path / "a.wav"
    real_fsync = os.fsync
    armed = [True]

    def fsync(fd: int) -> None:
        if armed[0]:
            armed[0] = False
            dest.write_bytes(b"theirs")
        real_fsync(fd)

    with patch.object(os, "fsync", fsync), pytest.raises(FileExistsError):
        atomic_file.atomic_create_new(dest, lambda handle: handle.write(b"ours"))

    assert dest.read_bytes() == b"theirs"
    assert [p.name for p in tmp_path.iterdir()] == ["a.wav"]


def test_publish_no_clobber_reports_a_filesystem_without_hard_links(tmp_path: Path) -> None:
    staged = tmp_path / ".a.wav.staged"
    staged.write_bytes(b"ours")

    with (
        patch.object(os, "link", side_effect=PermissionError(1, "no links")),
        pytest.raises(atomic_file.NoClobberUnsupported),
    ):
        atomic_file.publish_no_clobber(staged, tmp_path / "a.wav")

    assert [p.name for p in tmp_path.iterdir()] == []


def test_a_windows_disk_without_hard_links_gets_the_file(tmp_path: Path) -> None:
    staged, dest = tmp_path / ".a.wav.staged", tmp_path / "a.wav"
    staged.write_bytes(b"ours")

    class IncorrectFunction(OSError):
        winerror = 1

    with patch.object(os, "link", side_effect=IncorrectFunction(22, "Incorrect function")):
        atomic_file.publish_no_clobber(staged, dest, claim=True)
    assert dest.read_bytes() == b"ours"


def test_a_claimed_name_is_free_again_when_the_file_cannot_be_moved_there(tmp_path: Path) -> None:
    staged = tmp_path / ".a.wav.staged"
    staged.write_bytes(b"ours")

    with (
        patch.object(os, "link", side_effect=PermissionError(1, "no links")),
        patch.object(os, "replace", side_effect=OSError(5, "io error")),
        pytest.raises(OSError, match="io error"),
    ):
        atomic_file.publish_no_clobber(staged, tmp_path / "a.wav", claim=True)

    assert [p.name for p in tmp_path.iterdir()] == []


def test_publish_completed_file_retries_transient_windows_sharing_on_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.util.host_platform import WINDOWS, using

    dest = tmp_path / "episode.sharecut"
    dest.write_bytes(b"old")
    temp = tmp_path / ".episode.sharecut.tmp"
    temp.write_bytes(b"new")
    real_replace = os.replace
    attempts = 0
    monkeypatch.setattr("podcast_mcp.util.atomic_file.time.sleep", lambda _s: None)

    def flaky_replace(src: Path, target: Path) -> None:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            err = PermissionError(13, "sharing violation")
            err.winerror = 32 if attempts == 1 else 5  # type: ignore[attr-defined]
            raise err
        real_replace(src, target)

    with (
        using(WINDOWS, real_syscalls=False),
        patch.object(atomic_file.os, "replace", side_effect=flaky_replace),
    ):
        atomic_file.publish_completed_file(temp, dest)
    assert attempts == 3
    assert dest.read_bytes() == b"new"


def test_publish_completed_file_fails_fast_on_non_transient_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.util.host_platform import WINDOWS, using

    dest = tmp_path / "episode.sharecut"
    temp = tmp_path / ".episode.sharecut.tmp"
    temp.write_bytes(b"new")
    sleeps: list[float] = []
    monkeypatch.setattr("podcast_mcp.util.atomic_file.time.sleep", sleeps.append)
    with (
        using(WINDOWS, real_syscalls=False),
        patch.object(atomic_file.os, "replace", side_effect=PermissionError(13, "denied")),
        pytest.raises(PermissionError, match="denied"),
    ):
        atomic_file.publish_completed_file(temp, dest)
    assert sleeps == []


def test_atomic_file_imports_without_third_party_filelock(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    env = {
        key: val
        for key, val in os.environ.items()
        if key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC")
    }
    env["PYTHONPATH"] = str(repo_root / "src")
    result = subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            (
                "import sys; sys.modules['filelock'] = None; "
                "from podcast_mcp.util.atomic_file import atomic_write, publish_completed_file; "
                "from pathlib import Path; "
                "p = Path(sys.argv[1]) / 'ok.txt'; "
                "atomic_write(p, lambda h: h.write(b'ok')); "
                "assert p.read_bytes() == b'ok'"
            ),
            str(tmp_path),
        ],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("supported", [True, False])
def test_sync_to_disk_flushes_the_drive_on_macos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, supported: bool
) -> None:
    fcntl = pytest.importorskip("fcntl")
    monkeypatch.setattr(fcntl, "F_FULLFSYNC", 51, raising=False)
    asked: list[int] = []

    def full(_fd: int, command: int) -> int:
        asked.append(command)
        if not supported:
            raise OSError("this filesystem can't")
        return 0

    synced: list[int] = []
    monkeypatch.setattr(fcntl, "fcntl", full)
    monkeypatch.setattr(os, "fsync", synced.append)
    target = tmp_path / "video.mp4"
    target.write_bytes(b"x")
    with host_platform.using(MACOS, real_syscalls=False):
        atomic_file.sync_to_disk(target)
    assert asked == [51]
    assert len(synced) == (0 if supported else 1)
