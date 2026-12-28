"""Pause/resume live review sharing without revoking links or touching ``EpisodeProject``."""

from __future__ import annotations

import contextlib
import json
import logging
import re
import shutil
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, NotRequired
from uuid import uuid4

from filelock import Timeout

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
)
from podcast_mcp.services.collaboration.share_registry import (
    SHARE_KIND_REVIEW,
    get_share_registry,
    utc_now,
)
from podcast_mcp.util.atomic_json import copy_file_atomic, write_json_atomic
from podcast_mcp.util.coded_error import (
    CodedError,
    CodedFileNotFoundError,
    CodedKeyError,
    CodedValueError,
)
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.process import CalledProcessError, TimeoutExpired
from podcast_mcp.util.workspace_admission import operation, project_ref
from podcast_mcp.util.workspace_paths import resolve_under_workspace, resolve_within

if TYPE_CHECKING:
    from podcast_mcp.services.media import WaveformStatusResult

log = logging.getLogger(__name__)

PAUSED_META_NAME = "meta.json"
PAUSED_PREMIX_NAME = "premix.wav"
PAUSED_PROXY_DIR = "proxy"
PAUSED_SNAPSHOT_FORMAT = 2
_SWAP_WAIT_SEC = 30.0
#: No capture runs this long.
_CAPTURE_ABANDONED_SEC = 24 * 3600.0
_SAFE_SHARE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_TRACK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_PROXY_HASH_RE = re.compile(r"^(?:[0-9a-f]{16}|[0-9a-f]{64})$")


class SharePauseNotLiveError(CodedValueError):
    """Target share cannot be paused because it is not an unpinned live review link (HTTP 409)."""

    code = "share_pause_not_live"


class SharePausedError(CodedValueError):
    """Host temporarily paused live updates on this review link (HTTP 409)."""

    code = "share_paused"


class PausedViewUnavailableError(CodedValueError):
    """Paused snapshot for a paused share link is missing or unreadable (HTTP 409)."""

    code = "paused_review_view_unavailable"


class SharePauseAudioError(CodedValueError):
    """Pause refused because the link's audio could not be frozen (HTTP 409)."""

    code = "share_pause_audio_unavailable"


class PausedTimeline(TimelineSnapshot):
    """What a paused link shows. One paused by an earlier version has no ``head``."""

    #: The step of History it is of: a comment on it can be sent after the link was resumed.
    head: NotRequired[Mapping[str, str]]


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
    row = get_share_registry().get_active(token)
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


def _swap_lock_path(directory: Path) -> Path:
    return directory.parent / "swap.lock"


def cleanup_paused_snapshot(project: EpisodeProject, share_id: str | None) -> None:
    """Remove any saved pause snapshot for *share_id* when resuming or finalizing revoke."""
    cleaned = str(share_id or "").strip()
    if not _SAFE_SHARE_ID_RE.fullmatch(cleaned):
        return
    directory = paused_snapshot_dir(project, cleaned)
    if directory.exists():
        shutil.rmtree(directory, ignore_errors=True)
    _remove_abandoned_captures(directory.parent)


def _remove_abandoned_captures(folder: Path) -> None:
    """Remove what a pause left behind when ShareCut was closed or killed in the middle of it."""
    before = time.time() - _CAPTURE_ABANDONED_SEC
    for staging in folder.glob(".*.*"):
        with contextlib.suppress(OSError):
            if staging.is_dir() and staging.stat().st_mtime < before:
                shutil.rmtree(staging, ignore_errors=True)


def _copy_snapshot_file(src: Path, dst: Path) -> None:
    copy_file_atomic(src, dst)


def _proxy_descriptor_meta(item: Any, *, include_context: bool = False) -> Mapping[str, Any]:
    artifact = item.artifact
    out: dict[str, Any] = {
        "hash": item.hash,
        "chunk_hashes": list(item.chunk_ids),
        "chunk_sec": float(artifact.chunk_sec),
        "overlap_ms": int(artifact.overlap_ms),
        "chunk_count": int(artifact.chunk_count),
        "duration_sec": float(artifact.duration_sec),
    }
    if include_context:
        out["context_track_id"] = str(artifact.context_track_id)
    return out


