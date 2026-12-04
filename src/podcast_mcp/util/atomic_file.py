from __future__ import annotations

import contextlib
import os
import secrets
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import IO
from zipfile import ZIP_STORED, ZipFile

from podcast_mcp.util import host_platform

_MAX_TEMP_NAME_UTF8_BYTES = 180
_MAX_TEMP_NAME_NFD_BYTES = 255


def _temp_sibling_name(dest_name: str, token: str) -> str:
    """Build a hidden sibling temp filename bounded within POSIX/macOS NAME_MAX."""
    suffix = f".{token}.tmp"
    if not dest_name:
        return suffix
    full = f".{dest_name}{suffix}"
    if (
        len(full.encode("utf-8")) <= _MAX_TEMP_NAME_UTF8_BYTES
        and len(unicodedata.normalize("NFD", full).encode("utf-8")) <= _MAX_TEMP_NAME_NFD_BYTES
    ):
        return full

    utf8_budget = _MAX_TEMP_NAME_UTF8_BYTES - 1 - len(suffix.encode("utf-8"))
    nfd_budget = (
        _MAX_TEMP_NAME_NFD_BYTES - 1 - len(unicodedata.normalize("NFD", suffix).encode("utf-8"))
    )
    if utf8_budget <= 0 or nfd_budget <= 0:
        return suffix

    prefix_chars: list[str] = []
    utf8_used = 0
    nfd_used = 0
    for char in dest_name:
        char_utf8 = len(char.encode("utf-8"))
        char_nfd = len(unicodedata.normalize("NFD", char).encode("utf-8"))
        if utf8_used + char_utf8 > utf8_budget or nfd_used + char_nfd > nfd_budget:
            break
        prefix_chars.append(char)
        utf8_used += char_utf8
        nfd_used += char_nfd

    prefix = "".join(prefix_chars).rstrip(".")
    if not prefix:
        return suffix
    return f".{prefix}{suffix}"


def atomic_write(
    dest: Path,
    write: Callable[[IO[bytes]], object],
    *,
    mode: int | None = None,
    creation_mode: int = 0o600,
    prepare_temp: Callable[[Path], object] | None = None,
) -> Path:
    """Write bytes to a unique sibling, then publish them durably."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp: Path | None = None

    def prepare(path: Path) -> None:
        if mode is not None:
            os.chmod(path, mode)
        if prepare_temp is not None:
            prepare_temp(path)

    try:
        for _ in range(10):
            candidate = dest.with_name(_temp_sibling_name(dest.name, secrets.token_hex(8)))
            try:
                with open(
                    candidate, "xb", opener=lambda path, flags: os.open(path, flags, creation_mode)
                ) as handle:
                    temp = candidate
                    write(handle)
                    handle.flush()
            except FileExistsError:
                if temp is not None:
                    raise
                continue
            break
        else:
            raise FileExistsError(f"could not create temporary file for {dest}")
        assert temp is not None
        return publish_completed_file(temp, dest, prepare_temp=prepare)
    finally:
        if temp is not None:
            with contextlib.suppress(OSError):
                temp.unlink(missing_ok=True)


def write_zip_atomic(
    dest: Path,
    write_members: Callable[[ZipFile], None],
    *,
    compression: int = ZIP_STORED,
    creation_mode: int = 0o600,
) -> Path:
    def write(handle: IO[bytes]) -> None:
        with ZipFile(handle, "w", compression=compression) as archive:
            write_members(archive)

    return atomic_write(dest, write, creation_mode=creation_mode)


def publish_completed_file(
    temp: Path,
    dest: Path,
    *,
    prepare_temp: Callable[[Path], object] | None = None,
    before_replace: Callable[[], object] | None = None,
) -> Path:
    """Fsync a complete temp file, then replace its destination and fsync the directory."""
    try:
        with temp.open("r+b" if host_platform.current().is_nt else "rb") as handle:
            if prepare_temp is not None:
                prepare_temp(temp)
            os.fsync(handle.fileno())
        if before_replace is not None:
            before_replace()
        os.replace(temp, dest)
        _fsync_directory(dest.parent)
        return dest
    finally:
        with contextlib.suppress(OSError):
            temp.unlink(missing_ok=True)


def _fsync_directory(directory: Path) -> None:
    if not host_platform.current().is_posix:
        return
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
