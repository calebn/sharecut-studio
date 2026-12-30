"""Resolve a share token to its episode and check what the link allows."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from filelock import Timeout

from podcast_mcp.project.io import EPISODE_PROJECT_FILENAME, adopt_retired_entry_file
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import share_pause as _sp
from podcast_mcp.services.collaboration.frozen_view import (
    frozen_review_unavailable,
    frozen_snapshot_for,
    is_pinned_frozen,
    refuse_if_frozen,
)
from podcast_mcp.services.collaboration.review_shares import (
    effective_review_version_id,
    resolve_share,
    share_holds_media,
    sidecar_share,
    touch_share_last_used_for_workspace,
)
from podcast_mcp.services.collaboration.review_versions import get_version
from podcast_mcp.services.collaboration.share_capabilities import (
    has_capability,
    share_author,
    share_log_id,
)
from podcast_mcp.services.collaboration.share_registry import (
    SHARE_KIND_RECORD,
    SHARE_KIND_REVIEW,
    get_share_registry,
    share_hard_expired,
)
from podcast_mcp.services.collaboration.share_rows import ShareSidecarCorruptError
from podcast_mcp.services.document_sync import (
    document_command_types_for_caps,
    edit_commands_allowed,
)
from podcast_mcp.util.coded_error import (
    CodedFileNotFoundError,
    CodedKeyError,
    CodedPermissionError,
    CodedValueError,
)
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation

log = logging.getLogger("podcast_mcp.services.collaboration.share")


_REFUSED_ADOPTIONS: set[Path] = set()


_REFUSED_VERSIONS: set[tuple[str, str]] = set()


def _missing_version_refusal(
    row: Mapping[str, Any], version_id: str
) -> CodedKeyError | CodedValueError:
    """The refusal for a link whose review version is gone; the link itself stays as it is.

    It opens again once the version is back. A guest page asks many times, so the host's log
    gets one warning each time a workspace's version goes missing and debug lines after that.
    """
    seen = _refusal_key(row, version_id)
    level = logging.DEBUG if seen in _REFUSED_VERSIONS else logging.WARNING
    _REFUSED_VERSIONS.add(seen)
    log.log(level, "Refusing share: review version %s missing from %s", version_id, seen[0])
    if is_pinned_frozen(row):
        return frozen_review_unavailable()
    return CodedKeyError(f"review version not found: {version_id}", code="review_version_not_found")


def _version_resolved(row: Mapping[str, Any], *version_ids: str) -> None:
    """A version that is back warns again the next time it goes missing (#3984)."""
    for version_id in version_ids:
        _REFUSED_VERSIONS.discard(_refusal_key(row, version_id))


def _refusal_key(row: Mapping[str, Any], version_id: str) -> tuple[str, str]:
    return str(row.get("project_workspace") or ""), version_id


def _row_kind(row: Mapping[str, Any]) -> str:
    """A row's kind; a legacy row with none is a review link, as the registry reads it."""
    return str(row.get("kind") or SHARE_KIND_REVIEW)


def _active_share_registry_row(token: str, kind: str | None) -> Mapping[str, Any]:
    row = resolve_share(token)
    if row is None or row.get("revoked"):
        raise CodedKeyError("invalid or revoked share token", code="share_not_found")
    row_kind = str(row.get("kind") or SHARE_KIND_REVIEW)
    if kind is not None and row_kind != kind:
        raise CodedKeyError("invalid or revoked share token", code="share_not_found")
    if share_hard_expired(row):
        get_share_registry().demote_to_cooldown(token, reason="expired")
        raise CodedKeyError("invalid or revoked share token", code="share_not_found")
    return row


@contextmanager
def admitted_share_workspace(
    token: str, *, kind: str = SHARE_KIND_REVIEW
) -> Iterator[WorkspaceRef]:
    """Keep a share's registry target stable through synchronous workspace access."""
    initial = _active_share_registry_row(token, kind)
    with operation(Path(initial["project_workspace"])) as workspace:
        current = _active_share_registry_row(token, kind)
        if Path(current["project_workspace"]).resolve() != workspace.path:
            raise CodedFileNotFoundError(
                "episode project missing for share", code="project_not_found"
            )
        yield workspace


def lookup_share(token: str, *, kind: str | None = None) -> Mapping[str, Any]:
    """Resolve a usable active share; demote it once expired; touch last_used.

    When *kind* is set, a mismatch raises the same KeyError as a missing token
    so prefix↔kind checks leak nothing.
    """
    reg = get_share_registry()
    row = dict(_active_share_registry_row(token, kind))
    candidate = _share_entry_file(row)
    if candidate.is_file():
        resolved_workspace = candidate.resolve().parent
        try:
            side = sidecar_share(resolved_workspace, str(row.get("id") or ""))
        except Exception:
            if _row_kind(row) != SHARE_KIND_RECORD:
                raise  # Who may open a review link is in the sidecar; fail closed.
            log.debug("share sidecar read failed for %s", share_log_id(row), exc_info=True)
            side = None
        if side is not None and share_holds_media(side):
            # Sidecar: access, sign-in and pending revoke policy. Registry: token and pause.
            side = {k: v for k, v in side.items() if k not in ("paused", "paused_at")}
            row = {**side, **row, "token": token, "revoked": False}
        # Last: a list that cannot be saved must not lose who may open the link.
        try:
            touch_share_last_used_for_workspace(resolved_workspace, token)
        except Exception as exc:
            if (
                isinstance(exc, (Timeout, ShareSidecarCorruptError))
                and _row_kind(row) != SHARE_KIND_RECORD
            ):
                raise  # Who may open a review link is in the sidecar, which is busy or corrupt.
            log.debug("share last_used touch failed for %s", share_log_id(row), exc_info=True)
            reg.touch_last_used(token)
    else:
        reg.touch_last_used(token)
    row.setdefault("general_access", "link")
    row.setdefault("require_sign_in", False)
    return row


def _share_entry_file(row: Mapping[str, Any]) -> Path:
    """The entry file of a share row's workspace, adopting a retired name.

    The workspace comes from the trusted registry row, so a share created before the
    rename keeps working for a project the host has not reopened yet. A guest never sees
    the rename failure: the entry then reads as missing.
    """
    workspace = Path(str(row.get("project_workspace") or ""))
    try:
        return adopt_retired_entry_file(workspace)
    except (ValueError, RuntimeError, OSError) as exc:
        if workspace not in _REFUSED_ADOPTIONS:
            _REFUSED_ADOPTIONS.add(workspace)
            log.warning("Cannot adopt the entry file in %r", str(workspace), exc_info=exc)
        return workspace / EPISODE_PROJECT_FILENAME


def workspace_from_share_row(
    row: Mapping[str, Any], *, author: str | None = None, to_read: bool = False
) -> ProjectWorkspace:
    candidate = _share_entry_file(row)
    if not candidate.is_file():
        raise CodedFileNotFoundError("episode project missing for share", code="project_not_found")
    opened = ProjectWorkspace.open_to_read if to_read else ProjectWorkspace.open
    return opened(candidate, share_author=author)


def share_episode_name(row: Mapping[str, Any]) -> str:
    try:
        return str(workspace_from_share_row(row).project.meta.name or "")
    except Exception:
        log.debug(
            "Could not read share episode name (kind=%s)",
            row.get("kind") or "unknown",
            exc_info=True,
        )
        return ""


def open_share_workspace(
    token: str, *, kind: str = SHARE_KIND_REVIEW, to_read: bool = False
) -> tuple[Mapping[str, Any], ProjectWorkspace]:
    """Open the episode for a share token.

    Defaults to ``kind="review"`` so review-only helpers (audio, DAW, comments,
    MCP, proxies) never accept a record token. Record callers pass
    ``kind=SHARE_KIND_RECORD``; the empty review-version sentinel skips the
    mix-version check. ``to_read`` is for a request that changes nothing: see
    ``ProjectWorkspace.open_to_read``.
    """
    return open_resolved_share_workspace(lookup_share(token, kind=kind), to_read=to_read)


def open_resolved_share_workspace(
    row: Mapping[str, Any], *, to_read: bool = False
) -> tuple[Mapping[str, Any], ProjectWorkspace]:
    """Open the episode and resolve the review version of a row from ``lookup_share``."""
    ws = workspace_from_share_row(row, author=share_author(row), to_read=to_read)
    recorded = vid = str(row.get("review_version_id") or "")
    if vid and row.get("follow_latest"):
        # A follow-latest link serves the active version unless paused (#1763, #5990).
        vid = effective_review_version_id(ws.project, row)
        row = _sp.apply_paused_version_to_row({**row, "review_version_id": vid}, ws)
        vid = str(row.get("review_version_id") or "")
    if vid:
        try:
            get_version(ws.project, vid)
        except KeyError:
            raise _missing_version_refusal(row, vid) from None
        # A follow-latest link is refused under its recorded version, so forget that too.
        _version_resolved(row, vid, recorded)
    frozen_snapshot_for(row, ws)
    return row, ws


def require_share_cap(
    token: str, cap: str, *, kind: str = SHARE_KIND_REVIEW, to_read: bool = False
) -> tuple[Mapping[str, Any], ProjectWorkspace]:
    """Lookup share workspace and require *cap* (raises PermissionError)."""
    row, ws = open_share_workspace(token, kind=kind, to_read=to_read)
    if not has_capability(row.get("capabilities"), cap):
        raise CodedPermissionError(f"share does not allow {cap}", code="share_capability_required")
    return row, ws


def require_share_edit(token: str) -> tuple[Mapping[str, Any], ProjectWorkspace]:
    """Open the workspace for a review link that allows the ``edit`` command set."""
    row = lookup_share(token, kind=SHARE_KIND_REVIEW)
    if not edit_commands_allowed(row.get("capabilities")):
        raise CodedPermissionError("share does not allow edit", code="share_capability_required")
    _sp.refuse_if_paused(row, "Editing")
    opened = open_resolved_share_workspace(row)
    refuse_if_frozen(opened[0], opened[1], "Editing")
    return opened


def require_share_command(
    token: str, command_type: str
) -> tuple[Mapping[str, Any], ProjectWorkspace]:
    """Lookup share workspace and require the gate to allow *command_type*.

    For guest reads that exist to author one command (a snap tick before a range
    selection, a boundary preview before a retime): whoever may run the command
    may read what it needs, and nobody else.
    """
    row, ws = open_share_workspace(token)
    if command_type not in document_command_types_for_caps(row.get("capabilities")):
        raise CodedPermissionError(
            f"share does not allow {command_type}", code="share_capability_required"
        )
    return row, ws


def share_allows_mcp(token: str) -> bool:
    row = lookup_share(token, kind=SHARE_KIND_REVIEW)
    return has_capability(row.get("capabilities"), "mcp")