def _preserve_proxy_chunks(ws: ProjectWorkspace, directory: Path, items: Sequence[Any]) -> None:
    from podcast_mcp.services.media import guest_chunk_path

    proxy_root = directory / PAUSED_PROXY_DIR
    for item in items:
        tid = str(item.artifact.context_track_id)
        dst_dir = resolve_within(proxy_root, tid)
        for idx, chunk_id in enumerate(item.chunk_ids):
            src = guest_chunk_path(ws, tid, idx, chunk_id)
            _copy_snapshot_file(src, dst_dir / f"{chunk_id}.mp3")


def _has_source_audio(project: EpisodeProject) -> bool:
    return any(t.media for t in project.tracks) or any(c.source_id for c in project.clips)


def _silent_proxy_manifest(ws: ProjectWorkspace) -> Mapping[str, Any]:
    from podcast_mcp.services.media import project_basis

    basis = project_basis(ws.project, ws.effective_config())
    return {
        "revision": "",
        "project_basis": basis.model_dump(mode="json"),
        "tracks": {},
        "artifacts": {},
        "occurrences": {},
    }


def _recording_missing(project: EpisodeProject) -> bool:
    stored = [t.media.path for t in project.tracks if t.media]
    stored += [
        source.path
        for c in project.clips
        if c.source_id and (source := project.source_by_id(c.source_id))
    ]
    return any(not resolve_under_workspace(project, path).is_file() for path in stored)


def _snapshot_proxy_manifest(ws: ProjectWorkspace, directory: Path) -> Mapping[str, Any] | None:
    """The manifest to freeze, or ``None`` when a missing recording stops the live build too."""
    from podcast_mcp.services.media import guest_manifest

    if not _has_source_audio(ws.project):
        return _silent_proxy_manifest(ws)
    try:
        plan = guest_manifest(ws)
    except FileNotFoundError:
        if not _recording_missing(ws.project):
            raise
        return None
    _preserve_proxy_chunks(ws, directory, plan.all())
    payload = plan.payload(lambda _tid, _chunk, _index: "")
    return {
        "revision": payload["revision"],
        "project_basis": payload["project_basis"],
        "tracks": {tid: _proxy_descriptor_meta(item) for tid, item in plan.tracks.items()},
        "artifacts": {
            item.hash: _proxy_descriptor_meta(item, include_context=True)
            for item in plan.artifacts.values()
        },
        "occurrences": payload["occurrences"],
    }


def _snapshot_premix_audio(ws: ProjectWorkspace, directory: Path) -> bool:
    from podcast_mcp.services.collaboration.frozen_view import verified_premix_stamp
    from podcast_mcp.services.document import PlayService

    try:
        stamp = verified_premix_stamp(ws)
        if stamp is None:
            return False
        src = PlayService(ws).resolve_transport_path("premix", rerender=False).path
    except (CodedFileNotFoundError, CodedValueError, FileNotFoundError, OSError):
        log.debug("Skipping premix capture for paused snapshot", exc_info=True)
        return False
    if not src.is_file():
        return False
    saved = directory / PAUSED_PREMIX_NAME
    _copy_snapshot_file(src, saved)
    if verified_premix_stamp(ws) != stamp:
        saved.unlink(missing_ok=True)
        return False
    return True


def capture_paused_snapshot(
    ws: ProjectWorkspace,
    share_id: str,
    *,
    row: Mapping[str, Any],
    paused_at: str,
) -> Path:
    """Freeze the live guest ProjectView, proxy chunks, and premix before pausing a link."""
    from podcast_mcp.services.document_sync import ViewProjection, dump_projection_locked

    directory = paused_snapshot_dir(ws.project, share_id)
    # An overlapping pause of the same link must not write into or remove this capture.
    staging = directory.with_name(f".{directory.name}.{uuid4().hex}")
    _remove_abandoned_captures(directory.parent)
    staging.mkdir(parents=True)
    try:
        dumped, _ = dump_projection_locked(
            ws, projection=ViewProjection.FULL.value, audience="guest"
        )
        history = ws.project.history
        snapshot: PausedTimeline = {
            **build_timeline_snapshot(dumped, ws.project),
            "head": {"head_id": history.head_id(), "edit_head_id": history.edit_head_id()},
        }
        review_version_id = effective_review_version_id(ws.project, row)
        proxy_manifest = _snapshot_proxy_manifest(ws, staging)
        has_premix = _snapshot_premix_audio(ws, staging)
        write_json_atomic(staging / TIMELINE_SNAPSHOT_NAME, dict(snapshot))
        write_json_atomic(
            staging / PAUSED_META_NAME,
            {
                "format": PAUSED_SNAPSHOT_FORMAT,
                "paused_at": paused_at,
                "review_version_id": review_version_id,
                "has_premix": has_premix,
                "proxy_manifest": proxy_manifest,
            },
        )
        # Two pauses of one link can end at the same moment; the later one's snapshot stays.
        with hold_shared_file_lock(_swap_lock_path(directory), timeout=_SWAP_WAIT_SEC):
            shutil.rmtree(directory, ignore_errors=True)
            staging.replace(directory)
    except BaseException as exc:
        shutil.rmtree(staging, ignore_errors=True)
        # A busy project (``filelock.Timeout``, an ``OSError``) keeps its own retry answer.
        if isinstance(exc, Timeout) or not isinstance(
            exc,
            (CodedError, OSError, RuntimeError, ValueError, CalledProcessError, TimeoutExpired),
        ):
            raise
        log.debug("Could not freeze the audio of share %s", share_id, exc_info=True)
        # Only a coded message is written for the host; others can carry paths.
        if not isinstance(exc, CodedError):
            reason = "Check that its recordings are on this computer and the disk has space, then try again."
        elif exc.code == "proxy_artifact_damaged":
            reason = "A saved piece of its audio is incomplete or damaged."
        else:
            reason = str(exc)
        raise SharePauseAudioError(
            "Couldn't pause sharing: the audio for this link couldn't be saved, "
            f"so the link was not changed. {reason}"
        ) from exc
    return directory


