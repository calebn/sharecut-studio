"""Pause/resume live review sharing without revoking links or touching ``EpisodeProject``."""

from __future__ import annotations

import json
import logging
import re
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from podcast_mcp.models import EpisodeProject, workspace_artifacts_dir
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import share_results as _sr
from podcast_mcp.services.collaboration.frozen_view import build_timeline_snapshot
from podcast_mcp.services.collaboration.review_shares import (
    effective_review_version_id,
    sidecar_share,
    touch_share_last_used_for_workspace,
    update_sidecar_share_pause,
)
from podcast_mcp.services.collaboration.review_versions import (
    TIMELINE_SNAPSHOT_NAME,
    TimelineSnapshot,
    get_version,
    read_review_timeline_snapshot,
)
from podcast_mcp.services.collaboration.share_registry import (
    SHARE_KIND_REVIEW,
    get_share_registry,
    utc_now,
)
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError

log = logging.getLogger(__name__)

PAUSED_META_NAME = "meta.json"
PAUSED_SNAPSHOT_FORMAT = 1
_SAFE_SHARE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class SharePauseNotLiveError(CodedValueError):
    """Target share cannot be paused because it is not an unpinned live review link (HTTP 409)."""

    code = "share_pause_not_live"


class SharePausedError(CodedValueError):
    """Host temporarily paused live updates on this review link (HTTP 409)."""

    code = "share_paused"


class PausedViewUnavailableError(CodedValueError):
    """Paused snapshot for a paused share link is missing or unreadable (HTTP 409)."""

    code = "paused_review_view_unavailable"


def is_share_paused(row: Mapping[str, Any]) -> bool:
    """True when *row* is an active unpinned live review share currently paused by host."""
    kind = str(row.get("kind") or SHARE_KIND_REVIEW)
    if kind != SHARE_KIND_REVIEW or row.get("deliver_listen"):
        return False
    if "follow_latest" in row and not row.get("follow_latest"):
        return False
    return bool(row.get("paused"))


def is_token_paused_live(token: str) -> bool:
    """Fast active-registry check used by long-lived WS loops to follow pause toggles live."""
    try:
        row = get_share_registry().get_active(token)
    except Exception:
        log.debug("paused state check failed for token", exc_info=True)
        return False
    if row is None or not row.get("paused"):
        return False
    return str(row.get("kind") or SHARE_KIND_REVIEW) == SHARE_KIND_REVIEW and not bool(
        row.get("deliver_listen")
    )


def paused_snapshot_dir(project: EpisodeProject, share_id: str) -> Path:
    """Directory holding the frozen pause snapshot for *share_id*."""
    cleaned = str(share_id or "").strip()
    if not _SAFE_SHARE_ID_RE.fullmatch(cleaned):
        raise CodedValueError("invalid share id for pause snapshot", code="share_not_found")
    return workspace_artifacts_dir(project.workspace_path()) / "review" / "paused" / cleaned


def cleanup_paused_snapshot(project: EpisodeProject, share_id: str | None) -> None:
    """Remove any saved pause snapshot for *share_id* when resuming or finalizing revoke."""
    cleaned = str(share_id or "").strip()
    if not _SAFE_SHARE_ID_RE.fullmatch(cleaned):
        return
    directory = paused_snapshot_dir(project, cleaned)
    if directory.exists():
        shutil.rmtree(directory, ignore_errors=True)


def _snapshot_proxy_tracks(ws: ProjectWorkspace) -> Mapping[str, Mapping[str, Any]]:
    from podcast_mcp.services.media import ensure_proxy_manifest

    try:
        generation = ensure_proxy_manifest(ws)
    except (CodedValueError, FileNotFoundError, OSError):
        log.debug("Skipping proxy manifest capture for paused snapshot", exc_info=True)
        return {}
    return {
        tid: {
            "hash": art.hash,
            "chunk_sec": art.chunk_sec,
            "overlap_ms": art.overlap_ms,
            "chunk_count": art.chunk_count,
            "duration_sec": art.duration_sec,
        }
        for tid, art in generation.tracks.items()
    }


def capture_paused_snapshot(
    ws: ProjectWorkspace,
    share_id: str,
    *,
    row: Mapping[str, Any],
    paused_at: str,
) -> Path:
    """Freeze the live guest ProjectView and proxy metadata before marking a link paused."""
    from podcast_mcp.services.document_sync import ViewProjection, dump_projection_locked

    directory = paused_snapshot_dir(ws.project, share_id)
    directory.mkdir(parents=True, exist_ok=True)
    dumped, _ = dump_projection_locked(ws, projection=ViewProjection.FULL.value, audience="guest")
    snapshot = build_timeline_snapshot(dumped)
    review_version_id = effective_review_version_id(ws.project, row)
    proxy_tracks = _snapshot_proxy_tracks(ws)
    write_json_atomic(directory / TIMELINE_SNAPSHOT_NAME, dict(snapshot))
    write_json_atomic(
        directory / PAUSED_META_NAME,
        {
            "format": PAUSED_SNAPSHOT_FORMAT,
            "paused_at": paused_at,
            "review_version_id": review_version_id,
            "proxy_tracks": proxy_tracks,
        },
    )
    return directory


