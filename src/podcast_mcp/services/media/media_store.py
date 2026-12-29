"""Store uploaded source audio under episode ``raw/`` (shared host + guest)."""

from __future__ import annotations

import contextlib
import logging
import math
import re
import shutil
import time
import uuid
from collections.abc import Callable, Collection, Iterable
from pathlib import Path
from typing import IO

from podcast_mcp.engines.ffmpeg import (
    MAX_PROBED_AUDIO_EXTENT_SEC,
    FFmpegEngine,
    LateMpegAudioError,
)
from podcast_mcp.engines.media_names import (
    claim_path,
    create_empty,
    fill_claimed,
    numbered_names,
)
from podcast_mcp.engines.media_names import (
    is_reserved_raw_path as is_reserved_raw_path,
)
from podcast_mcp.engines.media_names import (
    reserved_raw_paths as reserved_raw_paths,
)
from podcast_mcp.engines.opposite_sides import side_to_keep
from podcast_mcp.engines.track_media import is_regenerated_path
from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.models.episode import EpisodeProject, workspace_artifacts_dir
from podcast_mcp.services.media.import_staging import (
    stage_complete_upload,
    stage_complete_upload_from_parts,
    staged_batch_dir,
    touch_batch_dir,
    validate_batch_id,
)
from podcast_mcp.services.media.media_store_results import (
    UploadChunkDone,
    UploadChunkPending,
    UploadChunkStaged,
    UploadedFile,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.atomic_json import copy_file_atomic, write_bytes_atomic, write_text_atomic
from podcast_mcp.util.body_limits import env_max_bytes
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.plain_text import is_hidden_char
from podcast_mcp.util.process import CalledProcessError, SpawnUnavailableError, TimeoutExpired
from podcast_mcp.util.text import size_text
from podcast_mcp.util.write_failure import (
    ProjectWriteFailedError,
    full_disk_told,
    project_write_failed,
)

log = logging.getLogger(__name__)

ALLOWED_AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".m4a", ".flac", ".aiff", ".aif", ".ogg"})

#: What ``atomic_write`` and a folder import call a file until it is whole.
_LEFTOVER_RE = re.compile(r"\..*\.[0-9a-f]{16}\.tmp|\.consolidate-[0-9a-f]{8}\.wav", re.DOTALL)

_NAME_MAX_CHARS = 80
_NAME_MAX_BYTES = 200

_DEFAULT_MEDIA_MAX = 2 * 1024 * 1024 * 1024  # two hours of 24-bit stereo
_DEFAULT_CHUNK_MAX = 4 * 1024 * 1024
_UPLOAD_TTL_SEC = 3600
#: What uploads may hold until they are imported: every track of a long show at once, but not
#: the whole disk, since someone with an Editor link uploads to the host's computer.
_PENDING_UPLOAD_QUOTA = 8 * _DEFAULT_MEDIA_MAX
#: Room an upload leaves for saving the project and its mix.
_FREE_SPACE_LEFT = 512 * 1024 * 1024
_LEFTOVER_AGE_SEC = 24 * 3600


def gui_media_max_bytes() -> int:
    return env_max_bytes("PODCAST_GUI_MEDIA_MAX_BYTES", _DEFAULT_MEDIA_MAX)


def gui_media_chunk_max_bytes() -> int:
    return env_max_bytes("PODCAST_GUI_MEDIA_CHUNK_MAX_BYTES", _DEFAULT_CHUNK_MAX)


def max_upload_chunks() -> int:
    """Twice as many as full chunks need: the browser sends smaller ones, to fit the relay."""
    chunk = min(_DEFAULT_CHUNK_MAX, gui_media_chunk_max_bytes())
    return 2 * max(1, math.ceil(gui_media_max_bytes() / chunk))


def safe_audio_filename(name: str) -> str:
    """The name to keep an upload under: its own letters in any language, and its audio ending."""
    shown = "".join(char for char in Path(name).name if not is_hidden_char(char))
    base = Path(shown.strip().rstrip("._ \u3000\u200c\u200d"))
    suffix = base.suffix.lower()
    if suffix not in ALLOWED_AUDIO_EXTENSIONS:
        raise CodedValueError(
            f"unsupported audio type {suffix!r}; "
            f"allowed: {', '.join(sorted(ALLOWED_AUDIO_EXTENSIONS))}",
            code="unsupported_audio_type",
        )
    stem = sanitize_export_stem(
        base.stem[:_NAME_MAX_CHARS], fallback="audio", max_bytes=_NAME_MAX_BYTES
    )
    return f"{stem}{suffix}"