def paused_snapshot_for(row: Mapping[str, Any], ws: Any) -> TimelineSnapshot | None:
    """The saved pause snapshot when *row* is paused, or ``None`` when live.

    The dict is shared: callers must not mutate it.
    """
    from podcast_mcp.services.collaboration.frozen_view import cached_timeline_snapshot

    if not is_share_paused(row):
        return None
    share_id = str(row.get("id") or "")
    if not _SAFE_SHARE_ID_RE.fullmatch(share_id):
        raise PausedViewUnavailableError("The paused snapshot of this link cannot be read.")
    with operation(project_ref(ws.project)) as workspace:
        snapshot = cached_timeline_snapshot(workspace, paused_snapshot_dir(ws.project, share_id))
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


def _saved_manifest(meta: Mapping[str, Any]) -> Mapping[str, Any] | None:
    raw = meta.get("proxy_manifest")
    current = meta.get("format") == PAUSED_SNAPSHOT_FORMAT
    return raw if current and isinstance(raw, Mapping) else None


def _hydrate_proxy_descriptor(
    token: str,
    track_id: str,
    desc: Mapping[str, Any],
) -> Mapping[str, Any]:
    proxy_hash = str(desc.get("hash") or "")
    chunk_count = int(desc.get("chunk_count") or 0)
    chunk_hashes = [str(chunk) for chunk in desc.get("chunk_hashes") or []]
    return {
        "hash": proxy_hash,
        "chunk_hashes": chunk_hashes,
        "chunk_sec": float(desc.get("chunk_sec") or 0.0),
        "overlap_ms": int(desc.get("overlap_ms") or 0),
        "chunk_count": chunk_count,
        "duration_sec": float(desc.get("duration_sec") or 0.0),
        "urls": [
            f"/api/review/{token}/daw/proxy/{track_id}/{chunk}/{i}"
            for i, chunk in enumerate(chunk_hashes)
        ],
    }


def paused_proxy_manifest_for(
    row: Mapping[str, Any],
    ws: Any,
    *,
    token: str,
) -> Mapping[str, Any] | None:
    """The frozen proxy manifest of a paused link, or ``None`` when live.

    A paused snapshot with no manifest is unavailable: it never falls back to live audio.
    """
    if not is_share_paused(row):
        return None
    meta = paused_meta_for(row, ws)
    if meta is None:
        raise PausedViewUnavailableError("The paused snapshot of this link cannot be read.")
    raw_manifest = _saved_manifest(meta)
    if raw_manifest is None:
        raise PausedViewUnavailableError("The paused snapshot of this link has no saved audio.")
    raw_tracks = raw_manifest.get("tracks")
    raw_artifacts = raw_manifest.get("artifacts")
    raw_occurrences = raw_manifest.get("occurrences")
    tracks_out = {
        tid: _hydrate_proxy_descriptor(token, tid, desc)
        for tid, desc in (raw_tracks.items() if isinstance(raw_tracks, Mapping) else ())
        if isinstance(tid, str) and isinstance(desc, Mapping)
    }
    artifacts_out = {
        key: _hydrate_proxy_descriptor(token, str(desc.get("context_track_id") or key), desc)
        for key, desc in (raw_artifacts.items() if isinstance(raw_artifacts, Mapping) else ())
        if isinstance(key, str) and isinstance(desc, Mapping)
    }
    return {
        "revision": str(raw_manifest.get("revision") or ""),
        "project_basis": dict(raw_manifest.get("project_basis") or {})
        if isinstance(raw_manifest.get("project_basis"), Mapping)
        else {},
        "tracks": tracks_out,
        "artifacts": artifacts_out,
        "occurrences": dict(raw_occurrences) if isinstance(raw_occurrences, Mapping) else {},
    }


