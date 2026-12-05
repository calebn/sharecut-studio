"""Build segment folders and bundles for the segment tests."""

from __future__ import annotations

import errno
import io
import itertools
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from podcast_mcp.segments.model import (
    SEGMENT_JSON,
    MediaEntry,
    SegmentClip,
    SegmentFile,
    segment_id_for,
    segment_json,
)
from podcast_mcp.segments.store import sha256_file

_COUNTER = itertools.count(1)


def make_segment_dir(
    root: Path,
    *,
    name: str = "Warm Intro",
    audio: bytes = b"fLaC-one",
    kind: str = "intro",
    fader_db: float = 0.0,
) -> Path:
    folder = root / f"seg-{next(_COUNTER):04d}"
    folder.mkdir(parents=True)
    (folder / "clip-01.flac").write_bytes(audio)
    segment = SegmentFile.model_validate(
        {
            "id": segment_id_for(name),
            "name": name,
            "kind": kind,
            "role": "intro",
            "fader_db": fader_db,
            "clips": [SegmentClip(audio="clip-01.flac", offset_sec=0, duration_sec=2.0)],
            "media": {
                "clip-01.flac": MediaEntry(
                    sha256=sha256_file(folder / "clip-01.flac"), bytes=len(audio)
                )
            },
        }
    )
    (folder / SEGMENT_JSON).write_text(segment_json(segment), encoding="utf-8")
    return folder


def rewrite_zip(src: Path, dest: Path, *, replace: dict[str, bytes] | None = None) -> Path:
    """Copy a zip, swapping the bytes of some entries."""
    replace = replace or {}
    with zipfile.ZipFile(src) as source, zipfile.ZipFile(dest, "w") as target:
        for info in source.infolist():
            target.writestr(info.filename, replace.get(info.filename, source.read(info)))
    return dest


def corrupt_zip_entry(src: Path, dest: Path, entry_name: str, kind: str) -> Path:
    """Copy a zip placing ``entry_name`` first and corrupting it for a real stdlib error.

    ``kind`` is one of ``"bzip2"`` (``OSError``), ``"lzma"`` (``lzma.LZMAError``),
    ``"unsupported"`` (``NotImplementedError``) or ``"encrypted"`` (``RuntimeError``).
    """
    with zipfile.ZipFile(src) as source:
        entries = [(info.filename, source.read(info)) for info in source.infolist()]
    ordered = [pair for pair in entries if pair[0] == entry_name] + [
        pair for pair in entries if pair[0] != entry_name
    ]
    assert ordered and ordered[0][0] == entry_name
    compression = {
        "bzip2": zipfile.ZIP_BZIP2,
        "lzma": zipfile.ZIP_LZMA,
        "unsupported": zipfile.ZIP_STORED,
        "encrypted": zipfile.ZIP_STORED,
    }[kind]
    with zipfile.ZipFile(dest, "w") as target:
        for idx, (name, data) in enumerate(ordered):
            target.writestr(
                name, data, compress_type=compression if idx == 0 else zipfile.ZIP_STORED
            )
    raw = bytearray(dest.read_bytes())
    header_end = 30 + len(entry_name.encode("utf-8"))
    cdir = raw.index(b"PK\x01\x02")
    if kind == "bzip2":
        raw[header_end + 1] ^= 0xFF
        raw[header_end + 2] ^= 0xFF
    elif kind == "lzma":
        raw[header_end + 4] = 0xFF
    elif kind == "unsupported":
        raw[8:10] = (99).to_bytes(2, "little")
        raw[cdir + 10 : cdir + 12] = (99).to_bytes(2, "little")
    elif kind == "encrypted":
        raw[6:8] = (1).to_bytes(2, "little")
        raw[cdir + 8 : cdir + 10] = (1).to_bytes(2, "little")
    dest.write_bytes(bytes(raw))
    return dest


class _FullWriter(io.BytesIO):
    def write(self, _buffer: Any) -> int:
        raise OSError(errno.ENOSPC, "No space left on device")


def enospc_atomic_write(dest: Path, write: Callable[[IO[bytes]], object], **_kwargs: Any) -> Path:
    """Drop-in replacement for ``atomic_write`` whose target raises ``ENOSPC`` on write."""
    write(_FullWriter())
    return dest
