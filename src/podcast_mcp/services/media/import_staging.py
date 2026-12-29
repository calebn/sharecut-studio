"""Batch-scoped off-lock media import staging under ``artifacts/.uploads/import_<batch_id>/``."""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import uuid
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.engines.ffmpeg import (
    MAX_PROBED_AUDIO_EXTENT_SEC,
    FFmpegEngine,
    LateMpegAudioError,
)
from podcast_mcp.engines.media_names import create_empty, fill_claimed
from podcast_mcp.engines.opposite_sides import OneSide, side_to_keep
from podcast_mcp.models import MediaAsset
from podcast_mcp.models.episode import workspace_artifacts_dir
from podcast_mcp.services.media.media_store_results import UploadChunkStaged
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.atomic_json import copy_file_atomic, write_bytes_atomic, write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import CalledProcessError, SpawnUnavailableError, TimeoutExpired
from podcast_mcp.util.wav import cut_off_wav
from podcast_mcp.util.workspace_paths import resolve_within
from podcast_mcp.util.write_failure import full_disk_told

log = logging.getLogger(__name__)

BATCH_DIR_PREFIX = "import_"
STAGE_ID_RE = re.compile(r"[a-fA-F0-9_-]{8,64}")
_HASH_CHUNK_BYTES = 1024 * 1024


@dataclass(frozen=True)
class StagedMediaItem:
    """Validated audio file waiting in ``artifacts/.uploads/import_<batch_id>/<item_id>/``."""

    stage_id: str
    batch_id: str
    item_id: str
    filename: str
    audio_path: Path
    bytes: int
    duration_sec: float
    sample_rate: int | None
    channels: int | None
    sha256: str


@dataclass(frozen=True)
class PublishedStagedMedia:
    """Staged item copied/linked to an immutable destination under ``raw/``."""

    staged: StagedMediaItem
    raw_path: Path
    rel_path: str
    media_asset: MediaAsset


def validate_batch_id(batch_id: str | None) -> str:
    """Validate a staging batch identifier (hex digits, ``_``, ``-``, 8..64 chars)."""
    if not isinstance(batch_id, str) or not STAGE_ID_RE.fullmatch(batch_id):
        raise CodedValueError("invalid batch_id", code="invalid_batch_id")
    return batch_id


def validate_item_id(item_id: str | None) -> str:
    """Validate a staging item identifier."""
    if not isinstance(item_id, str) or not STAGE_ID_RE.fullmatch(item_id):
        raise CodedValueError("invalid staged item id", code="staged_media_invalid")
    return item_id


def parse_stage_id(stage_id: str, *, expected_batch_id: str | None = None) -> tuple[str, str]:
    """Parse ``<batch_id>/<item_id>`` and verify it belongs to *expected_batch_id*."""
    if not isinstance(stage_id, str) or stage_id.count("/") != 1:
        raise CodedValueError("invalid stage_id", code="staged_media_invalid")
    batch_id, item_id = stage_id.split("/", 1)
    if not STAGE_ID_RE.fullmatch(batch_id) or not STAGE_ID_RE.fullmatch(item_id):
        raise CodedValueError("invalid stage_id", code="staged_media_invalid")
    if expected_batch_id is not None and batch_id != expected_batch_id:
        raise CodedValueError(
            "stage_id does not belong to batch_id",
            code="staged_media_invalid",
        )
    return batch_id, item_id


def _uploads_root(workspace_dir: Path) -> Path:
    return workspace_artifacts_dir(workspace_dir.expanduser().resolve()) / ".uploads"


def staged_batch_dir(workspace_dir: Path, batch_id: str) -> Path:
    """Resolve ``artifacts/.uploads/import_<batch_id>`` strictly inside ``artifacts/.uploads/``."""
    valid_batch = validate_batch_id(batch_id)
    root = _uploads_root(workspace_dir)
    try:
        return resolve_within(root, f"{BATCH_DIR_PREFIX}{valid_batch}")
    except ValueError as exc:
        raise CodedValueError("invalid batch_id", code="invalid_batch_id") from exc


