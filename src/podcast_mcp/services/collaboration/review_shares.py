"""Review share tokens (project sidecar JSON + host sqlite uniqueness registry).

Public ``/r/{token}`` IDs are coolname slugs. Uniqueness across **active** and
**cooldown** pools is enforced by ``share_registry`` (see docs/share-tokens.md).
The token is a live credential, so only the host registry stores it: sidecar
rows are keyed by the share's random ``id`` and the host's share list joins the
token back from the registry.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from filelock import Timeout

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import HostAgent, author_of, peek_actor
from podcast_mcp.services.collaboration.share_capabilities import (
    CAP_MCP,
    CAP_VIDEO,
    RECORD_ROLE_PRESETS,
    RECORD_ROLE_RECOVERY,
    has_capability,
    is_live_record_role,
    is_recovery_record_role,
    normalize_capabilities,
    record_capabilities_for_role,
)
from podcast_mcp.services.collaboration.share_registry import (
    RECORD_REVIEW_VERSION_SENTINEL,
    SHARE_KIND_REVIEW,
    SHARE_KINDS,
    SHARE_TOKEN_IS_GLOBALLY_UNIQUE,
    ShareRegistryProtocol,
    claim_with_mint_retry,
    get_share_registry,
    parse_iso,
    share_is_usable,
)
from podcast_mcp.services.collaboration.share_results import ShareRegistryRow
from podcast_mcp.services.collaboration.share_rows import (
    ShareSidecarCorruptError,
    read_rows,
    save_rows,
    sidecar_lock,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.datetime_utils import now_iso as _now_iso
from podcast_mcp.util.mcp_profiles import DEFAULT_MCP_PROFILE, normalize_mcp_profile

_SHARES_NAME = "shares.json"
log = logging.getLogger(__name__)


def shares_path(project: EpisodeProject) -> Path:
    return shares_path_for_workspace(project.workspace_path())


def shares_path_for_workspace(workspace: Path) -> Path:
    from podcast_mcp.services.collaboration.review_versions import REVIEW_ARTIFACTS_RELDIR

    return workspace / REVIEW_ARTIFACTS_RELDIR / _SHARES_NAME


def _active_share_id(token: str) -> str | None:
    row = get_share_registry().get_active(token)
    return str(row["id"]) if row is not None and row.get("id") else None


def validate_expires_at(expires_at: str | None) -> None:
    if expires_at is not None and parse_iso(expires_at) is None:
        raise CodedValueError(
            f"expires_at must be ISO 8601, got {expires_at!r}. Pass an ISO 8601 time such as 2026-12-31T00:00:00Z.",
            code="expires_at_invalid",
        )


@dataclass(frozen=True)
class RecordShareTarget:
    """Live or recovery recording-room target when creating a ``record`` share link."""

    role: str | None = None
    session_id: str | None = None
    participant_id: str | None = None


DEFAULT_RECORD_SHARE_TARGET = RecordShareTarget()


def _validate_record_share_args(
    *,
    review_version_id: str,
    record: RecordShareTarget,
    ga: str,
    require_sign_in: bool,
    capabilities: list[str] | None = None,
) -> tuple[str, str | None, list[str]]:
    if review_version_id != RECORD_REVIEW_VERSION_SENTINEL:
        raise CodedValueError(
            "record shares must use an empty review_version_id. Leave review_version_id empty.",
            code="invalid_record_request",
        )
    record_role = str(record.role or "").strip().lower()
    if record_role not in RECORD_ROLE_PRESETS:
        raise CodedValueError(
            "record shares require role guest, producer, or recovery.",
            code="invalid_record_request",
        )
    if not record.session_id:
        raise CodedValueError(
            "record shares require session_id. Pass the recording session id.",
            code="invalid_record_request",
        )
    participant_id = record.participant_id
    if record_role == RECORD_ROLE_RECOVERY:
        pid = str(participant_id or "").strip()
        if not pid:
            raise CodedValueError(
                "recovery shares require participant_id. Pass the recorded participant id.",
                code="invalid_record_request",
            )
        participant_id = pid
    elif participant_id is not None:
        raise CodedValueError(
            "live record shares do not bind participant_id.",
            code="invalid_record_request",
        )
    if ga != "link" or require_sign_in:
        raise CodedValueError(
            "record links do not support restricted access yet. Share it with anyone who has the link.",
            code="invalid_record_request",
        )
    with_video = bool(capabilities and CAP_VIDEO in capabilities)
    return (
        record_role,
        participant_id,
        record_capabilities_for_role(record_role, with_video=with_video),
    )


def _claim_and_save_share(project: EpisodeProject, template: dict[str, Any]) -> ShareRegistryRow:
    if isinstance(actor := peek_actor(), HostAgent):
        template = {**template, "minted_by": author_of(actor)}
    reg = get_share_registry()
    row = cast(ShareRegistryRow, claim_with_mint_retry(template, registry=reg))
    token = str(row["token"])
    try:
        path = shares_path(project)
        with sidecar_lock(path):
            rows = read_rows(path)
            rows.append(dict(row))
            save_rows(path, rows)
    except Exception:
        # Release without the slug cooldown - flaky disk must not burn coolnames.
        reg.release_claim(token)
        raise
    return row


def create_review_share(
    project: EpisodeProject,
    *,
    review_version_id: str,
    capabilities: list[str] | None = None,
    expires_at: str | None = None,
    general_access: str = "link",
    require_sign_in: bool = False,
    follow_latest: bool = False,
    mcp_profile: str | None = None,
) -> ShareRegistryRow:
    """Create and persist a review share row (optionally scoped by *mcp_profile*)."""
    from podcast_mcp.services.collaboration.review_versions import get_version
    from podcast_mcp.services.share_auth import normalize_general_access

    profile_norm = normalize_mcp_profile(mcp_profile)
    validate_expires_at(expires_at)
    ga = normalize_general_access(general_access)
    get_version(project, review_version_id)
    caps_out = normalize_capabilities(capabilities)
    if profile_norm != DEFAULT_MCP_PROFILE and not has_capability(caps_out, CAP_MCP):
        raise CodedValueError(
            "mcp_profile requires --with-mcp / mcp capability.",
            code="share_capability_required",
        )
    stored_profile = (
        profile_norm
        if (has_capability(caps_out, CAP_MCP) or profile_norm != DEFAULT_MCP_PROFILE)
        else None
    )
    created = _now_iso()
    template: dict[str, Any] = {
        "id": uuid.uuid4().hex[:12],
        "project_workspace": str(Path(project.workspace_dir).resolve()),
        "review_version_id": review_version_id,
        "created_at": created,
        "last_used_at": created,
        "expires_at": expires_at,
        "capabilities": caps_out,
        "general_access": ga,
        "require_sign_in": bool(require_sign_in),
        "revoked": False,
        "kind": SHARE_KIND_REVIEW,
        "role": None,
        "session_id": None,
        "follow_latest": bool(follow_latest),
    }
    if stored_profile is not None:
        template["mcp_profile"] = stored_profile
    return _claim_and_save_share(project, template)


def create_listen_share(
    project: EpisodeProject,
    *,
    review_version_id: str,
    capabilities: list[str] | None = None,
    expires_at: str | None = None,
    general_access: str = "link",
    require_sign_in: bool = False,
) -> ShareRegistryRow:
    """Create a tracked Deliver Listen link (``deliver_listen=True``)."""
    from podcast_mcp.services.collaboration.review_versions import get_version
    from podcast_mcp.services.share_auth import normalize_general_access

    assert SHARE_TOKEN_IS_GLOBALLY_UNIQUE
    validate_expires_at(expires_at)
    ga = normalize_general_access(general_access)
    get_version(project, review_version_id)
    caps_out = normalize_capabilities(capabilities)
    created = _now_iso()
    template: dict[str, Any] = {
        "id": uuid.uuid4().hex[:12],
        "project_workspace": str(Path(project.workspace_dir).resolve()),
        "review_version_id": review_version_id,
        "created_at": created,
        "last_used_at": created,
        "expires_at": expires_at,
        "capabilities": caps_out,
        "general_access": ga,
        "require_sign_in": bool(require_sign_in),
        "revoked": False,
        "kind": SHARE_KIND_REVIEW,
        "role": None,
        "session_id": None,
        "follow_latest": False,
        "deliver_listen": True,
    }
    return _claim_and_save_share(project, template)


def create_share(
    project: EpisodeProject,
    *,
    review_version_id: str,
    capabilities: list[str] | None = None,
    expires_at: str | None = None,
    general_access: str = "link",
    require_sign_in: bool = False,
    kind: str = SHARE_KIND_REVIEW,
    record: RecordShareTarget = DEFAULT_RECORD_SHARE_TARGET,
    follow_latest: bool = False,
) -> ShareRegistryRow:
    from podcast_mcp.services.share_auth import normalize_general_access

    assert SHARE_TOKEN_IS_GLOBALLY_UNIQUE  # documented contract
    if kind not in SHARE_KINDS:
        raise CodedValueError(
            f"unknown share kind {kind!r}. Use a supported share kind.", code="share_kind_invalid"
        )
    if kind == SHARE_KIND_REVIEW:
        if record.participant_id is not None:
            raise CodedValueError(
                "review shares do not accept participant_id.", code="invalid_record_request"
            )
        return create_review_share(
            project,
            review_version_id=review_version_id,
            capabilities=capabilities,
            expires_at=expires_at,
            general_access=general_access,
            require_sign_in=require_sign_in,
            follow_latest=follow_latest,
        )
    validate_expires_at(expires_at)
    ga = normalize_general_access(general_access)
    record_role, pid, caps_out = _validate_record_share_args(
        review_version_id=review_version_id,
        record=record,
        ga=ga,
        require_sign_in=require_sign_in,
        capabilities=capabilities,
    )
    created = _now_iso()
    # Mint + claim with retry on reservation races; UNIQUE before sidecar write.
    template: dict[str, Any] = {
        "id": uuid.uuid4().hex[:12],
        "project_workspace": str(Path(project.workspace_dir).resolve()),
        "review_version_id": review_version_id,
        "created_at": created,
        "last_used_at": created,
        "expires_at": expires_at,
        "capabilities": caps_out,
        "general_access": ga,
        "require_sign_in": bool(require_sign_in),
        "revoked": False,
        "kind": kind,
        "role": record_role,
        "session_id": record.session_id,
        "follow_latest": False,
    }
    if pid is not None:
        template["participant_id"] = pid
    return _claim_and_save_share(project, template)


def effective_review_version_id(project: EpisodeProject, row: Mapping[str, Any]) -> str:
    """The version a share serves: the active one for a follow-latest link (#1763).

    A pinned link, or a follow-latest link whose project has no live active
    version, serves the version recorded on the row.
    """
    recorded = str(row.get("review_version_id") or "")
    if not row.get("follow_latest"):
        return recorded
    versions = project.review.versions
    active = project.review.active_version_id
    if active and any(v.id == active for v in versions):
        return str(active)
    if versions:
        # Active cleared: keep serving the newest mix, never fall back to the first one.
        return str(versions[-1].id)
    return recorded


def list_shares(project: EpisodeProject) -> list[dict[str, Any]]:
    return list_shares_for_workspace(project.workspace_path())


def list_shares_for_workspace(workspace: Path) -> list[dict[str, Any]]:
    """Host view: sidecar rows plus the token and live listen/version metadata from registry."""
    active_by_id = {
        str(row["id"]): row
        for row in get_share_registry().list_active_for_workspace(str(workspace.resolve()))
    }
    rows = []
    for row in read_rows(shares_path_for_workspace(workspace)):
        row.pop("token", None)
        active = active_by_id.get(str(row.get("id") or ""))
        if active is not None:
            paused = bool(active.get("paused"))
            merged = {
                **row,
                "token": str(active["token"]),
                "review_version_id": str(active["review_version_id"]),
                "paused": paused,
            }
            if paused and active.get("paused_at"):
                merged["paused_at"] = str(active["paused_at"])
            else:
                merged.pop("paused_at", None)
            if active.get("deliver_listen"):
                merged["deliver_listen"] = True
            rows.append(merged)
        else:
            rows.append(row)
    return rows


def update_listen_sidecar_version(workspace: Path, share_id: str, version_id: str) -> None:
    """Update ``review_version_id`` and ensure ``deliver_listen=True`` on a sidecar row."""
    _rewrite_rows(
        workspace,
        lambda: [share_id],
        lambda row: {**row, "review_version_id": version_id, "deliver_listen": True},
    )


def repair_listen_registry(
    workspace: Path,
    registry: ShareRegistryProtocol,
    active_rows: Iterable[ShareRegistryRow],
    load: Callable[[], EpisodeProject],
) -> bool:
    """Restore ``deliver_listen=1`` in SQLite when sidecar carries it on a Viewer mastered row.

    ``load`` reads the project, only for a row that lost its mark: every edit runs this."""
    from podcast_mcp.services.collaboration.review_versions import get_version
    from podcast_mcp.services.collaboration.share_capabilities import CAP_PLAY, CAP_VIEW

    sidecar_tracked = {
        str(row["id"])
        for row in read_rows(shares_path_for_workspace(workspace))
        if row.get("id") and row.get("deliver_listen") and not row.get("revoked")
    }
    if not sidecar_tracked:
        return False
    changed = False
    viewer_caps = frozenset({CAP_VIEW, CAP_PLAY})
    project: EpisodeProject | None = None
    for reg_row in active_rows:
        sid = reg_row.get("id")
        if (
            not sid
            or str(sid) not in sidecar_tracked
            or reg_row.get("deliver_listen")
            or reg_row.get("kind") != SHARE_KIND_REVIEW
            or reg_row.get("role") is not None
            or not set(reg_row.get("capabilities") or ()) <= viewer_caps
        ):
            continue
        project = project or load()
        try:
            ver = get_version(project, str(reg_row["review_version_id"]))
        except (KeyError, CodedValueError):
            continue
        if ver.source != "mastered":
            continue
        if registry.mark_deliver_listen(
            str(reg_row["token"]), project_workspace=str(workspace.resolve())
        ):
            changed = True
    return changed


def repair_listen_sidecar(workspace: Path, active_rows: Iterable[ShareRegistryRow]) -> None:
    """Heal ``shares.json`` for active ``deliver_listen`` registry rows after crashes/old writes."""
    tracked = [row for row in active_rows if row.get("deliver_listen") and row.get("id")]
    if not tracked:
        return
    path = shares_path_for_workspace(workspace)
    with sidecar_lock(path):
        rows = read_rows(path)
        by_id = {str(r.get("id") or ""): i for i, r in enumerate(rows)}
        changed = False
        for reg_row in tracked:
            sid = str(reg_row["id"])
            idx = by_id.get(sid)
            if idx is None:
                rows.append(
                    {
                        "id": sid,
                        "review_version_id": reg_row["review_version_id"],
                        "created_at": reg_row["created_at"],
                        "last_used_at": reg_row["last_used_at"],
                        "expires_at": reg_row["expires_at"],
                        "capabilities": list(reg_row.get("capabilities") or []),
                        "general_access": "link",
                        "require_sign_in": False,
                        "revoked": False,
                        "kind": SHARE_KIND_REVIEW,
                        "role": None,
                        "session_id": None,
                        "follow_latest": False,
                        "deliver_listen": True,
                        **{k: reg_row[k] for k in ("minted_by",) if k in reg_row},
                    }
                )
                by_id[sid] = len(rows) - 1
                changed = True
            else:
                current = rows[idx]
                updates: dict[str, Any] = {}
                if not current.get("deliver_listen"):
                    updates["deliver_listen"] = True
                if current.get("revoked"):
                    updates["revoked"] = False
                if current.get("review_version_id") != reg_row["review_version_id"]:
                    updates["review_version_id"] = reg_row["review_version_id"]
                if updates:
                    rows[idx] = {**current, **updates}
                    changed = True
        if changed:
            save_rows(path, rows)


def sidecar_share(workspace: Path, share_id: str) -> Mapping[str, Any] | None:
    """The sidecar row for one share id (no token)."""
    for row in read_rows(shares_path_for_workspace(workspace)):
        if row.get("id") == share_id:
            row.pop("token", None)
            return row
    return None


def registry_only_shares(workspace: Path) -> list[ShareRegistryRow]:
    """Active registry rows of one workspace that ``shares.json`` has no row for.

    A mint that stopped between its registry claim and its sidecar write leaves one, and so
    does a sidecar row lost since. The link still opens, but no host listing shows it, so
    only :func:`end_registry_only_share` ends it.
    """
    known = {str(row.get("id") or "") for row in read_rows(shares_path_for_workspace(workspace))}
    return [
        row
        for row in get_share_registry().list_active_for_workspace(str(workspace.resolve()))
        if str(row.get("id") or "") not in known
    ]


def end_registry_only_share(workspace: Path, token: str) -> bool:
    """End a link that only the registry holds; False when it is gone or has a sidecar row now."""
    registry = get_share_registry()
    path = shares_path_for_workspace(workspace)
    with sidecar_lock(path):
        row = registry.get_active(token)
        if row is None:
            return False
        share_id = str(row.get("id") or "")
        if any(str(r.get("id") or "") == share_id for r in read_rows(path)):
            return False
        registry.demote_to_cooldown(token, reason="revoked")
    return True


def list_room_shares(
    project: EpisodeProject, session_id: str, *, include_recovery: bool = False
) -> list[dict[str, Any]]:
    """Return sidecar rows for a record room (live-room shares by default)."""
    sid = str(session_id or "")
    if not sid:
        return []
    return [
        row
        for row in list_shares(project)
        if str(row.get("session_id") or "") == sid
        and (include_recovery or is_live_record_role(row.get("role")))
    ]


def list_recovery_shares(
    project: EpisodeProject,
    session_id: str | None = None,
    *,
    participant_id: str | None = None,
) -> list[dict[str, Any]]:
    """Return scoped record recovery share rows (any revoked state)."""
    sid = str(session_id or "") if session_id is not None else None
    pid = str(participant_id or "") if participant_id is not None else None
    return [
        row
        for row in list_shares(project)
        if is_recovery_record_role(row.get("role"))
        and (sid is None or str(row.get("session_id") or "") == sid)
        and (pid is None or str(row.get("participant_id") or "") == pid)
    ]


def list_usable_shares(project: EpisodeProject) -> list[dict[str, Any]]:
    """Shares that guests may still use (not revoked or past a host-chosen expiry)."""
    return [row for row in list_shares(project) if share_is_usable(row)]


def usable_share_tokens(project: EpisodeProject) -> frozenset[str]:
    return frozenset(str(row["token"]) for row in list_usable_shares(project) if row.get("token"))


def revoke_share(project: EpisodeProject, token: str) -> bool:
    return revoke_share_for_workspace(project.workspace_path(), token)


def revoke_share_for_workspace(workspace: Path, token: str) -> bool:
    share_id = _active_share_id(token)
    if share_id is None:
        return False
    path = shares_path_for_workspace(workspace)
    with sidecar_lock(path):
        rows = read_rows(path)
        found = False
        for row in rows:
            if row.get("id") == share_id:
                if not row.get("revoked"):
                    row["revoked_at"] = _now_iso()
                row["revoked"] = True
                found = True
        if found:
            save_rows(path, rows)
            # Demote under the sidecar lock: a restore settling at the same time then sees
            # either the live link or the ended one, never a sidecar that disagrees with it.
            get_share_registry().demote_to_cooldown(token, reason="revoked")
    return found


def mark_shares_pending(
    workspace: Path,
    restorable_until: Mapping[str, str],
    *,
    revoked_at: str,
    still_pending: Callable[[], Collection[str]],
    room_not_restorable: int = 0,
) -> None:
    """Flag sidecar rows (by share id) revoked but restorable; only ids ``still_pending`` names.

    ``room_not_restorable`` (a count, never tokens) is stored on each row so a retried End
    still reports the room's links that Undo cannot bring back (#2329); 0 keeps any stored count.

    ``still_pending`` runs under the sidecar lock, so a finalize that settled a row first
    cannot have its marker written back.
    """
    _rewrite_rows(
        workspace,
        lambda: [i for i in still_pending() if i in restorable_until],
        lambda row: {
            **row,
            "revoked": True,
            "revoked_at": row.get("revoked_at") or revoked_at,
            "restorable_until": restorable_until[str(row["id"])],
            **({"room_not_restorable": room_not_restorable} if room_not_restorable > 0 else {}),
        },
    )


def settle_shares_pending(workspace: Path, share_ids: Iterable[str], *, restored: bool) -> None:
    """Close the pending marker on sidecar rows (by share id).

    A restore settles only rows the registry still holds active, so a final revoke that won the
    race keeps the sidecar saying revoked.
    """
    ids = list(share_ids)
    key = str(workspace.resolve())

    def settle(row: dict[str, Any]) -> Mapping[str, Any]:
        kept = {
            k: v for k, v in row.items() if k not in ("restorable_until", "room_not_restorable")
        }
        if not restored:
            return {**kept, "revoked": True}
        return {**{k: v for k, v in kept.items() if k != "revoked_at"}, "revoked": False}

    def select() -> Collection[str]:
        if not restored:
            return ids
        active = {str(r["id"]) for r in get_share_registry().list_active_for_workspace(key)}
        return [share_id for share_id in ids if share_id in active]

    _rewrite_rows(workspace, select, settle)


def share_holds_media(row: Mapping[str, Any]) -> bool:
    """True while a link still needs its review media: live, or revoked but restorable."""
    return not row.get("revoked") or bool(row.get("restorable_until"))


def _rewrite_rows(
    workspace: Path,
    select_ids: Callable[[], Collection[str]],
    change: Callable[[dict[str, Any]], Mapping[str, Any]],
) -> None:
    path = shares_path_for_workspace(workspace)
    with sidecar_lock(path):
        ids = set(select_ids())
        rows = read_rows(path)
        updated = [dict(change(row)) if str(row.get("id")) in ids else row for row in rows]
        if updated != rows:
            save_rows(path, updated)


def drop_share(project: EpisodeProject, token: str) -> bool:
    """Remove a sidecar row and release the registry claim (no cooldown)."""
    share_id = _active_share_id(token)
    path = shares_path(project)
    found = False
    if share_id is not None:
        try:
            with sidecar_lock(path):
                rows = read_rows(path)
                kept = [row for row in rows if row.get("id") != share_id]
                found = len(kept) != len(rows)
                if found:
                    save_rows(path, kept)
        except (Timeout, OSError, ShareSidecarCorruptError):
            # The link must stop working either way; its row stays behind, without a token.
            log.warning("could not remove the saved row of a dropped share")
    released = get_share_registry().release_claim(token)
    return found or released


def update_sidecar_share_pause(
    workspace: Path,
    share_id: str,
    *,
    paused: bool,
    paused_at: str | None,
) -> None:
    """Mirror pause state onto ``shares.json`` under the cross-process sidecar lock."""
    if not share_id:
        return
    path = shares_path_for_workspace(workspace)
    with sidecar_lock(path):
        rows = read_rows(path)
        changed = False
        for row in rows:
            if str(row.get("id") or "") == share_id:
                if paused:
                    row["paused"] = True
                    if paused_at is not None:
                        row["paused_at"] = paused_at
                    else:
                        row.pop("paused_at", None)
                else:
                    row.pop("paused", None)
                    row.pop("paused_at", None)
                changed = True
        if changed:
            save_rows(path, rows)


def touch_share_last_used(project: EpisodeProject, token: str) -> str | None:
    """Persist last_used_at on sidecar + registry when throttle allows."""
    return touch_share_last_used_for_workspace(project.workspace_path(), token)


def touch_share_last_used_for_workspace(workspace: Path, token: str) -> str | None:
    ts = get_share_registry().touch_last_used(token)
    if ts is None:
        return None
    share_id = _active_share_id(token)
    path = shares_path_for_workspace(workspace)
    with sidecar_lock(path):
        rows = read_rows(path)
        changed = False
        for row in rows:
            if share_id is not None and row.get("id") == share_id:
                row["last_used_at"] = ts
                changed = True
        if changed:
            save_rows(path, rows)
    return ts


def resolve_share(token: str, *, registry_path: Path | None = None) -> ShareRegistryRow | None:
    """Resolve token via the host sqlite share registry (active pool only)."""
    try:
        return get_share_registry(registry_path).get_active(token)
    except Exception:
        log.debug("Share registry lookup failed", exc_info=True)
        return None


def register_share_globally(row: Mapping[str, Any], *, registry_path: Path | None = None) -> None:
    """Upsert an active registry row (or demote when revoked); create_share claims new shares."""
    reg = get_share_registry(registry_path)
    token = str(row.get("token") or "")
    if not token:
        return
    if row.get("revoked"):
        reg.demote_to_cooldown(token, reason="revoked")
        return
    existing = reg.get_active(token)
    if existing is None:
        if not reg.is_reserved(token):
            reg.claim_active(row)
        return
    reg.upsert_active_metadata(row)


def revoke_prior_record_rooms(
    session_id: str,
    list_rooms: Callable[[str], Sequence[str]],
    revoke_room: Callable[[str], bool],
) -> tuple[list[str], bool]:
    """Revoke every earlier record room for *session_id* and return ``(stale, unverified)``."""
    attempted: Sequence[str] = []
    listed = False
    try:
        attempted = list_rooms(session_id)
        listed = True
    except Exception:
        log.exception("failed to list previous record rooms")
    ended: set[str] = set()
    for prior in attempted:
        try:
            if revoke_room(prior):
                ended.add(prior)
        except Exception:
            log.exception("failed to revoke previous record room %s", prior)
    try:
        return list(list_rooms(session_id)), False
    except Exception:
        log.exception("failed to verify previous record rooms")
        # A room whose every live link was revoked is gone even unverified (#2329).
        return [prior for prior in attempted if prior not in ended], not listed
