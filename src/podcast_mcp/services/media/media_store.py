"""Store uploaded source audio under episode ``raw/`` (shared host + guest)."""

from __future__ import annotations

import logging
import re
import shutil
import time
import uuid
from collections.abc import Collection
from pathlib import Path
from typing import IO

from podcast_mcp.engines.ffmpeg import (
    MAX_PROBED_AUDIO_EXTENT_SEC,
    FFmpegEngine,
    LateMpegAudioError,
)
from podcast_mcp.engines.track_media import is_regenerated_path
from podcast_mcp.models.episode import EpisodeProject, workspace_artifacts_dir
from podcast_mcp.services.media.import_staging import (
    stage_complete_upload,
    stage_complete_upload_from_parts,
    staged_batch_dir,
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
from podcast_mcp.util.process import CalledProcessError, SpawnUnavailableError, TimeoutExpired

log = logging.getLogger(__name__)

ALLOWED_AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".m4a", ".flac", ".aiff", ".aif", ".ogg"})

_SAFE_NAME = re.compile(r"[^a-zA-Z0-9._-]+")

_DEFAULT_MEDIA_MAX = 512 * 1024 * 1024
_DEFAULT_CHUNK_MAX = 4 * 1024 * 1024
_MAX_TOTAL_CHUNKS = 128
_UPLOAD_TTL_SEC = 3600
_PENDING_UPLOAD_QUOTA = 2 * 512 * 1024 * 1024  # 2x media max across incomplete uploads


def gui_media_max_bytes() -> int:
    return env_max_bytes("PODCAST_GUI_MEDIA_MAX_BYTES", _DEFAULT_MEDIA_MAX)


def gui_media_chunk_max_bytes() -> int:
    return env_max_bytes("PODCAST_GUI_MEDIA_CHUNK_MAX_BYTES", _DEFAULT_CHUNK_MAX)


def max_upload_chunks() -> int:
    chunk = gui_media_chunk_max_bytes()
    by_size = max(1, (gui_media_max_bytes() + chunk - 1) // chunk)
    return min(_MAX_TOTAL_CHUNKS, by_size)


def safe_audio_filename(name: str) -> str:
    base = Path(name).name
    cleaned = _SAFE_NAME.sub("_", base).strip("._") or "audio"
    suffix = Path(cleaned).suffix.lower()
    if suffix not in ALLOWED_AUDIO_EXTENSIONS:
        raise CodedValueError(
            f"unsupported audio type {suffix!r}; "
            f"allowed: {', '.join(sorted(ALLOWED_AUDIO_EXTENSIONS))}",
            code="unsupported_audio_type",
        )
    stem = Path(cleaned).stem[:80] or "audio"
    return f"{stem}{suffix}"


def reserved_raw_paths(project: EpisodeProject) -> set[str]:
    """Stored paths a new file must not take: a freed original's file is absent, not gone."""
    tracks = {track.media.path for track in project.tracks if track.media is not None}
    return tracks | {source.path for source in project.sources}


def is_reserved_raw_path(rel: str, reserved: Collection[str]) -> bool:
    # Names that differ only by case are one file on default APFS and NTFS.
    wanted = rel.casefold()
    return any(path.replace("\\", "/").casefold() == wanted for path in reserved)


def unique_raw_path(workspace_dir: Path, filename: str, reserved: Collection[str]) -> Path:
    raw = workspace_dir / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    safe = safe_audio_filename(filename)
    stem = Path(safe).stem
    suffix = Path(safe).suffix
    candidate = raw / safe
    i = 2
    while candidate.exists() or is_reserved_raw_path(f"raw/{candidate.name}", reserved):
        candidate = raw / f"{stem}_{i}{suffix}"
        i += 1
    return candidate


def record_raw_path(project: EpisodeProject, source_id: str, sha256: str | None) -> Path:
    """A raw path for a recorded segment. A freed file's own bytes may go back to its path."""
    reserved = reserved_raw_paths(project)
    source = project.source_by_id(source_id)
    remote = None if source is None or source.storage is None else source.storage.remote
    if source is not None and remote is not None and remote.sha256 == sha256:
        reserved.discard(source.path)
    return unique_raw_path(Path(project.workspace_dir), f"{source_id}.wav", reserved)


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
    dest = unique_raw_path(ws, resolved.name, reserved)
    copy_file_atomic(resolved, dest)
    rel = str(dest.relative_to(ws)).replace("\\", "/")
    return dest, rel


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
        raise CodedValueError(f"upload exceeds {limit} bytes", code="upload_too_large")
    if not data:
        raise CodedValueError("empty upload", code="empty_upload")
    dest = unique_raw_path(workspace_dir, filename, reserved)
    write_bytes_atomic(dest, data)
    return _finalize_upload(workspace_dir, dest)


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
        raise CodedValueError(f"upload exceeds {limit} bytes", code="upload_too_large")
    if total <= 0:
        raise CodedValueError("empty upload", code="empty_upload")
    dest = unique_raw_path(workspace_dir, filename, reserved)

    def fill(out: IO[bytes]) -> None:
        for part in part_paths:
            with part.open("rb") as src:
                shutil.copyfileobj(src, out, length=1024 * 1024)

    atomic_write(dest, fill)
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
    sweep_stale_uploads(workspace_dir)
    chunk_limit = gui_media_chunk_max_bytes()
    if len(data) > chunk_limit:
        raise CodedValueError(f"chunk exceeds {chunk_limit} bytes", code="upload_too_large")
    if total_chunks < 1:
        raise CodedValueError("total_chunks must be >= 1", code="invalid_upload_chunk")
    max_chunks = max_upload_chunks()
    if total_chunks > max_chunks:
        raise CodedValueError(f"total_chunks exceeds max {max_chunks}", code="invalid_upload_chunk")
    if chunk_index < 0 or chunk_index >= total_chunks:
        raise CodedValueError("chunk_index out of range", code="invalid_upload_chunk")
    valid_batch = validate_batch_id(batch_id) if stage_only else None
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

    if pending_upload_bytes(workspace_dir) + len(data) > _PENDING_UPLOAD_QUOTA:
        raise CodedValueError(
            "pending upload quota exceeded; retry after incomplete uploads expire",
            code="upload_quota_exceeded",
        )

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
    limit = gui_media_max_bytes()
    if assembled_bytes > limit:
        shutil.rmtree(part_dir, ignore_errors=True)
        raise CodedValueError(f"upload exceeds {limit} bytes", code="upload_too_large")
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