def _find_paused_descriptor(
    raw_manifest: Mapping[str, Any], track_id: str, chunk_id: str
) -> tuple[bool, Mapping[str, Any] | None]:
    has_track = False
    raw_tracks = raw_manifest.get("tracks")
    if isinstance(raw_tracks, Mapping):
        desc = raw_tracks.get(track_id)
        if isinstance(desc, Mapping):
            has_track = True
            if chunk_id in (desc.get("chunk_hashes") or []):
                return True, desc
    raw_artifacts = raw_manifest.get("artifacts")
    if isinstance(raw_artifacts, Mapping):
        for desc in raw_artifacts.values():
            if not isinstance(desc, Mapping):
                continue
            if str(desc.get("context_track_id") or "") == track_id:
                has_track = True
                if chunk_id in (desc.get("chunk_hashes") or []):
                    return True, desc
    return has_track, None


def paused_proxy_chunk_path(
    row: Mapping[str, Any],
    ws: Any,
    track_id: str,
    chunk_idx: int,
    *,
    proxy_hash: str | None,
) -> Path | None:
    """Resolve a frozen proxy chunk when *row* is paused, or ``None`` when live."""
    if not is_share_paused(row):
        return None
    bad_idx = isinstance(chunk_idx, bool) or chunk_idx < 0
    if (
        not _SAFE_TRACK_ID_RE.fullmatch(track_id)
        or bad_idx
        or proxy_hash is None
        or not _PROXY_HASH_RE.fullmatch(proxy_hash)
    ):
        raise CodedKeyError("Proxy chunk is not available", code="proxy_not_found")
    meta = paused_meta_for(row, ws)
    if meta is None:
        raise PausedViewUnavailableError("The paused snapshot of this link cannot be read.")
    raw_manifest = _saved_manifest(meta)
    if raw_manifest is None:
        raise PausedViewUnavailableError("The paused snapshot of this link has no saved audio.")
    has_track, desc = _find_paused_descriptor(raw_manifest, track_id, proxy_hash)
    if desc is None:
        if has_track:
            raise CodedKeyError(
                "Proxy generation is no longer available", code="proxy_generation_unavailable"
            )
        raise CodedKeyError("Proxy chunk is not available", code="proxy_not_found")
    hashes = desc.get("chunk_hashes") or []
    if chunk_idx >= len(hashes) or hashes[chunk_idx] != proxy_hash:
        raise CodedKeyError("Proxy chunk is not available", code="proxy_not_found")
    share_id = str(row.get("id") or "")
    proxy_root = paused_snapshot_dir(ws.project, share_id) / PAUSED_PROXY_DIR
    preserved = resolve_within(proxy_root, f"{track_id}/{proxy_hash}.mp3")
    if preserved.is_file():
        return preserved
    raise PausedViewUnavailableError("The paused snapshot of this link has no saved audio.")


def paused_premix_audio_path(
    row: Mapping[str, Any], ws: Any, *, requested_version_id: str | None = None
) -> Path | None:
    """Return preserved premix WAV path for a paused share when captured, else ``None``."""
    if requested_version_id is not None or not is_share_paused(row):
        return None
    share_id = str(row.get("id") or "")
    if not _SAFE_SHARE_ID_RE.fullmatch(share_id):
        return None
    snapshot = paused_snapshot_for(row, ws)
    if snapshot is None or "heard" not in snapshot:
        return None
    premix = paused_snapshot_dir(ws.project, share_id) / PAUSED_PREMIX_NAME
    return premix if premix.is_file() else None


def resolve_snapshot_proxy_chunk_path(
    row: Mapping[str, Any], ws: Any, track_id: str, chunk_idx: int, *, proxy_hash: str | None
) -> Path:
    from podcast_mcp.services.media import guest_chunk_path

    paused_chunk = paused_proxy_chunk_path(row, ws, track_id, chunk_idx, proxy_hash=proxy_hash)
    if paused_chunk is not None:
        return paused_chunk
    return guest_chunk_path(ws, track_id, chunk_idx, proxy_hash)


