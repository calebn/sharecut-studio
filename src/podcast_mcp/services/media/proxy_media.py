"""Guest proxy media: FX source-clock chunks + optional object storage upload / presign."""

from __future__ import annotations

import logging
import math
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING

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
from podcast_mcp.util.atomic_file import fsync_file
from podcast_mcp.util.datetime_utils import now_iso as _now_iso
from podcast_mcp.util.object_store import (
    ObjectStoreClient,
    ObjectStoreConfig,
    load_object_store_config,
    resolve_object_store_client,
)
from podcast_mcp.util.process import run
from podcast_mcp.util.tracks import dialogue_track_ids
from podcast_mcp.util.workspace_admission import operation, project_ref

if TYPE_CHECKING:
    from podcast_mcp.services.media.guest_proxy import GuestPlan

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
    fsync_file(out_path)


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


def has_object_store() -> bool:
    return _object_store_client(None) is not None


def upload_track_proxy_to_object_store(
    ws: ProjectWorkspace,
    track_id: str,
    *,
    object_store: ObjectStoreConfig | ObjectStoreClient | None = None,
) -> str | None:
    from podcast_mcp.services.media.guest_proxy import (
        guest_manifest,
        guest_object_prefix,
        sync_guest_objects,
    )

    client = _object_store_client(object_store)
    if client is None:
        return None
    with operation(project_ref(ws.project)):
        plan = guest_manifest(ws)
        if track_id not in plan.tracks:
            raise KeyError(f"track proxy missing: {track_id}")
        sync_guest_objects(ws, plan, client, track_id)
        _delete_host_objects(ws.project, client, track_id)
        prefix = guest_object_prefix(ws.project, track_id)
        track = ws.project.track_by_id(track_id)
        current = track.proxy if track is not None else None
        if current is not None and current.object_store_prefix == prefix:
            return prefix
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


def _delete_host_objects(project: EpisodeProject, client: ObjectStoreClient, track_id: str) -> None:
    track = project.track_by_id(track_id)
    if track is None or track.proxy is None:
        return
    stored = track.proxy.object_store_prefix or ""
    if not stored.startswith(f"proxy/{track_id}/"):
        return
    known = {track.proxy.hash: track.proxy.chunk_count}
    for generation in project.render.proxy_manifests:
        artifact = generation.tracks.get(track_id)
        if artifact is not None:
            known[artifact.hash] = artifact.chunk_count
    old = stored.rstrip("/").rsplit("/", 1)[-1]
    known.setdefault(old, track.proxy.chunk_count)
    for hash_, count in known.items():
        for index in range(count):
            client.delete_object(proxy_chunk_key(track_id, hash_, index))


def presigned_proxy_urls(
    project: EpisodeProject,
    track_id: str,
    *,
    expires_at: str | None = None,
    object_store: ObjectStoreConfig | ObjectStoreClient | None = None,
    keys: list[str] | None = None,
) -> list[str] | None:
    from podcast_mcp.services.media.guest_proxy import guest_object_prefix, uploaded_keys

    track = project.track_by_id(track_id)
    if track is None or track.proxy is None or not track.proxy.object_store_prefix:
        return None
    if keys is None:
        prefix = guest_object_prefix(project, track_id)
        keys = sorted(k for k in uploaded_keys(project) if k.startswith(prefix))
    client = _object_store_client(object_store)
    if client is None or not keys:
        return None
    ttl = presign_ttl_seconds(expires_at)
    if not ttl:
        return None
    return [client.presigned_get_url(key, expires_in=ttl) for key in keys]


def guest_bucket_urls(
    ws: ProjectWorkspace, plan: GuestPlan, *, expires_at: str | None = None
) -> Mapping[str, list[str]]:
    from podcast_mcp.services.media.guest_proxy import sync_guest_objects

    urls: dict[str, list[str]] = {}
    for tid in plan.tracks:
        track = ws.project.track_by_id(tid)
        if track is None or track.proxy is None or not track.proxy.object_store_prefix:
            continue
        client = _object_store_client(None)
        if client is None:
            break
        try:
            if track.proxy.object_store_prefix.startswith("proxy/"):
                upload_track_proxy_to_object_store(ws, tid)
            keys = sync_guest_objects(ws, plan, client, tid)
        except Exception:
            log.warning(
                "Proxy upload failed for track %s; guests use the share", tid, exc_info=True
            )
            continue
        signed = presigned_proxy_urls(ws.project, tid, expires_at=expires_at, keys=keys)
        if signed is not None:
            urls[tid] = signed
    return urls


def guest_chunk_url(
    ws: ProjectWorkspace,
    track_id: str,
    chunk_idx: int,
    chunk_id: str | None,
    *,
    expires_at: str | None = None,
) -> str | None:
    """A signed address for one current chunk in object storage, else None."""
    from podcast_mcp.services.media.guest_proxy import uploaded_chunk_key

    if _object_store_client(None) is None:
        return None
    key = uploaded_chunk_key(ws, track_id, chunk_idx, chunk_id)
    if key is None:
        return None
    urls = presigned_proxy_urls(ws.project, track_id, expires_at=expires_at, keys=[key])
    return urls[0] if urls else None


def prune_guest_proxy_objects(project: EpisodeProject) -> None:
    from podcast_mcp.services.media.guest_proxy import prune_guest_objects

    client = _object_store_client(None)
    if client is not None:
        prune_guest_objects(project, client)


def delete_proxy_objects_if_unused(
    ws: ProjectWorkspace,
    track_id: str,
    *,
    object_store: ObjectStoreConfig | ObjectStoreClient | None = None,
) -> bool:
    """Best-effort delete object storage proxy objects when no active view/play shares remain."""
    from podcast_mcp.services.media.guest_proxy import (
        delete_guest_objects,
        guest_object_prefix,
        uploaded_keys,
    )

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

    try:
        _delete_host_objects(ws.project, client, track_id)
    except Exception:
        log.warning("Failed to delete old proxy objects of %s", track_id, exc_info=True)
        return False
    prefix = guest_object_prefix(ws.project, track_id)
    mine = {k for k in uploaded_keys(ws.project) if k.startswith(prefix)}
    if not delete_guest_objects(ws.project, client, mine):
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
