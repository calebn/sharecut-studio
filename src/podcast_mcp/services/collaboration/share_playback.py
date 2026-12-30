"""Audio, waveforms and proxies a share link serves."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.project.io import open_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import share_pause as _sp
from podcast_mcp.services.collaboration.frozen_view import (
    frozen_review_unavailable,
    is_pinned_frozen,
    refuse_if_frozen,
    require_frozen_timeline,
)
from podcast_mcp.services.collaboration.guest_audio import (
    cached_drawn_spans,
    drawn_spans,
    keeps_pinned_mix,
    require_current_live_audio,
    require_current_range_mix,
    shared_review_audio_path,
)
from podcast_mcp.services.collaboration.share_access import (
    _missing_version_refusal,
    _share_entry_file,
    _version_resolved,
    lookup_share,
    open_resolved_share_workspace,
    open_share_workspace,
    require_share_cap,
    require_share_command,
)
from podcast_mcp.services.collaboration.share_capabilities import (
    CAP_PLAY,
    CAP_VIEW,
    has_capability,
)
from podcast_mcp.services.collaboration.share_registry import (
    SHARE_KIND_REVIEW,
)
from podcast_mcp.services.document import (
    WaveformSnapWindow,
)
from podcast_mcp.services.media import (
    WaveformStatusResult,
    restore_freed,
    upload_review_version_to_object_store,
)
from podcast_mcp.util.coded_error import (
    CodedKeyError,
    CodedPermissionError,
    CodedValueError,
)
from podcast_mcp.util.project_state import (
    FileRevision,
    ProjectBusyError,
    file_revision,
)
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation, project_ref

log = logging.getLogger("podcast_mcp.services.collaboration.share")


# Guest DAW audio kinds - never raw (host media paths) or arbitrary kinds.
_DAW_AUDIO_KINDS = frozenset({"premix", "stem", "processed", "review"})


_SAFE_REVIEW_VERSION_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")


def _validate_requested_version_id(version_id: str) -> str:
    if not _SAFE_REVIEW_VERSION_ID_RE.fullmatch(version_id):
        raise CodedKeyError("review version not found", code="review_version_not_found")
    return version_id


def _resolve_requested_version_id(row: Mapping[str, Any], requested_version_id: str | None) -> str:
    current = str(row.get("review_version_id") or "")
    if requested_version_id is None:
        return current
    vid = _validate_requested_version_id(requested_version_id)
    # A paused link has its own version too: one published since would show what the pause hides.
    fixed = not row.get("follow_latest") or _sp.is_share_paused(row)
    if fixed and vid != current:
        raise CodedKeyError("review version not found", code="review_version_not_found")
    return vid


_GUEST_WAVEFORM_REFS = ("track:", "source:")


class _ReviewVersionChanged(Exception):
    pass


class _ReviewVersionIndex(NamedTuple):
    ids: frozenset[str]
    workspace: WorkspaceRef | Path


@lru_cache(maxsize=16)
def _review_versions_at_revision(project_path: Path, revision: FileRevision) -> _ReviewVersionIndex:
    if file_revision(project_path) != revision:
        raise _ReviewVersionChanged
    _, project = open_project(project_path)
    if file_revision(project_path) != revision:
        raise _ReviewVersionChanged
    return _ReviewVersionIndex(
        frozenset(version.id for version in project.review.versions), project_ref(project)
    )


def _current_review_versions(project_path: Path) -> _ReviewVersionIndex:
    for _ in range(2):
        try:
            revision = file_revision(project_path)
            versions = _review_versions_at_revision(project_path, revision)
            if file_revision(project_path) == revision:
                return versions
        except _ReviewVersionChanged:
            continue
    raise ProjectBusyError(str(project_path))


def share_daw_waveform_status(token: str) -> WaveformStatusResult:
    """Raw-media pyramid status for guests (``view``); stems are host-only.

    Like the host route, this queues missing pyramids: it is the only builder for
    media that predates the eager hooks. The build pool dedupes by output file, so
    a guest can cause at most one build per missing ref.
    """
    from podcast_mcp.services.media import shared_waveform_status, waveform_status

    row, ws = require_share_cap(token, CAP_VIEW)
    status = _sp.waveforms_shown(row, ws, waveform_status(ws.path, "raw"))
    return shared_waveform_status(status, drawn_spans(row, ws))


def share_daw_waveform_tiles(
    token: str, *, ref: str, key: str, level: int, start: int, count: int
) -> bytes:
    """Pyramid data tiles for guests (``view``): raw refs only, silent outside the shared timeline.

    There is deliberately no guest PCM window: raw samples never go to guests.
    """
    from podcast_mcp.services.media import media_index, shared_tile_bytes

    row = lookup_share(token, kind=SHARE_KIND_REVIEW)
    project_path = _share_entry_file(row).resolve()
    vid = str(row.get("review_version_id") or "")
    if is_pinned_frozen(row):
        if not vid:
            raise frozen_review_unavailable()
        versions = _current_review_versions(project_path)
        if vid not in versions.ids:
            raise _missing_version_refusal(row, vid)
        _version_resolved(row, vid)
        require_frozen_timeline(versions.workspace, vid)
    elif vid:
        versions = _current_review_versions(project_path)
        # Any live version keeps a follow-latest link valid.
        if vid not in versions.ids and not (row.get("follow_latest") and versions.ids):
            raise _missing_version_refusal(row, vid)
        _version_resolved(row, vid)
    if not has_capability(row.get("capabilities"), CAP_VIEW):
        raise CodedPermissionError("share does not allow view", code="share_capability_required")
    if not ref.startswith(_GUEST_WAVEFORM_REFS):
        raise CodedValueError(
            "guests may only read track: and source: waveforms", code="invalid_waveform_request"
        )
    entry = media_index(project_path).refs.get(ref)
    if entry is None or not _sp.shows_waveform(row, ref):
        raise CodedKeyError("waveform not found", code="waveform_not_found")
    spans = cached_drawn_spans(row, project_path, lambda: open_resolved_share_workspace(row)[1])
    return shared_tile_bytes(project_path, ref, key, spans, level=level, start=start, count=count)


def share_daw_waveform_snap(
    token: str,
    *,
    track_id: str,
    start: float,
    end: float,
    timeline: bool = False,
    focus: float | None = None,
) -> WaveformSnapWindow:
    from podcast_mcp.services.document import AnalysisService

    row, ws = require_share_command(token, "EditSelectedRange")
    _sp.refuse_frozen_or_paused(row, ws, "Snapping to the live waveform")
    return AnalysisService(ws).waveform_snap_window(
        track_id=track_id,
        start=start,
        end=end,
        timeline=timeline,
        focus=focus,
    )


def share_proxy_manifest(
    token: str, *, loopback_page: bool = False, restore: bool = False, play: str | None = None
) -> Mapping[str, Any]:
    """Per-track proxy chunk URLs for guest ShareCut Studio (object storage or local fallback).

    A page served from a loopback origin cannot fetch object-store URLs under its
    ``connect-src 'self'`` policy, so it always gets the share's own chunk URLs.
    ``restore`` says the guest pressed Play: a live link then fetches freed originals back.
    ``play`` is that press's id, which undoes the link's own cancel only if it is new.
    """
    from podcast_mcp.services.collaboration.share_page import object_store_cors_blocked
    from podcast_mcp.services.media import guest_bucket_urls, guest_manifest

    row, ws = require_share_cap(token, CAP_VIEW)
    if not has_capability(row.get("capabilities"), CAP_PLAY):
        raise CodedPermissionError("share does not allow play", code="share_capability_required")
    refuse_if_frozen(row, ws, "Live stem proxies")
    if (paused_manifest := _sp.paused_proxy_manifest_for(row, ws, token=token)) is not None:
        return paused_manifest
    if restore and not _sp.is_share_paused(row):
        restore_freed(ws, wait=False, guest=True, play_id=play)
    plan = guest_manifest(ws)
    # Uploads the chunks. The manifest names the share's own routes, which sign per request.
    urls = guest_bucket_urls(ws, plan, expires_at=row.get("expires_at"))

    def chunk_url(tid: str, proxy_hash: str, index: int) -> str:
        return f"/api/review/{token}/daw/proxy/{tid}/{proxy_hash}/{index}"

    out: dict[str, Any] = dict(plan.payload(chunk_url))
    probe_url = next((signed[0] for signed in urls.values() if signed), None)
    if loopback_page or probe_url is None:
        return out
    if (blocked := object_store_cors_blocked(probe_url)) is not None:
        log.warning("Object store has no CORS rule for %s; guests use the share", blocked.origin)
        out["object_store_cors"] = {"status": "blocked", "origin": blocked.origin}
    return out


def _require_live_stems(token: str) -> tuple[Mapping[str, Any], Any]:
    row, ws = require_share_cap(token, CAP_VIEW, to_read=True)
    if not has_capability(row.get("capabilities"), CAP_PLAY):
        raise CodedPermissionError("share does not allow play", code="share_capability_required")
    refuse_if_frozen(row, ws, "Live stem proxies")
    return row, ws


def share_proxy_chunk_url(
    token: str,
    track_id: str,
    chunk_idx: int,
    *,
    proxy_hash: str | None = None,
) -> str | None:
    """A signed object-storage address for a live chunk a guest can read there, else None."""
    from podcast_mcp.services.collaboration.share_page import object_store_cors_blocked
    from podcast_mcp.services.media import guest_chunk_url

    row, ws = _require_live_stems(token)
    if _sp.is_share_paused(row):
        return None
    url = guest_chunk_url(ws, track_id, chunk_idx, proxy_hash, expires_at=row.get("expires_at"))
    if url is None or object_store_cors_blocked(url) is not None:
        return None
    return url


def share_proxy_chunk_path(
    token: str,
    track_id: str,
    chunk_idx: int,
    *,
    proxy_hash: str | None = None,
) -> Path:
    row, ws = _require_live_stems(token)
    return _sp.resolve_snapshot_proxy_chunk_path(
        row, ws, track_id, chunk_idx, proxy_hash=proxy_hash
    )


def share_selected_range_audio(token: str, target: ExactRangeTarget) -> Path:
    from podcast_mcp.services.document import PlayService

    row, ws = require_share_cap(token, CAP_VIEW)
    _sp.refuse_frozen_or_paused(row, ws, "Playing a selected range")
    restore_freed(ws, wait=False, guest=True)
    defaults = ws.effective_config()
    with ws.transaction() as project:
        require_current_range_mix(project, defaults)
        mix = share_daw_audio_path(token, kind="premix")
        return PlayService(ws).play_selected_range(target, full_mix_path=mix)


def share_daw_audio_path(
    token: str,
    *,
    kind: str = "premix",
    track_id: str | None = None,
    requested_version_id: str | None = None,
) -> Path:
    """Resolve guest DAW audio. Whitelists kinds; never rerenders."""
    from podcast_mcp.gui.audio import resolve_viewer_audio

    kind_norm = (kind or "premix").strip().lower()
    if kind_norm not in _DAW_AUDIO_KINDS:
        raise CodedPermissionError(
            "share does not allow this audio kind", code="share_capability_required"
        )
    row, ws = require_share_cap(token, CAP_PLAY)
    if requested_version_id is not None and kind_norm in ("premix", "review"):
        _validate_requested_version_id(requested_version_id)
    if kind_norm == "review":
        vid = _resolve_requested_version_id(row, requested_version_id)
        return shared_review_audio_path(row, ws, vid)
    if (
        snap_audio := _sp.resolve_snapshot_audio_path(
            row,
            ws,
            kind_norm=kind_norm,
            requested_version_id=requested_version_id,
            resolve_version=lambda: _resolve_requested_version_id(row, requested_version_id),
        )
    ) is not None:
        return snap_audio
    if kind_norm in ("stem", "processed") and track_id:
        known = {t.id for t in ws.project.tracks}
        if track_id not in known:
            raise CodedKeyError("track not found", code="track_not_found")
    path = resolve_viewer_audio(ws, kind=kind_norm, track_id=track_id, rerender=False)
    require_current_live_audio(ws, kind_norm, track_id)
    return path


def share_audio_path(token: str) -> Path:
    row, ws = open_share_workspace(token, to_read=True)
    if not has_capability(row.get("capabilities"), CAP_PLAY):
        raise CodedPermissionError(
            "share does not allow playback", code="share_capability_required"
        )
    return shared_review_audio_path(row, ws, str(row["review_version_id"]))


def resolve_share_audio_redirect(token: str) -> str | None:
    """Ensure object storage upload (lazy) and return a presigned URL when available."""
    from podcast_mcp.services.media import (
        presigned_review_audio_url,
        review_version_awaits_upload,
    )

    row, ws = open_share_workspace(token, to_read=True)
    if not has_capability(row.get("capabilities"), CAP_PLAY):
        raise CodedPermissionError(
            "share does not allow playback", code="share_capability_required"
        )
    if not keeps_pinned_mix(row):
        return None
    with operation(project_ref(ws.project)):
        vid = str(row["review_version_id"])
        try:
            if review_version_awaits_upload(ws.project, vid):
                ws = ProjectWorkspace.open(ws.path)
                upload_review_version_to_object_store(ws, vid)
        except Exception:
            log.warning(
                "Lazy object storage upload failed for review version %s",
                vid,
                exc_info=True,
            )
        return presigned_review_audio_url(
            ws.project,
            vid,
            expires_at=row.get("expires_at"),
        )