def resolve_snapshot_audio_path(
    row: Mapping[str, Any],
    ws: Any,
    *,
    kind_norm: str,
    requested_version_id: str | None,
    resolve_version: Any,
) -> Path | None:
    """Resolve frozen/paused audio path (refusing live stems), or ``None`` if live."""
    from podcast_mcp.services.collaboration.frozen_view import refuse_if_frozen

    if snapshot_for_share(row, ws) is None:
        return None
    if kind_norm != "premix":
        refuse_if_frozen(row, ws, "Live stem audio")
        refuse_if_paused(row, "Live stem audio")
    if premix := paused_premix_audio_path(row, ws, requested_version_id=requested_version_id):
        return premix
    from podcast_mcp.services.collaboration.guest_audio import shared_review_audio_path

    return shared_review_audio_path(row, ws, resolve_version())


def _paused_waveform_refs(row: Mapping[str, Any], ws: Any) -> set[str] | None:
    """The recordings that a paused link's timeline has, or ``None`` when live."""
    snapshot = paused_snapshot_for(row, ws)
    if snapshot is None:
        return None
    view = snapshot["view"]
    return {f"track:{track.get('id')}" for track in view.get("tracks") or []} | {
        f"source:{clip.get('source_id')}" for clip in (view.get("clips") or {}).get("clips", [])
    }


def waveforms_shown(
    row: Mapping[str, Any], ws: Any, status: WaveformStatusResult
) -> WaveformStatusResult:
    """*status* without the recordings that came after a pause."""
    refs = _paused_waveform_refs(row, ws)
    if refs is None:
        return status
    media = {ref: entry for ref, entry in status.media.items() if ref in refs}
    return status.model_copy(update={"media": media})


def shows_waveform(row: Mapping[str, Any], ref: str) -> bool:
    """Whether a guest may read the waveform *ref*: not of a recording that came after a pause."""
    from podcast_mcp.services.collaboration.share_access import open_resolved_share_workspace

    if not is_share_paused(row):
        return True
    refs = _paused_waveform_refs(*open_resolved_share_workspace(row))
    return refs is None or ref in refs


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
    if paused is not None:
        out["sharing_paused"] = True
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


def refuse_frozen_or_paused(row: Mapping[str, Any], ws: Any, what: str) -> None:
    """Refuse live-timeline actions when the link is pinned frozen or host-paused."""
    from podcast_mcp.services.collaboration.frozen_view import refuse_if_frozen

    refuse_if_frozen(row, ws, what)
    refuse_if_paused(row, what)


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
    from podcast_mcp.services.collaboration.share_present import present_share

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
    # A resume that ends during a pause must not leave the link paused without its snapshot.
    lock_path = _swap_lock_path(paused_snapshot_dir(ws.project, share_id))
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
        while True:
            if needs_capture:
                capture_paused_snapshot(ws, share_id, row=merged, paused_at=paused_at)
            with hold_shared_file_lock(lock_path, timeout=_SWAP_WAIT_SEC):
                needs_capture = not (existing_dir / PAUSED_META_NAME).is_file()
                if not needs_capture:
                    updated = reg.set_paused(
                        token,
                        project_workspace=str(workspace),
                        paused=True,
                        paused_at=paused_at,
                    )
                    break
        update_sidecar_share_pause(workspace, share_id, paused=True, paused_at=paused_at)
        merged_out: dict[str, Any] = {**side, **updated, "token": token, "revoked": False}
        if not was_paused:
            _publish_pause_event(ws, share_id, True)
    else:
        with hold_shared_file_lock(lock_path, timeout=_SWAP_WAIT_SEC):
            updated = reg.set_paused(
                token,
                project_workspace=str(workspace),
                paused=False,
                paused_at=None,
            )
            cleanup_paused_snapshot(ws.project, share_id)
        update_sidecar_share_pause(workspace, share_id, paused=False, paused_at=None)
        merged_out = {**side, **updated, "token": token, "revoked": False}
        merged_out.pop("paused", None)
        merged_out.pop("paused_at", None)
        if was_paused:
            _publish_pause_event(ws, share_id, False)

    vid = effective_review_version_id(ws.project, merged_out)
    label = _version_label(ws.project, vid)
    return present_share(merged_out, public_base_url=public_base_url, version_label=label)