def paused_snapshot_for(row: Mapping[str, Any], ws: Any) -> TimelineSnapshot | None:
    """Return the saved pause snapshot when *row* is paused, or ``None`` when live."""
    if not is_share_paused(row):
        return None
    share_id = str(row.get("id") or "")
    if not _SAFE_SHARE_ID_RE.fullmatch(share_id):
        raise PausedViewUnavailableError("The paused snapshot of this link cannot be read.")
    directory = paused_snapshot_dir(ws.project, share_id)
    snapshot = read_review_timeline_snapshot(directory)
    if snapshot is None:
        raise PausedViewUnavailableError("The paused snapshot of this link cannot be read.")
    return snapshot


def paused_meta_for(row: Mapping[str, Any], ws: Any) -> Mapping[str, Any] | None:
    """Return saved pause metadata when *row* is paused, else ``None``."""
    if not is_share_paused(row):
        return None
    share_id = str(row.get("id") or "")
    if not _SAFE_SHARE_ID_RE.fullmatch(share_id):
        return None
    meta_path = paused_snapshot_dir(ws.project, share_id) / PAUSED_META_NAME
    if not meta_path.is_file():
        return None
    try:
        loaded = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("Could not read pause metadata for %s", share_id, exc_info=True)
        return None
    return loaded if isinstance(loaded, dict) else None


def paused_proxy_manifest_for(
    row: Mapping[str, Any],
    ws: Any,
    *,
    token: str,
) -> Mapping[str, Any] | None:
    """Serve frozen proxy descriptors recorded when the live link paused (if any)."""
    if not is_share_paused(row):
        return None
    meta = paused_meta_for(row, ws)
    if meta is None:
        raise PausedViewUnavailableError("The paused snapshot of this link cannot be read.")
    raw_tracks = meta.get("proxy_tracks")
    if not isinstance(raw_tracks, Mapping):
        return {"tracks": {}}
    tracks_out: dict[str, dict[str, Any]] = {}
    for tid, desc in raw_tracks.items():
        if not isinstance(tid, str) or not isinstance(desc, Mapping):
            continue
        proxy_hash = str(desc.get("hash") or "")
        chunk_count = int(desc.get("chunk_count") or 0)
        tracks_out[tid] = {
            "hash": proxy_hash,
            "chunk_sec": float(desc.get("chunk_sec") or 0.0),
            "overlap_ms": int(desc.get("overlap_ms") or 0),
            "chunk_count": chunk_count,
            "duration_sec": float(desc.get("duration_sec") or 0.0),
            "urls": [
                f"/api/review/{token}/daw/proxy/{tid}/{proxy_hash}/{i}" for i in range(chunk_count)
            ],
        }
    return {"tracks": tracks_out}


def paused_proxy_hash_allowed(
    row: Mapping[str, Any], ws: Any, track_id: str, proxy_hash: str | None
) -> bool:
    """Verify a chunk hash belongs to the paused proxy snapshot when paused."""
    meta = paused_meta_for(row, ws)
    if meta is None:
        return True
    tracks = meta.get("proxy_tracks")
    if not isinstance(tracks, Mapping) or track_id not in tracks:
        return False
    desc = tracks.get(track_id)
    if not isinstance(desc, Mapping):
        return False
    return proxy_hash is not None and str(desc.get("hash") or "") == proxy_hash


def require_paused_proxy_chunk_allowed(
    row: Mapping[str, Any], ws: Any, track_id: str, proxy_hash: str | None
) -> None:
    """Raise ``proxy_generation_unavailable`` if *row* is paused with a different hash."""
    if is_share_paused(row) and not paused_proxy_hash_allowed(row, ws, track_id, proxy_hash):
        raise CodedKeyError(
            "Proxy generation is no longer available", code="proxy_generation_unavailable"
        )


def snapshot_for_share(row: Mapping[str, Any], ws: Any) -> TimelineSnapshot | None:
    """Return pinned frozen snapshot OR pause snapshot when active, else ``None``."""
    from podcast_mcp.services.collaboration.frozen_view import frozen_snapshot_for

    return frozen_snapshot_for(row, ws) or paused_snapshot_for(row, ws)


def apply_paused_version_to_row(row: Mapping[str, Any], ws: Any) -> Mapping[str, Any]:
    """Pin ``review_version_id`` onto the pre-pause snapshot version when paused."""
    paused_snap = paused_snapshot_for(row, ws)
    if paused_snap is None:
        return row
    meta = paused_meta_for(row, ws)
    paused_vid = str((meta or {}).get("review_version_id") or "")
    if paused_vid:
        row = {**row, "review_version_id": paused_vid}
    return row