def staged_item_dir(workspace_dir: Path, batch_id: str, item_id: str) -> Path:
    """Resolve ``artifacts/.uploads/import_<batch_id>/<item_id>`` strictly inside the batch."""
    valid_item = validate_item_id(item_id)
    batch_dir = staged_batch_dir(workspace_dir, batch_id)
    try:
        return resolve_within(batch_dir, valid_item)
    except ValueError as exc:
        raise CodedValueError("invalid stage_id", code="staged_media_invalid") from exc


def _stream_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _probe_staged_audio(dest: Path) -> tuple[float, int | None, int | None]:
    try:
        probe = FFmpegEngine().probe(dest, untrusted=True)
        duration = probe.require_duration_sec(maximum_sec=MAX_PROBED_AUDIO_EXTENT_SEC)
    except SpawnUnavailableError as exc:
        log.warning(
            "Staged upload %s not probed: media tools unavailable", dest.name, exc_info=True
        )
        raise CodedValueError(
            host_platform.MEDIA_UNAVAILABLE, code="media_tools_unavailable"
        ) from exc
    except (CalledProcessError, TimeoutExpired, ValueError) as exc:
        if isinstance(exc, LateMpegAudioError):
            raise
        log.info("Rejected staged upload %s: ffprobe could not read it", dest.name, exc_info=True)
        raise CodedValueError("not a playable audio file", code="invalid_audio") from exc
    return duration, probe.sample_rate, probe.channels


def _repaired(side: OneSide) -> Path:
    """The upload as one *side*, in place of the file whose two sides cancel each other out."""
    made = side.source.with_name(f"one-side-{side.name}")
    with full_disk_told(made.parent):
        side.write(made)
    side.source.unlink()
    return made.replace(side.source.with_name(side.name))


def touch_batch_dir(batch_dir: Path) -> None:
    with contextlib.suppress(OSError):
        os.utime(batch_dir, None)


def _finalize_staged_item(
    *,
    batch_dir: Path,
    item_dir: Path,
    batch_id: str,
    item_id: str,
    safe_name: str,
    audio_path: Path,
) -> UploadChunkStaged:
    try:
        duration, sample_rate, channels = _probe_staged_audio(audio_path)
        cut_off = cut_off_wav(audio_path)
        side = side_to_keep(audio_path) if channels == 2 else None
        if side is not None:
            audio_path = _repaired(side)
            safe_name = audio_path.name
            duration, sample_rate, channels = _probe_staged_audio(audio_path)
        size = audio_path.stat().st_size
        sha256 = _stream_sha256(audio_path)
        stage_id = f"{batch_id}/{item_id}"
        metadata: dict[str, Any] = {
            "stage_id": stage_id,
            "batch_id": batch_id,
            "item_id": item_id,
            "filename": safe_name,
            "audio_filename": audio_path.name,
            "bytes": size,
            "duration_sec": duration,
            "sample_rate": sample_rate,
            "channels": channels,
            "sha256": sha256,
        }
        write_json_atomic(item_dir / "item.json", metadata)
        touch_batch_dir(batch_dir)
    except BaseException:
        shutil.rmtree(item_dir, ignore_errors=True)
        raise
    return {
        "complete": True,
        "upload_id": item_id,
        "stage_id": stage_id,
        "filename": safe_name,
        "bytes": size,
        "duration_sec": duration,
        "cut_off": cut_off,
        "one_side": side is not None,
        "sample_rate": sample_rate,
        "channels": channels,
    }


def _allocate_item_dir(
    workspace_dir: Path,
    batch_id: str,
    item_id: str | None,
) -> tuple[Path, Path, str]:
    valid_batch = validate_batch_id(batch_id)
    iid = validate_item_id(item_id) if item_id else uuid.uuid4().hex
    batch_dir = staged_batch_dir(workspace_dir, valid_batch)
    batch_dir.mkdir(parents=True, exist_ok=True)
    item_dir = staged_item_dir(workspace_dir, valid_batch, iid)
    if item_dir.exists():
        iid = uuid.uuid4().hex
        item_dir = staged_item_dir(workspace_dir, valid_batch, iid)
    item_dir.mkdir(parents=True, exist_ok=False)
    return batch_dir, item_dir, iid


