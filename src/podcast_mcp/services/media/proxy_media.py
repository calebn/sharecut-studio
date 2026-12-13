"""Guest proxy media: FX source-clock chunks + optional object storage upload / presign."""

from __future__ import annotations

import logging
import math
import os
from pathlib import Path

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.media_seek import MediaSeek
from podcast_mcp.models import EpisodeProject, TrackProxy
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    CAP_PLAY,
    CAP_VIEW,
    has_capability,
    list_shares,
    share_holds_media,
)
from podcast_mcp.services.media.proxy_results import ObjectStoreUploaded, ProxyCleared
from podcast_mcp.services.media.review_media import presign_ttl_seconds
from podcast_mcp.util.datetime_utils import now_iso as _now_iso
from podcast_mcp.util.object_store import (
    ObjectStoreClient,
    ObjectStoreConfig,
    load_object_store_config,
    resolve_object_store_client,
)
from podcast_mcp.util.pinned_media import open_pinned_media
from podcast_mcp.util.process import run
from podcast_mcp.util.tracks import dialogue_track_ids
from podcast_mcp.util.workspace_admission import operation, project_ref

log = logging.getLogger(__name__)

CHUNK_SEC = 60.0
OVERLAP_MS = 200
PROXY_BITRATE_KBPS = 64


def proxy_object_prefix(track_id: str, hash_: str) -> str:
    return f"proxy/{track_id}/{hash_}/"


def proxy_chunk_key(track_id: str, hash_: str, idx: int) -> str:
    return f"{proxy_object_prefix(track_id, hash_)}{idx:05d}.mp3"


def proxy_dir(ws: ProjectWorkspace, track_id: str, hash_: str) -> Path:
    return ws.project.artifacts_dir() / "proxy" / track_id / hash_


def chunk_window(
    idx: int,
    duration_sec: float,
    *,
    chunk_sec: float = CHUNK_SEC,
    overlap_ms: int = OVERLAP_MS,
) -> tuple[float, float]:
    """Return (start_sec, dur_sec) for chunk *idx* including overlap."""
    overlap = overlap_ms / 1000.0
    nominal_start = idx * chunk_sec
    start = max(0.0, nominal_start - (0.0 if idx == 0 else overlap))
    end = min(duration_sec, nominal_start + chunk_sec + overlap)
    return start, max(0.01, end - start)


def chunk_count_for(duration_sec: float, *, chunk_sec: float = CHUNK_SEC) -> int:
    if duration_sec <= 0:
        return 1
    return max(1, math.ceil(duration_sec / chunk_sec))


def proxy_channel_count(channels: int | None) -> int:
    """Preserve stereo channels when present while keeping mono single-channel."""
    return 2 if (channels or 1) >= 2 else 1


def encode_indexed_chunk(
    eng: FFmpegEngine,
    wav_path: Path,
    out_path: Path,
    index: int,
    duration_sec: float,
    *,
    chunk_sec: float = CHUNK_SEC,
    overlap_ms: int = OVERLAP_MS,
    bitrate_kbps: int = PROXY_BITRATE_KBPS,
    channels: int | None = None,
) -> None:
    start, length = chunk_window(index, duration_sec, chunk_sec=chunk_sec, overlap_ms=overlap_ms)
    _encode_chunk(
        eng,
        wav_path,
        out_path,
        start,
        length,
        bitrate_kbps=bitrate_kbps,
        channels=proxy_channel_count(channels),
    )
    with out_path.open("rb") as handle:
        os.fsync(handle.fileno())