def claim_raw_path(
    workspace_dir: Path,
    filename: str,
    reserved: Collection[str],
    *,
    create: Callable[[Path], object] = create_empty,
) -> Path:
    """Take a free ``raw/`` name for ``filename`` by creating the file there."""
    raw = workspace_dir / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    _remove_leftovers(workspace_dir, reserved)
    names = numbered_names(raw, safe_audio_filename(filename))
    return claim_path(workspace_dir, names, reserved, create=create)


def record_raw_path(project: EpisodeProject, source_id: str, sha256: str | None) -> Path:
    """Take the raw path for a recorded segment by creating the file there.

    Landing a lost file again regenerates it at its own path, unless a bucket copy of other
    bytes holds that path.
    """
    workspace_dir = Path(project.workspace_dir)
    source = project.source_by_id(source_id)
    if source is not None:
        remote = None if source.storage is None else source.storage.remote
        own = workspace_dir / source.path
        if (remote is None or remote.sha256 == sha256) and own.parent == workspace_dir / "raw":
            own.parent.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(FileExistsError):
                create_empty(own)
                return own
    return claim_raw_path(workspace_dir, f"{source_id}.wav", reserved_raw_paths(project))


def ensure_audio_in_workspace(
    workspace_dir: Path, audio: Path, reserved: Collection[str]
) -> tuple[Path, str]:
    """Return ``(absolute_file, relative_store_path)``, copying into ``raw/`` if needed."""
    resolved = audio.expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"audio file not found: {resolved}")
    ws = workspace_dir.expanduser().resolve()
    if resolved.is_relative_to(ws) and not is_regenerated_path(ws, resolved):
        rel = str(resolved.relative_to(ws)).replace("\\", "/")
        return resolved, rel
    dest = fill_claimed(
        claim_raw_path(ws, resolved.name, reserved),
        lambda claimed: copy_file_atomic(resolved, claimed),
    )
    rel = str(dest.relative_to(ws)).replace("\\", "/")
    return dest, rel


def one_side_in_workspace(
    workspace_dir: Path, audio: Path, reserved: Collection[str]
) -> Path | None:
    """A new file in ``raw/`` with one side of *audio*, when its two sides cancel each other out."""
    side = side_to_keep(audio)
    if side is None:
        return None
    with full_disk_told(workspace_dir / "raw"):
        return fill_claimed(claim_raw_path(workspace_dir, side.name, reserved), side.write)


def _uploads_root(workspace_dir: Path) -> Path:
    return workspace_artifacts_dir(workspace_dir) / ".uploads"


def uploads_dir(workspace_dir: Path) -> Path:
    d = _uploads_root(workspace_dir)
    d.mkdir(parents=True, exist_ok=True)
    return d


def sweep_stale_uploads(workspace_dir: Path, *, ttl_sec: int = _UPLOAD_TTL_SEC) -> int:
    """Remove incomplete upload dirs older than *ttl_sec*. Returns count removed."""
    root = _uploads_root(workspace_dir)
    if not root.is_dir():
        return 0
    now = time.time()
    removed = 0
    for part_dir in list(root.iterdir()):
        try:
            if not part_dir.is_dir():
                continue
            mtime = part_dir.stat().st_mtime
        except OSError:
            continue
        if now - mtime > ttl_sec:
            shutil.rmtree(part_dir, ignore_errors=True)
            removed += 1
    return removed


def pending_upload_bytes(workspace_dir: Path) -> int:
    root = _uploads_root(workspace_dir)
    if not root.is_dir():
        return 0
    total = 0
    for path in root.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def too_large_text(limit: int) -> str:
    return (
        f"This file is over the limit of {size_text(limit)}. Save it as FLAC, or in two parts, "
        "then import that."
    )


def refuse_without_room(workspace_dir: Path, adding: int) -> None:
    """Refuse *adding* more bytes of upload than may wait, or than the disk has room for."""
    if pending_upload_bytes(workspace_dir) + adding > _PENDING_UPLOAD_QUOTA:
        raise CodedValueError(
            f"More than {size_text(_PENDING_UPLOAD_QUOTA)} of files are waiting to be imported. "
            "Import fewer files at once. Files of an import that stopped are removed after an "
            "hour.",
            code="upload_quota_exceeded",
        )
    if shutil.disk_usage(uploads_dir(workspace_dir)).free < adding + _FREE_SPACE_LEFT:
        raise ProjectWriteFailedError(
            "There isn't enough free disk space to import this. Free some space, then try again.",
            status=507,
        )