def stage_complete_upload(
    workspace_dir: Path,
    *,
    batch_id: str,
    filename: str,
    data: bytes,
    item_id: str | None = None,
) -> UploadChunkStaged:
    """Write and probe a single-chunk staged file under ``artifacts/.uploads/import_<batch_id>/``."""
    from podcast_mcp.services.media.media_store import (
        gui_media_max_bytes,
        refuse_without_room,
        safe_audio_filename,
        too_large_text,
    )

    valid_batch = validate_batch_id(batch_id)
    safe_name = safe_audio_filename(filename)
    limit = gui_media_max_bytes()
    if len(data) > limit:
        raise CodedValueError(too_large_text(limit), code="upload_too_large")
    if not data:
        raise CodedValueError("empty upload", code="empty_upload")
    refuse_without_room(workspace_dir, len(data))
    batch_dir, item_dir, iid = _allocate_item_dir(workspace_dir, valid_batch, item_id)
    audio_path = item_dir / safe_name
    try:
        write_bytes_atomic(audio_path, data)
    except BaseException:
        shutil.rmtree(item_dir, ignore_errors=True)
        raise
    return _finalize_staged_item(
        batch_dir=batch_dir,
        item_dir=item_dir,
        batch_id=valid_batch,
        item_id=iid,
        safe_name=safe_name,
        audio_path=audio_path,
    )


def stage_complete_upload_from_parts(
    workspace_dir: Path,
    *,
    batch_id: str,
    filename: str,
    part_paths: list[Path],
    item_id: str | None = None,
) -> UploadChunkStaged:
    """Stream chunk parts into ``artifacts/.uploads/import_<batch_id>/<item_id>/`` and probe."""
    from podcast_mcp.services.media.media_store import (
        gui_media_max_bytes,
        join_parts,
        safe_audio_filename,
        too_large_text,
    )

    valid_batch = validate_batch_id(batch_id)
    safe_name = safe_audio_filename(filename)
    if not part_paths:
        raise CodedValueError("empty upload", code="empty_upload")
    limit = gui_media_max_bytes()
    total = sum(p.stat().st_size for p in part_paths)
    if total > limit:
        raise CodedValueError(too_large_text(limit), code="upload_too_large")
    if total <= 0:
        raise CodedValueError("empty upload", code="empty_upload")

    batch_dir, item_dir, iid = _allocate_item_dir(workspace_dir, valid_batch, item_id)
    audio_path = item_dir / safe_name

    try:
        atomic_write(audio_path, lambda out: join_parts(part_paths, out))
    except BaseException:
        shutil.rmtree(item_dir, ignore_errors=True)
        raise
    return _finalize_staged_item(
        batch_dir=batch_dir,
        item_dir=item_dir,
        batch_id=valid_batch,
        item_id=iid,
        safe_name=safe_name,
        audio_path=audio_path,
    )


def cancel_staged_batch(workspace_dir: Path, batch_id: str) -> bool:
    """Remove ONLY the uncommitted staging folder for *batch_id*. Never touches ``raw/``."""
    batch_dir = staged_batch_dir(workspace_dir, batch_id)
    if not batch_dir.exists() or batch_dir.is_symlink() or not batch_dir.is_dir():
        return False
    shutil.rmtree(batch_dir, ignore_errors=True)
    return True


def cleanup_staged_batch_best_effort(workspace_dir: Path, batch_id: str | None) -> None:
    """Best-effort removal of a committed staging batch; never raises."""
    if not batch_id or not STAGE_ID_RE.fullmatch(batch_id):
        return
    try:
        cancel_staged_batch(workspace_dir, batch_id)
    except Exception:
        log.warning("Could not remove staged import batch %s", batch_id, exc_info=True)


