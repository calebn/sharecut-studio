"""Live and pinned-version episode approval state stored in ``artifacts/session/sync.db``.

Each review link (unpinned live or pinned non-Deliver-Listen) has at most one
active approval row keyed by its opaque ``share_id`` (never by raw share token).
Approvals never mutate ``EpisodeProject`` or the undo history stack; instead,
live approvals record the server's ``edit_head_id``, content-stable
``audio_basis`` digest, and compact per-track/source basis metadata so edits to
heard audio flip status to ``changed_since_approved`` with human-readable
source-term ``changed_bands`` without blocking the host, while comments, show
notes, chapters, track label renames, project copies, touches, and moves leave
approval intact. Pinned review links approve their published ``ReviewMixVersion``
digest independently of subsequent live draft edits.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.config.defaults import EffectiveConfig, load_defaults
from podcast_mcp.engines.audio_basis import audio_basis
from podcast_mcp.engines.audio_basis_diff import (
    ChangedBand,
    capture_audio_basis_snapshot,
    diff_audio_basis,
)
from podcast_mcp.models import EpisodeProject, ReviewMixVersion
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.live_approval_store import (
    ReviewApprovalStore,
    StoredApprovalRow,
    approval_changed,
    open_approval_store,
)
from podcast_mcp.services.collaboration.review_shares import (
    SHARE_KIND_REVIEW,
    effective_review_version_id,
    list_usable_shares,
)
from podcast_mcp.services.collaboration.review_versions import get_version
from podcast_mcp.services.collaboration.share_access import (
    admitted_share_workspace,
    lookup_share,
    workspace_from_share_row,
)
from podcast_mcp.services.collaboration.share_capabilities import (
    ReviewRole,
    review_role_for_capabilities,
    share_id_of,
)
from podcast_mcp.services.collaboration.share_pause import is_share_paused, refuse_if_paused
from podcast_mcp.services.collaboration.share_results import GuestLiveApprovalResult
from podcast_mcp.services.session_sync import get_hub, guest_display_name
from podcast_mcp.util.coded_error import (
    CodedKeyError,
    CodedPermissionError,
    CodedValueError,
    UnknownShareError,
)
from podcast_mcp.util.workspace_admission import WorkspaceRef

ApprovalStatus = Literal["none", "approved", "changed_since_approved"]


class LiveApprovalItem(TypedDict):
    share_id: str
    reviewer_label: str
    reviewer_role: str
    status: Literal["approved", "changed_since_approved"]
    approved_edit_head_id: str
    approved_at: str
    pinned: bool
    version_id: str | None
    version_label: str | None
    changed_bands: list[ChangedBand]


class HostLiveApprovalResult(TypedDict):
    status: ApprovalStatus
    current_edit_head_id: str
    approved_count: int
    changed_count: int
    changed_bands: list[ChangedBand]
    approvals: list[LiveApprovalItem]


class HostLiveApprovalClearResult(HostLiveApprovalResult):
    cleared: int


REVIEW_APPROVAL_CHANGED_EVENT = "ReviewApprovalChanged"

_APPROVE_ROLES = frozenset({ReviewRole.COMMENTER, ReviewRole.EDITOR})
_PINNED_VERSION_PREFIX = "version:"
_store_for = open_approval_store
__all__ = [
    "REVIEW_APPROVAL_CHANGED_EVENT",
    "ApprovalStatus",
    "ChangedBand",
    "GuestLiveApprovalResult",
    "HostLiveApprovalClearResult",
    "HostLiveApprovalResult",
    "LiveApprovalItem",
    "LiveApprovalService",
    "ReviewApprovalStore",
    "StoredApprovalRow",
    "episode_audio_digest",
]


def episode_audio_digest(
    project: EpisodeProject, *, defaults: EffectiveConfig | None = None
) -> str:
    """Content-stable ``audio_basis`` digest across copies, touches, and workspace moves.

    Includes heard audio, gains/mutes, FX, envelopes, fades, bleed settings, and
    ``IgnoredWordRegions`` while excluding comments, replies, transcript text,
    chapters, show notes, track label renames, render revisions, and file stamps.
    """
    cfg = defaults if defaults is not None else load_defaults()
    return audio_basis(project, defaults=cfg)


def _pinned_version_digest(version: ReviewMixVersion) -> str:
    token = version.sha256 or version.edit_head_id or version.created_at
    return f"{_PINNED_VERSION_PREFIX}{version.id}:{token}"


def _resolve_pinned_version(project: EpisodeProject, row: Mapping[str, Any]) -> ReviewMixVersion:
    vid = effective_review_version_id(project, row)
    try:
        return get_version(project, vid)
    except (CodedKeyError, ValueError) as exc:
        raise CodedValueError(
            "This version's published timeline isn't available right now. Ask the host to republish.",
            code="frozen_review_view_unavailable",
        ) from exc


def _parse_basis_json(raw: str | None) -> Mapping[str, Any] | None:
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    return parsed if isinstance(parsed, Mapping) else None


def _row_status(
    row: StoredApprovalRow, expected_digest: str
) -> Literal["approved", "changed_since_approved"]:
    if row.approved_audio_digest == expected_digest:
        return "approved"
    return "changed_since_approved"


def _pinned_changed_band(summary: str) -> list[ChangedBand]:
    return [
        {
            "track_id": "",
            "track_label": "Version",
            "kind": "audio",
            "source_id": None,
            "source": None,
            "source_intervals": [],
            "summary": summary,
        }
    ]


def _changed_bands_for_live_row(
    row: StoredApprovalRow,
    project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
    current_digest: str,
) -> list[ChangedBand]:
    if row.approved_audio_digest == current_digest:
        return []
    return diff_audio_basis(
        _parse_basis_json(row.approved_basis_json),
        project,
        defaults=defaults,
        approved_digest=row.approved_audio_digest,
        current_digest=current_digest,
    )


def _dedupe_bands(groups: Sequence[Sequence[ChangedBand]]) -> list[ChangedBand]:
    out: list[ChangedBand] = []
    seen: set[tuple[Any, ...]] = set()
    for bands in groups:
        for band in bands:
            key = (
                band["track_id"],
                band["kind"],
                band["source_id"],
                band["source"],
                tuple((iv[0], iv[1]) for iv in band["source_intervals"]),
                band["summary"],
            )
            if key in seen:
                continue
            seen.add(key)
            out.append(band)
    return out


def _evaluate_row(
    row: StoredApprovalRow,
    share_row: Mapping[str, Any],
    project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
    live_digest: str,
) -> LiveApprovalItem:
    is_pinned = not bool(share_row.get("follow_latest"))
    if is_pinned:
        meta = _parse_basis_json(row.approved_basis_json) or {}
        try:
            ver = _resolve_pinned_version(project, share_row)
            expected = _pinned_version_digest(ver)
            status = _row_status(row, expected)
            bands = (
                []
                if status == "approved"
                else _pinned_changed_band(f"Published version changed to {ver.label}")
            )
            version_id: str | None = ver.id
            version_label: str | None = ver.label
        except CodedValueError:
            status = "changed_since_approved"
            version_id = str(meta.get("pinned_version_id") or "") or None
            version_label = str(meta.get("pinned_version_label") or "") or None
            bands = _pinned_changed_band("Published version is unavailable")
        return {
            "share_id": row.share_id,
            "reviewer_label": row.reviewer_label,
            "reviewer_role": row.reviewer_role,
            "status": status,
            "approved_edit_head_id": row.approved_edit_head_id,
            "approved_at": row.approved_at,
            "pinned": True,
            "version_id": version_id,
            "version_label": version_label,
            "changed_bands": bands,
        }

    status = _row_status(row, live_digest)
    bands = (
        []
        if status == "approved"
        else _changed_bands_for_live_row(
            row, project, defaults=defaults, current_digest=live_digest
        )
    )
    return {
        "share_id": row.share_id,
        "reviewer_label": row.reviewer_label,
        "reviewer_role": row.reviewer_role,
        "status": status,
        "approved_edit_head_id": row.approved_edit_head_id,
        "approved_at": row.approved_at,
        "pinned": False,
        "version_id": None,
        "version_label": None,
        "changed_bands": bands,
    }


@contextmanager
def _open_review_share(
    token: str, *, require_write: bool
) -> Iterator[tuple[Mapping[str, object], ProjectWorkspace, ReviewRole, str, WorkspaceRef]]:
    """Validate review approval authz and fence the workspace against moves."""
    try:
        with admitted_share_workspace(token, kind=SHARE_KIND_REVIEW) as admitted:
            row = lookup_share(token, kind=SHARE_KIND_REVIEW)
            caps = row.get("capabilities")
            role = review_role_for_capabilities(
                list(caps) if isinstance(caps, (list, tuple)) else None
            )
            if row.get("deliver_listen") or role is None:
                raise CodedPermissionError(
                    "Live approval is available only on review links.",
                    code="live_approval_unavailable",
                )
            if require_write and role not in _APPROVE_ROLES:
                raise CodedPermissionError(
                    "Only Commenter and Editor review links can approve an episode.",
                    code="share_capability_required",
                )
            share_id = share_id_of(row)
            ws = workspace_from_share_row(row, to_read=not require_write)
            yield row, ws, role, share_id, admitted
    except KeyError as exc:
        raise UnknownShareError("invalid or revoked share token", code="share_not_found") from exc


def _publish_approval_changed(ws: ProjectWorkspace, *, at: str) -> None:
    session_key = str(ws.project.workspace_path().resolve())
    get_hub().publish(
        session_key,
        {
            "type": REVIEW_APPROVAL_CHANGED_EVENT,
            "at": at,
        },
    )


def _usable_review_shares(project: EpisodeProject) -> Mapping[str, Mapping[str, Any]]:
    """Return active, token-backed, non-Deliver-Listen review shares keyed by share ID."""
    return {
        str(r["id"]): r
        for r in list_usable_shares(project)
        if r.get("id") and r.get("token") and not r.get("deliver_listen")
    }


def _guest_status_for_share(
    row: Mapping[str, Any],
    ws: ProjectWorkspace,
    *,
    role: ReviewRole,
    share_id: str,
    workspace_ref: WorkspaceRef | None = None,
) -> GuestLiveApprovalResult:
    project = ws.project
    current_head = project.history.edit_head_id()
    is_pinned = not bool(row.get("follow_latest"))
    ver = _resolve_pinned_version(project, row) if is_pinned else None
    version_id = ver.id if ver is not None else None
    version_label = ver.label if ver is not None else None
    can_approve = role in _APPROVE_ROLES
    store = _store_for(project, create=False, workspace_ref=workspace_ref)

    def _empty(
        *,
        status: ApprovalStatus = "none",
        row_can_approve: bool = can_approve,
        label: str | None = None,
        approved_head: str | None = None,
        approved_at: str | None = None,
        bands: list[ChangedBand] | None = None,
    ) -> GuestLiveApprovalResult:
        return {
            "status": status,
            "can_approve": row_can_approve,
            "reviewer_role": role.value,
            "reviewer_label": label,
            "approved_edit_head_id": approved_head,
            "approved_at": approved_at,
            "current_edit_head_id": current_head,
            "pinned": is_pinned,
            "version_id": version_id,
            "version_label": version_label,
            "changed_bands": [] if bands is None else bands,
        }

    if not can_approve:
        active_rows = store.list_active() if store is not None else []
        usable = _usable_review_shares(project) if active_rows else {}
        matching = [
            r
            for r in active_rows
            if (peer := usable.get(r.share_id)) is not None
            and (not bool(peer.get("follow_latest"))) == is_pinned
            and (not is_pinned or effective_review_version_id(project, peer) == version_id)
        ]
        if not matching:
            return _empty(row_can_approve=False)
        defaults = ws.effective_config()
        expected_digest = (
            _pinned_version_digest(ver)
            if ver is not None
            else episode_audio_digest(project, defaults=defaults)
        )
        evaluated = [
            _evaluate_row(
                r, usable[r.share_id], project, defaults=defaults, live_digest=expected_digest
            )
            for r in matching
        ]
        latest = matching[0]
        agg: ApprovalStatus = (
            "changed_since_approved"
            if any(item["status"] == "changed_since_approved" for item in evaluated)
            else "approved"
        )
        return _empty(
            status=agg,
            row_can_approve=False,
            approved_head=latest.approved_edit_head_id,
            approved_at=latest.approved_at,
            bands=_dedupe_bands([item["changed_bands"] for item in evaluated]),
        )

    stored = store.get(share_id) if store is not None else None
    if stored is None or stored.revoked_at is not None:
        return _empty()
    defaults = ws.effective_config()
    expected_digest = (
        _pinned_version_digest(ver)
        if ver is not None
        else episode_audio_digest(project, defaults=defaults)
    )
    evaluated_self = _evaluate_row(
        stored, row, project, defaults=defaults, live_digest=expected_digest
    )
    return _empty(
        status=evaluated_self["status"],
        label=stored.reviewer_label,
        approved_head=stored.approved_edit_head_id,
        approved_at=stored.approved_at,
        bands=evaluated_self["changed_bands"],
    )


def _as_paused(row: Mapping[str, Any], status: GuestLiveApprovalResult) -> GuestLiveApprovalResult:
    """*status* without where the show was edited since, for a guest who is not to see it."""
    if not is_share_paused(row):
        return status
    return {**status, "can_approve": False, "changed_bands": []}


class LiveApprovalService:
    """Host and guest operations for live and pinned-version episode approvals."""

    @staticmethod
    def audio_digest(project: EpisodeProject, *, defaults: EffectiveConfig | None = None) -> str:
        return episode_audio_digest(project, defaults=defaults)

    @staticmethod
    def sync_fingerprint(
        project: EpisodeProject, *, workspace_ref: WorkspaceRef | Path | None = None
    ) -> str | None:
        """Compact read-only digest of stored approvals + usable review share IDs.

        Never creates ``sync.db``. Used by ``CrossProcessWatcher`` so open host and
        guest tabs receive ``ReviewApprovalChanged`` when a share is revoked
        (including restorable Stop sharing) or restored, or when CLI/stdio MCP clears
        an approval from another process.
        """
        store = _store_for(project, create=False, workspace_ref=workspace_ref)
        if store is None:
            return None
        stamps = store.list_all_stamps()
        if not stamps:
            return None
        usable = sorted(_usable_review_shares(project))
        payload = json.dumps({"rows": stamps, "usable": usable}, separators=(",", ":")).encode(
            "utf-8"
        )
        return hashlib.sha256(payload).hexdigest()

    @staticmethod
    def host_status(ws: ProjectWorkspace) -> HostLiveApprovalResult:
        project = ws.project
        defaults = ws.effective_config()
        current_head = project.history.edit_head_id()
        live_digest = episode_audio_digest(project, defaults=defaults)
        store = _store_for(project, create=False)
        active_rows = store.list_active() if store is not None else []
        usable = _usable_review_shares(project) if active_rows else {}
        items = [
            _evaluate_row(
                r, usable[r.share_id], project, defaults=defaults, live_digest=live_digest
            )
            for r in active_rows
            if r.share_id in usable
        ]
        approved_count = sum(1 for item in items if item["status"] == "approved")
        changed_count = sum(1 for item in items if item["status"] == "changed_since_approved")
        status: ApprovalStatus
        if not items:
            status = "none"
        elif changed_count > 0:
            status = "changed_since_approved"
        else:
            status = "approved"
        return {
            "status": status,
            "current_edit_head_id": current_head,
            "approved_count": approved_count,
            "changed_count": changed_count,
            "changed_bands": _dedupe_bands([item["changed_bands"] for item in items]),
            "approvals": items,
        }

    @staticmethod
    def host_clear(
        ws: ProjectWorkspace, *, share_id: str | None = None
    ) -> HostLiveApprovalClearResult:
        target = (share_id or "").strip() or None
        now = datetime.now(UTC).isoformat()
        store = _store_for(ws.project, create=False)
        cleared = store.revoke(share_id=target, revoked_at=now) if store is not None else 0
        if cleared > 0:
            _publish_approval_changed(ws, at=now)
        status = LiveApprovalService.host_status(ws)
        return {
            "status": status["status"],
            "current_edit_head_id": status["current_edit_head_id"],
            "approved_count": status["approved_count"],
            "changed_count": status["changed_count"],
            "changed_bands": status["changed_bands"],
            "approvals": status["approvals"],
            "cleared": cleared,
        }

    @staticmethod
    def active_approvals(ws: ProjectWorkspace, share_id: str | None = None) -> list[dict[str, str]]:
        """The rows ``host_clear`` would revoke now, as ``clear_pinned`` pins."""
        target = (share_id or "").strip() or None
        store = _store_for(ws.project, create=False)
        return [
            {"share_id": r.share_id, "approved_at": r.approved_at, "reviewer": r.reviewer_label}
            for r in (store.list_active() if store is not None else [])
            if target is None or r.share_id == target
        ]

    @staticmethod
    def clear_pinned(ws: ProjectWorkspace, pins: Sequence[Mapping[str, str]]) -> int:
        now = datetime.now(UTC).isoformat()
        store = _store_for(ws.project, create=False)
        if store is None:
            raise approval_changed()
        cleared = store.revoke_exact(pins, revoked_at=now)
        _publish_approval_changed(ws, at=now)
        return cleared

    @staticmethod
    def guest_status(token: str) -> GuestLiveApprovalResult:
        with _open_review_share(token, require_write=False) as (
            row,
            ws,
            role,
            share_id,
            admitted,
        ):
            return _as_paused(
                row,
                _guest_status_for_share(
                    row, ws, role=role, share_id=share_id, workspace_ref=admitted
                ),
            )

    @staticmethod
    def guest_status_for_view(
        row: Mapping[str, Any], ws: ProjectWorkspace
    ) -> GuestLiveApprovalResult | None:
        """Return initial guest approval state for ``GET /api/review/{token}/project``, or None."""
        caps = row.get("capabilities")
        role = review_role_for_capabilities(list(caps) if isinstance(caps, (list, tuple)) else None)
        raw_id = row.get("id")
        if (
            row.get("deliver_listen")
            or role is None
            or not isinstance(raw_id, str)
            or not raw_id.strip()
        ):
            return None
        try:
            status = _guest_status_for_share(row, ws, role=role, share_id=raw_id.strip())
            return _as_paused(row, status)
        except CodedValueError:
            return None

    @staticmethod
    def guest_approve(token: str, *, reviewer_name: str = "") -> GuestLiveApprovalResult:
        with _open_review_share(token, require_write=True) as (
            row,
            ws,
            role,
            share_id,
            admitted,
        ):
            refuse_if_paused(row, "Approving")
            project = ws.project
            defaults = ws.effective_config()
            current_head = project.history.edit_head_id()
            is_pinned = not bool(row.get("follow_latest"))
            if is_pinned:
                ver = _resolve_pinned_version(project, row)
                version_id: str | None = ver.id
                version_label: str | None = ver.label
                approved_digest = _pinned_version_digest(ver)
                approved_head = ver.edit_head_id or current_head
                basis_json = json.dumps(
                    {"pinned_version_id": ver.id, "pinned_version_label": ver.label},
                    sort_keys=True,
                    separators=(",", ":"),
                )
            else:
                version_id = None
                version_label = None
                approved_digest = episode_audio_digest(project, defaults=defaults)
                approved_head = current_head
                basis_json = json.dumps(
                    capture_audio_basis_snapshot(project, defaults=defaults),
                    sort_keys=True,
                    separators=(",", ":"),
                )
            label = guest_display_name(reviewer_name)
            now = datetime.now(UTC).isoformat()
            store = _store_for(project, create=True, workspace_ref=admitted)
            assert store is not None
            stored = store.upsert(
                share_id=share_id,
                reviewer_label=label,
                reviewer_role=role.value,
                approved_edit_head_id=approved_head,
                approved_audio_digest=approved_digest,
                approved_at=now,
                approved_basis_json=basis_json,
            )
            _publish_approval_changed(ws, at=now)
            return {
                "status": "approved",
                "can_approve": True,
                "reviewer_role": role.value,
                "reviewer_label": stored.reviewer_label,
                "approved_edit_head_id": stored.approved_edit_head_id,
                "approved_at": stored.approved_at,
                "current_edit_head_id": current_head,
                "pinned": is_pinned,
                "version_id": version_id,
                "version_label": version_label,
                "changed_bands": [],
            }

    @staticmethod
    def guest_clear(token: str) -> GuestLiveApprovalResult:
        with _open_review_share(token, require_write=True) as (
            row,
            ws,
            role,
            share_id,
            admitted,
        ):
            project = ws.project
            current_head = project.history.edit_head_id()
            is_pinned = not bool(row.get("follow_latest"))
            ver = _resolve_pinned_version(project, row) if is_pinned else None
            now = datetime.now(UTC).isoformat()
            store = _store_for(project, create=False, workspace_ref=admitted)
            cleared = store.revoke(share_id=share_id, revoked_at=now) if store is not None else 0
            if cleared > 0:
                _publish_approval_changed(ws, at=now)
            return {
                "status": "none",
                "can_approve": True,
                "reviewer_role": role.value,
                "reviewer_label": None,
                "approved_edit_head_id": None,
                "approved_at": None,
                "current_edit_head_id": current_head,
                "pinned": is_pinned,
                "version_id": ver.id if ver is not None else None,
                "version_label": ver.label if ver is not None else None,
                "changed_bands": [],
            }