def apply_pause_to_project_view(
    row: Mapping[str, Any], ws: Any, out: dict[str, Any], *, frozen: Any
) -> Mapping[str, Any]:
    """Attach ``sharing_paused`` / ``paused_at`` and paused duration to ``ShareProjectView``."""
    paused = None if frozen is not None else paused_snapshot_for(row, ws)
    out["sharing_paused"] = paused is not None
    if paused is not None:
        out["timeline_duration_sec"] = float(paused["view"]["timeline_duration_sec"])
        if row.get("paused_at"):
            out["paused_at"] = str(row["paused_at"])
    return out


def cleanup_revoked_snapshot(
    project: EpisodeProject, token: str, rows: Sequence[Mapping[str, Any]]
) -> None:
    """Clean up pause snapshot for a permanently revoked share matching *token*."""
    for row in rows:
        if row.get("token") == token and row.get("id"):
            cleanup_paused_snapshot(project, str(row["id"]))


def refuse_if_paused(row: Mapping[str, Any], what: str) -> None:
    """Refuse live mutations while the host paused live updates on this review link."""
    if is_share_paused(row):
        raise SharePausedError(
            f"{what} isn't available while the host paused live updates on this link."
        )


def refuse_paused_command(row: Mapping[str, Any], command_type: str) -> None:
    """Refuse edit/suggest document commands while sharing is paused."""
    refuse_if_paused(row, f"Command {command_type}")


def _publish_pause_event(ws: ProjectWorkspace, share_id: str, paused: bool) -> None:
    from podcast_mcp.services.document_sync import document_hub_key
    from podcast_mcp.services.session_sync import get_hub

    if not share_id:
        return
    get_hub().publish(
        document_hub_key(ws.project),
        {
            "type": "SharePauseState",
            "plane": "document",
            "share_id": share_id,
            "paused": paused,
        },
    )


def _version_label(project: EpisodeProject, vid: str) -> str | None:
    if not vid:
        return None
    try:
        return str(get_version(project, vid).label)
    except KeyError:
        return None


def set_share_paused(
    ws: ProjectWorkspace,
    token: str,
    *,
    paused: bool,
    public_base_url: str | None = None,
) -> _sr.PresentedShare:
    """Pause or resume live updates for one unpinned review link of *ws*."""
    from podcast_mcp.services.collaboration.share import present_share

    workspace = ws.project.workspace_path().resolve()
    reg = get_share_registry()
    touch_share_last_used_for_workspace(workspace, token)
    row = reg.get_active(token)
    if row is None or Path(str(row.get("project_workspace") or "")).resolve() != workspace:
        raise CodedKeyError("invalid or revoked share token", code="share_not_found")
    share_id = str(row.get("id") or "")
    side = sidecar_share(workspace, share_id) or {}
    merged: dict[str, Any] = {**side, **row, "token": token, "revoked": False}
    if (
        str(merged.get("kind") or SHARE_KIND_REVIEW) != SHARE_KIND_REVIEW
        or bool(merged.get("deliver_listen"))
        or not bool(merged.get("follow_latest"))
    ):
        raise SharePauseNotLiveError("Only unpinned live review links can be paused.")
    if not share_id:
        raise CodedValueError("share has no share id", code="share_not_found")

    was_paused = bool(merged.get("paused"))
    if paused:
        existing_dir = paused_snapshot_dir(ws.project, share_id)
        needs_capture = (
            not was_paused
            or not (existing_dir / TIMELINE_SNAPSHOT_NAME).is_file()
            or not (existing_dir / PAUSED_META_NAME).is_file()
        )
        paused_at = (
            str(merged.get("paused_at") or "")
            if was_paused and not needs_capture
            else utc_now().isoformat()
        )
        if needs_capture:
            capture_paused_snapshot(ws, share_id, row=merged, paused_at=paused_at)
        updated = reg.set_paused(
            token,
            project_workspace=str(workspace),
            paused=True,
            paused_at=paused_at,
        )
        update_sidecar_share_pause(workspace, share_id, paused=True, paused_at=paused_at)
        merged_out: dict[str, Any] = {**side, **updated, "token": token, "revoked": False}
        if not was_paused:
            _publish_pause_event(ws, share_id, True)
    else:
        updated = reg.set_paused(
            token,
            project_workspace=str(workspace),
            paused=False,
            paused_at=None,
        )
        update_sidecar_share_pause(workspace, share_id, paused=False, paused_at=None)
        cleanup_paused_snapshot(ws.project, share_id)
        merged_out = {**side, **updated, "token": token, "revoked": False}
        merged_out.pop("paused", None)
        merged_out.pop("paused_at", None)
        if was_paused:
            _publish_pause_event(ws, share_id, False)

    vid = effective_review_version_id(ws.project, merged_out)
    label = _version_label(ws.project, vid)
    return present_share(merged_out, public_base_url=public_base_url, version_label=label)
