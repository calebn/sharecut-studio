"""One service-layer authorization and Activity authority for delegated sharing (#7096).

GUI, CLI, and MCP all evaluate delegated sharing permissions through
``authorize_delegated_sharing`` instead of maintaining separate adapter refusals.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, cast

from podcast_mcp.config.runtime import is_loopback_host
from podcast_mcp.models.actor import (
    Actor,
    Guest,
    HostAgent,
    HostPerson,
    System,
    author_of,
    peek_actor,
)
from podcast_mcp.services.app import GuiLaunchResult, ProjectWorkspace, ensure_viewer
from podcast_mcp.services.collaboration.delegated_sharing_store import (
    DelegatedSharingActivityWire,
    DelegatedSharingGrant,
    DelegatedSharingGrantWire,
    PriorGrantState,
    open_delegated_sharing_store,
)
from podcast_mcp.util.coded_error import CodedKeyError, CodedPermissionError, CodedValueError

DelegatedSharingAction = Literal[
    "create_review_share",
    "pause_review_share",
    "revoke_share",
    "restore_share",
    "create_record_room",
    "replace_record_invite",
    "revoke_record_room",
    "launch_network_viewer",
]
DelegatedSharingVerdict = Literal["allow", "hold", "refuse"]
DelegatedSharingSurface = Literal["gui", "cli", "mcp", "internal"]

DEFAULT_SCOPED_APPROVAL_TTL_HOURS = 24
_ALLOWED_ACTIVITY_DETAIL_KEYS = frozenset(
    {
        "already_running",
        "approval_action",
        "approval_actor_slug",
        "approval_scope",
        "code",
        "expires_at",
        "has_live_keys",
        "host",
        "kind",
        "ok",
        "paused",
        "port",
        "prior_grant_state",
        "restored",
        "reused_existing_room",
        "revoked",
        "role",
        "session_id",
        "share_id",
        "tls",
    }
)
_VALID_ACTIONS: frozenset[str] = frozenset(
    {
        "create_review_share",
        "pause_review_share",
        "revoke_share",
        "restore_share",
        "create_record_room",
        "replace_record_invite",
        "revoke_record_room",
        "launch_network_viewer",
    }
)

_HOST_APPROVAL_CAUSATION: ContextVar[str | None] = ContextVar(
    "delegated_sharing_host_approval_causation", default=None
)


@contextmanager
def host_approved_replay(causation_id: str) -> Iterator[None]:
    """Mark a held-command replay as explicitly approved by the host."""
    token = _HOST_APPROVAL_CAUSATION.set(causation_id)
    try:
        yield
    finally:
        _HOST_APPROVAL_CAUSATION.reset(token)


def current_host_approval_causation() -> str | None:
    return _HOST_APPROVAL_CAUSATION.get()


@dataclass(frozen=True)
class DelegatedSharingDecision:
    action: DelegatedSharingAction
    verdict: DelegatedSharingVerdict
    code: str
    reason: str
    actor_kind: str
    actor_author: str | None
    scope_key: str
    grant_id: str | None = None
    prior_grant_state: PriorGrantState | None = None


def normalize_bind_host(host: str) -> str:
    text = host.strip()
    if text.startswith("[") and text.endswith("]"):
        text = text[1:-1]
    return text.lower()


def launch_scope_key(host: str, port: int | None = None) -> str:
    norm = normalize_bind_host(host)
    if port is None:
        return f"host:{norm}"
    return f"host:{norm}:{int(port)}"


def launch_scope_keys(host: str, port: int | None = None) -> tuple[str, ...]:
    norm = normalize_bind_host(host)
    if port is None:
        return (f"host:{norm}",)
    return (f"host:{norm}:{int(port)}", f"host:{norm}")


def _actor_identity(actor: Actor | None) -> tuple[str, str | None]:
    match actor:
        case HostPerson() | None:
            return "host_person", None
        case HostAgent():
            return "host_agent", author_of(actor)
        case Guest():
            return "guest", actor.display_name or author_of(actor)
        case System():
            return "system", actor.author


def _require_host_person(actor: Actor | None, operation: str) -> HostPerson | None:
    resolved = peek_actor() if actor is None else actor
    if isinstance(resolved, (HostAgent, Guest)):
        raise CodedPermissionError(
            f"Only the host may {operation}; {author_of(resolved)} is not permitted.",
            code="actor_not_permitted",
        )
    if isinstance(resolved, HostPerson):
        return resolved
    return None


def _reject_guest(actor: Actor | None, operation: str) -> None:
    resolved = peek_actor() if actor is None else actor
    if isinstance(resolved, Guest):
        raise CodedPermissionError(
            f"Guests may not {operation}.",
            code="actor_not_permitted",
        )


def _validate_action(action: str) -> DelegatedSharingAction:
    if action not in _VALID_ACTIONS:
        raise CodedValueError(
            f"unknown delegated sharing action: {action!r}",
            code="delegated_sharing_action_invalid",
        )
    return cast(DelegatedSharingAction, action)


def _safe_details(
    details: Mapping[str, str | int | bool | None] | None,
) -> Mapping[str, str | int | bool | None]:
    if not details:
        return {}
    return {
        key: value
        for key, value in details.items()
        if key in _ALLOWED_ACTIVITY_DETAIL_KEYS
        and (value is None or isinstance(value, str | int | bool))
    }


def _open_project_quiet(project_path: str | Path | None) -> ProjectWorkspace | None:
    if project_path is None:
        return None
    try:
        return ProjectWorkspace.open(project_path, adopt=False)
    except (FileNotFoundError, OSError, CodedValueError):
        return None


def _authorize_network_viewer_agent(
    project_path: str | Path | None,
    actor: HostAgent,
    *,
    actor_kind: str,
    actor_author: str | None,
    scope_key: str,
    host: str | None,
    port: int | None,
    now: datetime | None,
) -> DelegatedSharingDecision:
    target_host = "127.0.0.1" if host is None else host
    if is_loopback_host(target_host):
        return DelegatedSharingDecision(
            action="launch_network_viewer",
            verdict="allow",
            code="allowed_loopback",
            reason="Loopback viewer launch is allowed for the host's assistant.",
            actor_kind=actor_kind,
            actor_author=actor_author,
            scope_key=scope_key,
        )
    if project_path is None:
        return DelegatedSharingDecision(
            action="launch_network_viewer",
            verdict="refuse",
            code="actor_not_permitted",
            reason=(
                "Opening Studio on a network interface from an assistant requires "
                "--project so the host can review and approve it in Studio."
            ),
            actor_kind=actor_kind,
            actor_author=actor_author,
            scope_key=scope_key,
        )
    ws = _open_project_quiet(project_path)
    if ws is None:
        return DelegatedSharingDecision(
            action="launch_network_viewer",
            verdict="refuse",
            code="project_not_found",
            reason=f"Project not found: {project_path}",
            actor_kind=actor_kind,
            actor_author=actor_author,
            scope_key=scope_key,
        )
    store = open_delegated_sharing_store(ws.project, create=False)
    lookup = (
        store.lookup_matching(
            action="launch_network_viewer",
            scope_keys=launch_scope_keys(target_host, port),
            actor_slug=actor.slug,
            now=now,
        )
        if store is not None
        else None
    )
    if lookup is not None and lookup.grant is not None:
        return DelegatedSharingDecision(
            action="launch_network_viewer",
            verdict="allow",
            code="allowed_scoped_approval",
            reason="Matched an active scoped host approval.",
            actor_kind=actor_kind,
            actor_author=actor_author,
            scope_key=lookup.grant.scope_key,
            grant_id=lookup.grant.grant_id,
        )
    prior_state = None if lookup is None else lookup.prior_state
    if ws.project.meta.agent_review == "off":
        return DelegatedSharingDecision(
            action="launch_network_viewer",
            verdict="allow",
            code="allowed_agent_review_off",
            reason="Project agent_review is off.",
            actor_kind=actor_kind,
            actor_author=actor_author,
            scope_key=scope_key,
            prior_grant_state=prior_state,
        )
    if prior_state == "expired":
        hold_reason = (
            "The prior scoped host approval for this network listener expired; "
            "approve in ShareCut Studio's Review Queue to resume."
        )
    elif prior_state == "revoked":
        hold_reason = (
            "The prior scoped host approval for this network listener was revoked; "
            "approve in ShareCut Studio's Review Queue to resume."
        )
    else:
        hold_reason = (
            "Waiting for the host to approve opening Studio on this network interface "
            "in ShareCut Studio's Review Queue."
        )
    return DelegatedSharingDecision(
        action="launch_network_viewer",
        verdict="hold",
        code="pending_host_approval",
        reason=hold_reason,
        actor_kind=actor_kind,
        actor_author=actor_author,
        scope_key=scope_key,
        prior_grant_state=prior_state,
    )


def authorize_delegated_sharing(
    project_path: str | Path | None,
    action: DelegatedSharingAction,
    *,
    actor: Actor | None = None,
    host: str | None = None,
    port: int | None = None,
    now: datetime | None = None,
) -> DelegatedSharingDecision:
    """Evaluate one host authorization decision shared by GUI, CLI, and MCP."""
    validated_action = _validate_action(action)
    resolved_actor = peek_actor() if actor is None else actor
    actor_kind, actor_author = _actor_identity(resolved_actor)
    scope_key = (
        launch_scope_key(host or "127.0.0.1", port)
        if validated_action == "launch_network_viewer"
        else "project"
    )

    if isinstance(resolved_actor, Guest):
        return DelegatedSharingDecision(
            action=validated_action,
            verdict="refuse",
            code="actor_not_permitted",
            reason="Only the host or a host-authorized assistant may perform delegated sharing.",
            actor_kind=actor_kind,
            actor_author=actor_author,
            scope_key=scope_key,
        )

    if not isinstance(resolved_actor, HostAgent):
        return DelegatedSharingDecision(
            action=validated_action,
            verdict="allow",
            code="allowed_host",
            reason="Host person is permitted.",
            actor_kind=actor_kind,
            actor_author=actor_author,
            scope_key=scope_key,
        )

    if validated_action == "launch_network_viewer":
        return _authorize_network_viewer_agent(
            project_path,
            resolved_actor,
            actor_kind=actor_kind,
            actor_author=actor_author,
            scope_key=scope_key,
            host=host,
            port=port,
            now=now,
        )

    ws = _open_project_quiet(project_path)
    grant_id: str | None = None
    if ws is not None:
        store = open_delegated_sharing_store(ws.project, create=False)
        if store is not None:
            lookup = store.lookup_matching(
                action=validated_action,
                scope_keys=("project",),
                actor_slug=resolved_actor.slug,
                now=now,
            )
            if lookup.grant is not None:
                grant_id = lookup.grant.grant_id
    return DelegatedSharingDecision(
        action=validated_action,
        verdict="allow",
        code="allowed_scoped_approval" if grant_id is not None else "allowed_delegated_share",
        reason="Delegated share operation is allowed for the host's assistant.",
        actor_kind=actor_kind,
        actor_author=actor_author,
        scope_key=scope_key,
        grant_id=grant_id,
    )


def require_delegated_sharing_allowed(
    project_path: str | Path | None,
    action: DelegatedSharingAction,
    *,
    actor: Actor | None = None,
    host: str | None = None,
    port: int | None = None,
    now: datetime | None = None,
) -> DelegatedSharingDecision:
    decision = authorize_delegated_sharing(
        project_path,
        action,
        actor=actor,
        host=host,
        port=port,
        now=now,
    )
    if decision.verdict == "refuse":
        raise CodedPermissionError(decision.reason, code=decision.code)
    return decision


_SUPPRESS_NESTED_ACTIVITY: ContextVar[bool] = ContextVar(
    "delegated_sharing_suppress_nested_activity", default=False
)


@contextmanager
def suppress_nested_sharing_activity() -> Iterator[None]:
    """Suppress redundant inner Activity rows while an outer composite share action logs once."""
    token = _SUPPRESS_NESTED_ACTIVITY.set(True)
    try:
        yield
    finally:
        _SUPPRESS_NESTED_ACTIVITY.reset(token)


def record_delegated_sharing_activity(
    ws: ProjectWorkspace,
    *,
    action: str,
    surface: DelegatedSharingSurface = "internal",
    outcome: str = "applied",
    scope_key: str = "project",
    grant_id: str | None = None,
    actor: Actor | None = None,
    details: Mapping[str, str | int | bool | None] | None = None,
    now: datetime | None = None,
) -> DelegatedSharingActivityWire | None:
    if _SUPPRESS_NESTED_ACTIVITY.get():
        return None
    resolved_actor = peek_actor() if actor is None else actor
    actor_kind, actor_author = _actor_identity(resolved_actor)
    store = open_delegated_sharing_store(ws.project, create=True)
    if store is None:
        return None
    row = store.append_activity(
        action=action,
        surface=surface,
        actor_kind=actor_kind,
        actor_author=actor_author,
        outcome=outcome,
        scope_key=scope_key,
        grant_id=grant_id,
        details=_safe_details(details),
        now=now,
    )
    return row.to_wire()


def grant_delegated_sharing_approval(
    project_path: str | Path,
    *,
    action: DelegatedSharingAction,
    scope_key: str,
    actor_slug: str | None = None,
    expires_at: str | None = None,
    causation_id: str | None = None,
    surface: DelegatedSharingSurface = "gui",
    actor: Actor | None = None,
    now: datetime | None = None,
    allow_host_replay: bool = False,
) -> DelegatedSharingGrantWire:
    validated_action = _validate_action(action)
    if not scope_key.strip():
        raise CodedValueError("scope_key must not be empty", code="delegated_sharing_scope_invalid")
    if not allow_host_replay:
        _require_host_person(actor, "grant a delegated sharing approval")
    ws = ProjectWorkspace.open(project_path)
    store = open_delegated_sharing_store(ws.project, create=True)
    assert store is not None
    grant: DelegatedSharingGrant = store.grant(
        action=validated_action,
        scope_key=scope_key.strip(),
        actor_slug=actor_slug,
        granted_by="host",
        expires_at=expires_at,
        causation_id=causation_id,
        now=now,
    )
    record_delegated_sharing_activity(
        ws,
        action="grant_sharing_approval",
        surface=surface,
        outcome="applied",
        scope_key=grant.scope_key,
        grant_id=grant.grant_id,
        actor=HostPerson("studio", "host-gui") if allow_host_replay else actor,
        details={
            "approval_action": grant.action,
            "approval_scope": grant.scope_key,
            "approval_actor_slug": grant.actor_slug,
            "expires_at": grant.expires_at,
        },
        now=now,
    )
    return grant.to_wire(now=now)


def revoke_delegated_sharing_approval(
    project_path: str | Path,
    grant_id: str,
    *,
    surface: DelegatedSharingSurface = "gui",
    actor: Actor | None = None,
    now: datetime | None = None,
) -> DelegatedSharingGrantWire:
    _require_host_person(actor, "revoke a delegated sharing approval")
    ws = ProjectWorkspace.open(project_path)
    store = open_delegated_sharing_store(ws.project, create=True)
    assert store is not None
    revoked = store.revoke(grant_id, revoked_by="host", now=now)
    if revoked is None:
        raise CodedKeyError(
            f"delegated sharing approval not found: {grant_id}",
            code="sharing_approval_not_found",
        )
    record_delegated_sharing_activity(
        ws,
        action="revoke_sharing_approval",
        surface=surface,
        outcome="applied",
        scope_key=revoked.scope_key,
        grant_id=revoked.grant_id,
        actor=actor,
        details={
            "approval_action": revoked.action,
            "approval_scope": revoked.scope_key,
            "approval_actor_slug": revoked.actor_slug,
        },
        now=now,
    )
    return revoked.to_wire(now=now)


def list_delegated_sharing_approvals(
    project_path: str | Path,
    *,
    action: DelegatedSharingAction | None = None,
    include_inactive: bool = False,
    actor: Actor | None = None,
    now: datetime | None = None,
) -> list[DelegatedSharingGrantWire]:
    _reject_guest(actor, "read delegated sharing approvals")
    if action is not None:
        _validate_action(action)
    ws = ProjectWorkspace.open(project_path, adopt=False)
    store = open_delegated_sharing_store(ws.project, create=False)
    if store is None:
        return []
    return [
        grant.to_wire(now=now)
        for grant in store.list_grants(action=action, include_inactive=include_inactive, now=now)
    ]


def list_delegated_sharing_activity(
    project_path: str | Path,
    *,
    limit: int = 100,
    actor: Actor | None = None,
) -> list[DelegatedSharingActivityWire]:
    _reject_guest(actor, "read delegated sharing activity")
    ws = ProjectWorkspace.open(project_path, adopt=False)
    store = open_delegated_sharing_store(ws.project, create=False)
    if store is None:
        return []
    return [row.to_wire() for row in store.list_activity(limit=limit)]


def default_scoped_approval_expiry(*, now: datetime | None = None) -> str:
    base = datetime.now(UTC) if now is None else now
    if base.tzinfo is None:
        base = base.replace(tzinfo=UTC)
    return (
        (base + timedelta(hours=DEFAULT_SCOPED_APPROVAL_TTL_HOURS))
        .isoformat()
        .replace("+00:00", "Z")
    )


def _client_id_for_surface(surface: DelegatedSharingSurface, actor: Actor | None) -> str:
    if actor is not None and getattr(actor, "client_id", None):
        return str(actor.client_id)
    return f"{surface}:host"


def _launch_result_from_payload(payload: Mapping[str, Any]) -> GuiLaunchResult:
    return GuiLaunchResult(
        ok=bool(payload.get("ok", False)),
        url=str(payload.get("url") or ""),
        host=str(payload.get("host") or ""),
        port=int(payload.get("port") or 0),
        project_path=str(payload.get("project_path") or ""),
        already_running=bool(payload.get("already_running", False)),
        opened_browser=bool(payload.get("opened_browser", False)),
        pid=None if payload.get("pid") is None else int(payload["pid"]),
        static_built=bool(payload.get("static_built", True)),
        error=None if payload.get("error") is None else str(payload["error"]),
        hint=None if payload.get("hint") is None else str(payload["hint"]),
        tls=bool(payload.get("tls", False)),
        tls_certfile=(
            None if payload.get("tls_certfile") is None else str(payload["tls_certfile"])
        ),
        tls_fingerprint_sha256=(
            None
            if payload.get("tls_fingerprint_sha256") is None
            else str(payload["tls_fingerprint_sha256"])
        ),
    )


def launch_viewer_for_sharing(
    project_path: str | Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    wait_sec: float = 8.0,
    tls: bool = False,
    surface: DelegatedSharingSurface = "internal",
    now: datetime | None = None,
) -> GuiLaunchResult:
    """Shared GUI/CLI/MCP viewer launch obeying the single delegated-sharing policy."""
    actor = peek_actor()
    decision = authorize_delegated_sharing(
        project_path,
        "launch_network_viewer",
        actor=actor,
        host=host,
        port=port,
        now=now,
    )
    if decision.verdict == "refuse":
        ws = _open_project_quiet(project_path)
        if ws is not None:
            record_delegated_sharing_activity(
                ws,
                action="launch_network_viewer",
                surface=surface,
                outcome="refused",
                scope_key=decision.scope_key,
                actor=actor,
                details={
                    "host": normalize_bind_host(host),
                    "port": port,
                    "tls": tls,
                    "code": decision.code,
                },
                now=now,
            )
        raise CodedPermissionError(decision.reason, code=decision.code)

    if is_loopback_host(host):
        return ensure_viewer(
            project_path,
            host=host,
            port=port,
            open_browser=open_browser,
            wait_sec=wait_sec,
            tls=tls,
        )

    if isinstance(actor, HostAgent):
        from podcast_mcp.services.document_sync import submit_host_command_result

        payload: dict[str, Any] = {
            "host": host,
            "port": port,
            "open_browser": open_browser,
            "tls": tls,
        }
        result_map = submit_host_command_result(
            project_path,
            "OpenNetworkViewer",
            payload,
            client_id=_client_id_for_surface(surface, actor),
        )
        return _launch_result_from_payload(result_map)

    result = ensure_viewer(
        project_path,
        host=host,
        port=port,
        open_browser=open_browser,
        wait_sec=wait_sec,
        tls=tls,
    )
    ws = _open_project_quiet(project_path)
    if ws is not None:
        record_delegated_sharing_activity(
            ws,
            action="launch_network_viewer",
            surface=surface,
            outcome="applied" if result.ok else "failed",
            scope_key=decision.scope_key,
            grant_id=decision.grant_id,
            actor=actor,
            details={
                "host": normalize_bind_host(host),
                "port": port,
                "tls": tls,
                "already_running": result.already_running,
                "ok": result.ok,
            },
            now=now,
        )
    return result
