"""Held writes to what review links play, reviewers' approvals and a person's recording track.

The payload is the plan the host read, so a changed plan is refused.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import asdict
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.history.session import settle_without_step
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.util.coded_error import CodedValueError


def _require_same(
    p: Mapping[str, Any], fresh: Mapping[str, Any], *, code: str, message: str
) -> None:
    if any(p[key] != value for key, value in fresh.items()):
        raise DocumentConflictError(message, code=code)


def _settle(ws: ProjectWorkspace, project: EpisodeProject) -> None:
    settle_without_step(project)
    ws.save()


def _mutate_without_second_submit(
    ws: ProjectWorkspace,
    label: str,
    fn: Callable[[EpisodeProject], object],
    *,
    operation: str,
    params: dict[str, Any],
) -> object:
    return ws.mutate(f"before {label}", f"after {label}", fn, operation=operation, params=params)


def assign_record_track(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.services.record import RecordSessionService, RecordTrackService

    with ws.transaction() as project:
        if RecordSessionService.active_session_id(project, bypass_cache=True) != p["session_id"]:
            raise DocumentConflictError(
                "The open record room changed after this was asked for.",
                code="record_room_changed",
            )
        service = RecordTrackService(ws, p["session_id"])
        plan = service.plan(p["participant_id"], p["track"])
        _require_same(
            p,
            asdict(plan),
            code="track_assignment_changed",
            message="Who records where changed after this was asked for.",
        )
        result = service.assign(
            p["participant_id"], p["track"], write=_mutate_without_second_submit
        )
        if not plan.staged:
            _settle(ws, ws.project)
        return result


def set_active_review_version(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.services.collaboration import ReviewService

    with ws.transaction() as project:
        _require_same(
            p,
            ReviewService.version_plan(project, p["version_id"]),
            code="review_version_changed",
            message="The review versions changed after this was asked for.",
        )
        ReviewService.choose_version(project, p["version_id"])
        _settle(ws, project)
        return {"active_version_id": p["version_id"]}


def clear_review_approval(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.services.collaboration import LiveApprovalService

    with ws.transaction() as project:
        try:
            cleared = LiveApprovalService.clear_pinned(ws, p["approvals"])
        except CodedValueError as exc:
            raise DocumentConflictError.wrapping(exc, code=exc.code) from exc
        _settle(ws, project)
        return {"cleared": cleared}


def open_network_viewer(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    from podcast_mcp.models.actor import HostAgent, peek_actor
    from podcast_mcp.services.app import ensure_viewer
    from podcast_mcp.services.collaboration import (
        authorize_delegated_sharing,
        current_host_approval_causation,
        default_scoped_approval_expiry,
        grant_delegated_sharing_approval,
        launch_scope_key,
        normalize_bind_host,
        record_delegated_sharing_activity,
    )

    host = str(p["host"])
    port = int(p["port"])
    open_browser = bool(p.get("open_browser", False))
    tls = bool(p.get("tls", False))
    result = ensure_viewer(ws.path, host=host, port=port, open_browser=open_browser, tls=tls)
    # Already running without a link still counts: the approved network viewer is up.
    if not result.ok and not result.already_running:
        raise DocumentConflictError(
            result.error or f"Could not open Studio on {host}:{port}.",
            code="network_viewer_launch_failed",
        )
    actor = peek_actor()
    causation = current_host_approval_causation()
    grant_id: str | None = None
    if causation is not None and isinstance(actor, HostAgent):
        granted = grant_delegated_sharing_approval(
            ws.path,
            action="launch_network_viewer",
            scope_key=launch_scope_key(host, port),
            actor_slug=actor.slug,
            expires_at=default_scoped_approval_expiry(),
            causation_id=causation,
            surface="gui",
            allow_host_replay=True,
        )
        grant_id = granted["grant_id"]
    elif isinstance(actor, HostAgent):
        decision = authorize_delegated_sharing(
            ws.path,
            "launch_network_viewer",
            actor=actor,
            host=host,
            port=port,
        )
        grant_id = decision.grant_id
    with ws.transaction() as project:
        _settle(ws, project)
    record_delegated_sharing_activity(
        ws,
        action="launch_network_viewer",
        surface="gui" if causation is not None else "internal",
        outcome="applied",
        scope_key=launch_scope_key(host, port),
        grant_id=grant_id,
        actor=actor,
        details={
            "host": normalize_bind_host(host),
            "port": port,
            "tls": tls,
            "already_running": result.already_running,
            "ok": result.ok,
        },
    )
    payload: dict[str, Any] = asdict(result)
    # Never persist a live owner session_token in the sync.db command journal.
    for key in ("url", "network_url"):
        raw_url = payload.get(key)
        if isinstance(raw_url, str) and raw_url:
            parts = urlsplit(raw_url)
            filtered = [
                (k, v)
                for k, v in parse_qsl(parts.query, keep_blank_values=True)
                if k != "session_token"
            ]
            payload[key] = urlunsplit(
                (parts.scheme, parts.netloc, parts.path, urlencode(filtered), "")
            )
    if grant_id is not None:
        payload["grant_id"] = grant_id
    return payload