def _is_leftover(path: Path) -> bool:
    """Whether an import that was killed left *path* in ``raw/``: its temp file, or its claimed name."""
    if path.is_symlink() or not path.is_file():
        return False
    found = path.stat()
    # A copy takes on its source's old mtime before it is done, so ctime counts too.
    if time.time() - max(found.st_mtime, found.st_ctime) < _LEFTOVER_AGE_SEC:
        return False
    claimed = found.st_size == 0 and path.suffix.lower() in ALLOWED_AUDIO_EXTENSIONS
    return claimed or _LEFTOVER_RE.fullmatch(path.name) is not None


def _remove_leftovers(workspace_dir: Path, reserved: Collection[str]) -> None:
    """Give back the room and the names in ``raw/`` that a killed import took over a day ago."""
    for path in list((workspace_dir / "raw").iterdir()):
        with contextlib.suppress(OSError):
            rel = path.relative_to(workspace_dir).as_posix()
            if _is_leftover(path) and not is_reserved_raw_path(rel, reserved):
                path.unlink()


def write_complete_upload(
    workspace_dir: Path,
    *,
    filename: str,
    data: bytes,
    reserved: Collection[str],
) -> UploadedFile:
    """Write a complete audio payload into ``raw/`` and verify ffprobe succeeds."""
    limit = gui_media_max_bytes()
    if len(data) > limit:
        raise CodedValueError(too_large_text(limit), code="upload_too_large")
    if not data:
        raise CodedValueError("empty upload", code="empty_upload")
    refuse_without_room(workspace_dir, len(data))
    dest = fill_claimed(
        claim_raw_path(workspace_dir, filename, reserved),
        lambda claimed: write_bytes_atomic(claimed, data),
    )
    return _finalize_upload(workspace_dir, dest)


def join_parts(part_paths: Iterable[Path], out: IO[bytes]) -> None:
    """Move the parts into *out*, so a file never takes its room on the disk twice."""
    for part in part_paths:
        with part.open("rb") as src:
            shutil.copyfileobj(src, out, length=1024 * 1024)
        with contextlib.suppress(OSError):  # held by a virus scanner: it goes with its folder
            part.unlink()


def write_complete_upload_from_parts(
    workspace_dir: Path,
    *,
    filename: str,
    part_paths: list[Path],
    reserved: Collection[str],
) -> UploadedFile:
    """Stream chunk part files into ``raw/`` without loading the full assemble into RAM."""
    if not part_paths:
        raise CodedValueError("empty upload", code="empty_upload")
    limit = gui_media_max_bytes()
    total = sum(p.stat().st_size for p in part_paths)
    if total > limit:
        raise CodedValueError(too_large_text(limit), code="upload_too_large")
    if total <= 0:
        raise CodedValueError("empty upload", code="empty_upload")

    dest = fill_claimed(
        claim_raw_path(workspace_dir, filename, reserved),
        lambda claimed: atomic_write(claimed, lambda out: join_parts(part_paths, out)),
    )
    return _finalize_upload(workspace_dir, dest)


def _finalize_upload(workspace_dir: Path, dest: Path) -> UploadedFile:
    try:
        probe = FFmpegEngine().probe(dest, untrusted=True)
        duration = probe.require_duration_sec(maximum_sec=MAX_PROBED_AUDIO_EXTENT_SEC)
    except SpawnUnavailableError as exc:
        dest.unlink(missing_ok=True)
        log.warning("Upload %s not probed: media tools are unavailable", dest.name, exc_info=True)
        raise CodedValueError(
            host_platform.MEDIA_UNAVAILABLE, code="media_tools_unavailable"
        ) from exc
    except (CalledProcessError, TimeoutExpired, ValueError) as exc:
        dest.unlink(missing_ok=True)
        if isinstance(exc, LateMpegAudioError):
            raise
        # ffprobe's own error names the upload's host path; keep it in the log.
        log.info("Rejected upload %s: ffprobe could not read it", dest.name, exc_info=True)
        raise CodedValueError("not a playable audio file", code="invalid_audio") from exc
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    rel = str(dest.relative_to(workspace_dir.resolve()))
    return {
        "rel_path": rel,
        "filename": dest.name,
        "bytes": dest.stat().st_size,
        "duration_sec": duration,
    }


def write_upload_chunk(
    workspace_dir: Path,
    *,
    filename: str,
    data: bytes,
    upload_id: str | None,
    chunk_index: int,
    total_chunks: int,
    reserved: Collection[str],
    stage_only: bool = False,
    batch_id: str | None = None,
) -> UploadChunkDone | UploadChunkStaged | UploadChunkPending:
    """Append/assemble chunked upload; returns ``complete`` when all chunks arrived."""
    try:
        return _write_upload_chunk(
            workspace_dir,
            filename=filename,
            data=data,
            upload_id=upload_id,
            chunk_index=chunk_index,
            total_chunks=total_chunks,
            reserved=reserved,
            stage_only=stage_only,
            batch_id=batch_id,
        )
    except OSError as exc:
        failed = project_write_failed(exc, workspace_dir)
        if failed is None:
            raise
        raise failed from exc