def _encode_chunk(
    eng: FFmpegEngine,
    wav_path: Path,
    out_path: Path,
    start_sec: float,
    dur_sec: float,
    *,
    bitrate_kbps: int = PROXY_BITRATE_KBPS,
    channels: int = 1,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    seek = MediaSeek.at(max(0.0, start_sec), lead_sec=0.0)
    cmd = [
        eng.ffmpeg,
        "-y",
        *seek.input_args(),
        "-i",
        str(wav_path),
        *seek.output_args(dur_sec),
        "-ac",
        str(proxy_channel_count(channels)),
        "-codec:a",
        "libmp3lame",
        "-b:a",
        f"{bitrate_kbps}k",
        str(out_path),
    ]
    run(cmd, check=True, capture_output=True)


def ensure_track_proxy(ws: ProjectWorkspace, track_id: str) -> TrackProxy:
    """Publish a complete legacy proxy without an Undo entry or destructive purge."""
    from podcast_mcp.services.media.proxy_variants import ensure_legacy_proxy

    return ensure_legacy_proxy(ws, track_id)


def _object_store_client(
    object_store: ObjectStoreConfig | ObjectStoreClient | None,
) -> ObjectStoreClient | None:
    return resolve_object_store_client(
        object_store,
        config_loader=load_object_store_config,
        client_factory=ObjectStoreClient,
    )


def upload_track_proxy_to_object_store(
    ws: ProjectWorkspace,
    track_id: str,
    *,
    object_store: ObjectStoreConfig | ObjectStoreClient | None = None,
) -> str | None:
    """Upload proxy chunks to object storage when configured; persist prefix on the track."""
    client = _object_store_client(object_store)
    if client is None:
        return None
    with operation(project_ref(ws.project)):
        proxy = ensure_track_proxy(ws, track_id)
        if proxy.object_store_prefix and proxy.object_store_uploaded_at:
            return proxy.object_store_prefix

        prefix = proxy_object_prefix(track_id, proxy.hash)
        out_dir = proxy_dir(ws, track_id, proxy.hash)
        for i in range(proxy.chunk_count):
            path = out_dir / f"{i:05d}.mp3"
            try:
                source = open_pinned_media(path)
            except FileNotFoundError as exc:
                raise FileNotFoundError(f"missing proxy chunk: {path}") from exc
            with source:
                client.upload_fileobj(source, proxy_chunk_key(track_id, proxy.hash, i))
        uploaded_at = _now_iso()

        def mutate(p: EpisodeProject) -> ObjectStoreUploaded:
            t = p.track_by_id(track_id)
            if t is None or t.proxy is None:
                raise KeyError(f"track proxy missing: {track_id}")
            t.proxy.object_store_prefix = prefix
            t.proxy.object_store_uploaded_at = uploaded_at
            return {"object_store_prefix": prefix}

        from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

        submit_system_mutation(
            ws,
            "object store upload track proxy",
            mutate,
            mode="mutate",
            client_id="system:proxy",
            projection="shell",
            history=SystemHistorySpec(
                before="before object store upload track proxy",
                after="after object store upload track proxy",
            ),
        )
        return prefix


def presigned_proxy_urls(
    project: EpisodeProject,
    track_id: str,
    *,
    expires_at: str | None = None,
    object_store: ObjectStoreConfig | ObjectStoreClient | None = None,
) -> list[str] | None:
    """Return per-chunk presigned GET URLs when object storage upload is recorded."""
    track = project.track_by_id(track_id)
    if track is None or track.proxy is None or not track.proxy.object_store_prefix:
        return None
    client = _object_store_client(object_store)
    if client is None:
        return None
    ttl = presign_ttl_seconds(expires_at)
    proxy = track.proxy
    return [
        client.presigned_get_url(proxy_chunk_key(track_id, proxy.hash, i), expires_in=ttl)
        for i in range(proxy.chunk_count)
    ]


def delete_proxy_objects_if_unused(
    ws: ProjectWorkspace,
    track_id: str,
    *,
    object_store: ObjectStoreConfig | ObjectStoreClient | None = None,
) -> bool:
    """Best-effort delete object storage proxy objects when no active view/play shares remain."""
    track = ws.project.track_by_id(track_id)
    if track is None or track.proxy is None or not track.proxy.object_store_prefix:
        return False
    active = [
        row
        for row in list_shares(ws.project)
        if share_holds_media(row)
        and (
            has_capability(row.get("capabilities"), CAP_VIEW)
            or has_capability(row.get("capabilities"), CAP_PLAY)
        )
    ]
    if active:
        return False

    client = _object_store_client(object_store)
    if client is None:
        return False

    proxy = track.proxy
    for i in range(proxy.chunk_count):
        key = proxy_chunk_key(track_id, proxy.hash, i)
        try:
            client.delete_object(key)
        except Exception:
            log.warning("Failed to delete object storage proxy object %s", key, exc_info=True)
            return False

    def mutate(p: EpisodeProject) -> ProxyCleared:
        t = p.track_by_id(track_id)
        if t is not None and t.proxy is not None:
            t.proxy.object_store_prefix = None
            t.proxy.object_store_uploaded_at = None
        return {"cleared": True}

    from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

    try:
        submit_system_mutation(
            ws,
            "clear object store proxy keys",
            mutate,
            mode="mutate",
            client_id="system:proxy",
            projection="shell",
            history=SystemHistorySpec(
                before="before clear object store proxy keys",
                after="after clear object store proxy keys",
            ),
        )
    except Exception:
        log.warning("Cleared object storage proxy but failed to update project", exc_info=True)
    return True


def ensure_and_upload_all_proxies(ws: ProjectWorkspace) -> None:
    """Best-effort prepare a complete manifest after dialogue-track proxy uploads."""
    from podcast_mcp.services.media.proxy_variants import ensure_proxy_manifest

    for tid in dialogue_track_ids(ws.project):
        track = ws.project.track_by_id(tid)
        if track is None or track.media is None:
            continue
        try:
            ensure_track_proxy(ws, tid)
            upload_track_proxy_to_object_store(ws, tid)
        except Exception:
            log.warning("Proxy ensure/upload failed for track %s", tid, exc_info=True)
    try:
        ensure_proxy_manifest(ws)
    except Exception:
        log.warning("Proxy manifest preparation failed", exc_info=True)


def delete_all_proxies_if_unused(ws: ProjectWorkspace) -> None:
    for tid in dialogue_track_ids(ws.project):
        track = ws.project.track_by_id(tid)
        if track is None or (track.media is None and track.proxy is None):
            continue
        try:
            delete_proxy_objects_if_unused(ws, tid)
        except Exception:
            log.warning("Proxy object storage cleanup failed for track %s", tid, exc_info=True)


def local_proxy_chunk_path(
    ws: ProjectWorkspace,
    track_id: str,
    chunk_idx: int,
    *,
    expected_hash: str | None = None,
) -> Path:
    from podcast_mcp.services.media.proxy_variants import accepted_proxy_chunk_path

    return accepted_proxy_chunk_path(ws, track_id, chunk_idx, expected_hash=expected_hash)