def load_staged_item(workspace_dir: Path, batch_id: str, stage_id: str) -> StagedMediaItem:
    """Read and validate a staged item belonging to *batch_id*."""
    valid_batch = validate_batch_id(batch_id)
    parsed_batch, item_id = parse_stage_id(stage_id, expected_batch_id=valid_batch)
    item_dir = staged_item_dir(workspace_dir, parsed_batch, item_id)
    meta_path = item_dir / "item.json"
    if not meta_path.is_file() or meta_path.is_symlink():
        raise CodedValueError(
            f"staged media item not found: {stage_id}",
            code="staged_media_missing",
        )
    try:
        raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CodedValueError(
            f"staged media metadata unreadable: {stage_id}",
            code="staged_media_missing",
        ) from exc
    if not isinstance(raw_meta, dict):
        raise CodedValueError(
            f"staged media metadata invalid: {stage_id}",
            code="staged_media_missing",
        )
    audio_filename = raw_meta.get("audio_filename")
    filename = raw_meta.get("filename")
    expected_bytes = raw_meta.get("bytes")
    duration_sec = raw_meta.get("duration_sec")
    sample_rate = raw_meta.get("sample_rate")
    channels = raw_meta.get("channels")
    sha256 = raw_meta.get("sha256")
    if (
        raw_meta.get("stage_id") != stage_id
        or raw_meta.get("batch_id") != valid_batch
        or raw_meta.get("item_id") != item_id
        or not isinstance(audio_filename, str)
        or not isinstance(filename, str)
        or not isinstance(expected_bytes, int)
        or expected_bytes <= 0
        or not isinstance(duration_sec, int | float)
        or float(duration_sec) <= 0
        or not isinstance(sha256, str)
        or len(sha256) != 64
    ):
        raise CodedValueError(
            f"staged media metadata invalid: {stage_id}",
            code="staged_media_missing",
        )
    try:
        audio_path = resolve_within(item_dir, audio_filename)
    except ValueError as exc:
        raise CodedValueError(
            f"staged media path invalid: {stage_id}",
            code="staged_media_missing",
        ) from exc
    if not audio_path.is_file() or audio_path.is_symlink():
        raise CodedValueError(
            f"staged media audio missing: {stage_id}",
            code="staged_media_missing",
        )
    try:
        actual_size = audio_path.stat().st_size
    except OSError as exc:
        raise CodedValueError(
            f"staged media audio unreadable: {stage_id}",
            code="staged_media_missing",
        ) from exc
    if actual_size != expected_bytes:
        raise CodedValueError(
            f"staged media audio size mismatch: {stage_id}",
            code="staged_media_missing",
        )
    return StagedMediaItem(
        stage_id=stage_id,
        batch_id=valid_batch,
        item_id=item_id,
        filename=filename,
        audio_path=audio_path,
        bytes=expected_bytes,
        duration_sec=float(duration_sec),
        sample_rate=int(sample_rate) if isinstance(sample_rate, int) else None,
        channels=int(channels) if isinstance(channels, int) else None,
        sha256=sha256,
    )


def _publish_one_file(
    workspace_dir: Path, item: StagedMediaItem, reserved: Collection[str]
) -> Path:
    from podcast_mcp.services.media.media_store import claim_raw_path

    ws = workspace_dir.expanduser().resolve()
    linked: list[Path] = []

    def link_or_claim(dest: Path) -> None:
        try:
            os.link(item.audio_path, dest)
            linked.append(dest)
        except FileExistsError:
            raise
        except OSError:
            create_empty(dest)

    dest = claim_raw_path(ws, item.filename, reserved, create=link_or_claim)
    if not linked:
        fill_claimed(dest, lambda claimed: copy_file_atomic(item.audio_path, claimed))
    return dest


def publish_staged_items(
    workspace_dir: Path,
    items: list[StagedMediaItem],
    reserved: Collection[str],
) -> list[PublishedStagedMedia]:
    """Publish staged files into immutable ``raw/`` destinations; rolls back ONLY newly created files on error."""
    ws = workspace_dir.expanduser().resolve()
    published: list[PublishedStagedMedia] = []
    try:
        for item in items:
            raw_path = _publish_one_file(ws, item, reserved)
            rel_path = str(raw_path.relative_to(ws)).replace("\\", "/")
            media_asset = MediaAsset(
                path=rel_path,
                duration_sec=item.duration_sec,
                sample_rate=item.sample_rate,
                channels=item.channels,
            )
            published.append(
                PublishedStagedMedia(
                    staged=item,
                    raw_path=raw_path,
                    rel_path=rel_path,
                    media_asset=media_asset,
                )
            )
    except BaseException:
        for entry in published:
            try:
                entry.raw_path.unlink(missing_ok=True)
            except OSError:
                log.warning("Could not unlink rolled-back raw file %s", entry.raw_path)
        raise
    return published