def _write_upload_chunk(
    workspace_dir: Path,
    *,
    filename: str,
    data: bytes,
    upload_id: str | None,
    chunk_index: int,
    total_chunks: int,
    reserved: Collection[str],
    stage_only: bool,
    batch_id: str | None,
) -> UploadChunkDone | UploadChunkStaged | UploadChunkPending:
    valid_batch = validate_batch_id(batch_id) if stage_only else None
    chunk_limit = gui_media_chunk_max_bytes()
    if len(data) > chunk_limit:
        raise CodedValueError(f"chunk exceeds {chunk_limit} bytes", code="upload_too_large")
    if total_chunks < 1:
        raise CodedValueError("total_chunks must be >= 1", code="invalid_upload_chunk")
    if chunk_index < 0 or chunk_index >= total_chunks:
        raise CodedValueError("chunk_index out of range", code="invalid_upload_chunk")
    limit = gui_media_max_bytes()
    first = chunk_index == 0
    # Every chunk but the last is as large as the first.
    if total_chunks > max_upload_chunks() or (first and len(data) * (total_chunks - 1) > limit):
        raise CodedValueError(too_large_text(limit), code="upload_too_large")
    if valid_batch is not None:
        # A file can take longer to arrive than its batch would be kept for.
        touch_batch_dir(staged_batch_dir(workspace_dir, valid_batch))
    sweep_stale_uploads(workspace_dir)
    if total_chunks == 1:
        if stage_only:
            assert valid_batch is not None
            return stage_complete_upload(
                workspace_dir,
                batch_id=valid_batch,
                filename=filename,
                data=data,
                item_id=(upload_id or "").strip() or None,
            )
        out = write_complete_upload(workspace_dir, filename=filename, data=data, reserved=reserved)
        return {**out, "complete": True, "upload_id": upload_id or ""}

    refuse_without_room(workspace_dir, len(data) * (total_chunks if first else 1))

    uid = (upload_id or "").strip() or uuid.uuid4().hex
    if not re.fullmatch(r"[a-fA-F0-9_-]{8,64}", uid):
        raise CodedValueError("invalid upload_id", code="invalid_upload_chunk")
    if stage_only:
        assert valid_batch is not None
        part_dir = staged_batch_dir(workspace_dir, valid_batch) / ".parts" / uid
    else:
        part_dir = uploads_dir(workspace_dir) / uid
    part_dir.mkdir(parents=True, exist_ok=True)
    meta = part_dir / "meta.txt"
    if not meta.exists():
        write_text_atomic(meta, f"{safe_audio_filename(filename)}\n{total_chunks}\n")
    else:
        lines = meta.read_text(encoding="utf-8").splitlines()
        if len(lines) >= 2 and int(lines[1]) != total_chunks:
            raise CodedValueError(
                "total_chunks mismatch for upload_id", code="invalid_upload_chunk"
            )
    part_path = part_dir / f"chunk_{chunk_index:05d}"
    if part_path.exists():
        raise CodedValueError("duplicate chunk_index", code="invalid_upload_chunk")
    write_bytes_atomic(part_path, data)

    expected = [part_dir / f"chunk_{i:05d}" for i in range(total_chunks)]
    received = [p for p in expected if p.is_file()]
    assembled_bytes = sum(p.stat().st_size for p in received)
    if assembled_bytes > limit:
        shutil.rmtree(part_dir, ignore_errors=True)
        raise CodedValueError(too_large_text(limit), code="upload_too_large")
    if len(received) < total_chunks:
        return {
            "complete": False,
            "upload_id": uid,
            "chunks_received": len(received),
            "total_chunks": total_chunks,
            "bytes": len(data),
        }

    lines = meta.read_text(encoding="utf-8").splitlines()
    final_name = lines[0] if lines else safe_audio_filename(filename)
    try:
        if stage_only:
            assert valid_batch is not None
            return stage_complete_upload_from_parts(
                workspace_dir,
                batch_id=valid_batch,
                filename=final_name,
                part_paths=expected,
                item_id=uid,
            )
        out = write_complete_upload_from_parts(
            workspace_dir,
            filename=final_name,
            part_paths=expected,
            reserved=reserved,
        )
    finally:
        shutil.rmtree(part_dir, ignore_errors=True)
    return {**out, "complete": True, "upload_id": uid}
