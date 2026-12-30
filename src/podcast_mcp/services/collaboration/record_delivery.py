"""Truthful keyed HTTPS recording-room invite delivery and QR generation (#7096)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NotRequired
from urllib.parse import urlparse

from typing_extensions import TypedDict

from podcast_mcp.config.runtime import is_loopback_host
from podcast_mcp.models.actor import HostAgent, peek_actor
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import share_results as _sr
from podcast_mcp.services.collaboration.assistant_link import (
    hidden_from_caller,
    require_visible_link,
)
from podcast_mcp.services.collaboration.delegated_sharing import (
    DelegatedSharingSurface,
    record_delegated_sharing_activity,
    require_delegated_sharing_allowed,
    suppress_nested_sharing_activity,
)
from podcast_mcp.services.collaboration.record_invite_keys import (
    RecordInviteKeyMaterial,
    attach_e2ee_fragment,
    is_direct_ip_origin,
    resolve_live_record_invite_keys,
)
from podcast_mcp.services.collaboration.review_shares import list_room_shares
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import (
    CAP_VIDEO,
    has_capability,
    share_id_of,
)
from podcast_mcp.services.collaboration.share_delivery import (
    LanLaunchSummary,
    ProbeFn,
    RelayCapacityReport,
    ShareDeliveryCheck,
    ShareQrResult,
    _resolve_delivery_origin,
    _unready_check,
    assess_share_delivery,
    relay_capacity_report,
)
from podcast_mcp.services.collaboration.share_expiry import kept_expires_at
from podcast_mcp.services.collaboration.share_present import present_share
from podcast_mcp.services.collaboration.share_registry import SHARE_KIND_RECORD, share_is_usable
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError
from podcast_mcp.util.qr import render_qr_svg, render_qr_terminal

KeyResolverFn = Callable[[ProjectWorkspace, str], RecordInviteKeyMaterial | None]


@dataclass(frozen=True)
class RecordInviteDeliveryRequest:
    """Parameters for delivering a keyed HTTPS recording-room invite + QR code."""

    role: str = "guest"
    public_base_url: str | None = None
    lan_host: str | None = None
    lan_port: int = 8765
    tls: bool = True
    reuse_existing: bool = True
    create_if_missing: bool = True
    with_video: bool = False
    expires_at: str | None = None
    surface: DelegatedSharingSurface = "internal"
    probe: bool = True
    verify_cafile: str | Path | None = None
    timeout_sec: float = 3.0
    key_timeout_sec: float = 5.0
    tunnel_status: _sr.TunnelStatusRecord | None = None


class RecordInviteDeliveryResult(TypedDict):
    ok: bool
    delivery_ready: bool
    has_live_keys: bool
    reused_existing_room: bool
    session_id: str | None
    role: str
    url: str | None
    code: str
    delivery: ShareDeliveryCheck
    relay_capacity: RelayCapacityReport
    share: NotRequired[_sr.PresentedShare]
    qr_text: NotRequired[str]
    qr_svg: NotRequired[str]
    lan_launch: NotRequired[LanLaunchSummary]
    error: NotRequired[str | None]
    hint: NotRequired[str | None]


def _normalize_record_role(role: str) -> str:
    cleaned = (role or "guest").strip().lower()
    if cleaned not in ("guest", "producer"):
        raise CodedValueError(
            "Record invite role must be 'guest' or 'producer'.",
            code="invalid_record_role",
        )
    return cleaned


def _unready_record_result(
    *,
    role: str,
    session_id: str | None,
    reused_existing_room: bool,
    check: ShareDeliveryCheck,
    lan_summary: LanLaunchSummary | None = None,
    share: _sr.PresentedShare | None = None,
) -> RecordInviteDeliveryResult:
    out: RecordInviteDeliveryResult = {
        "ok": False,
        "delivery_ready": False,
        "has_live_keys": False,
        "reused_existing_room": reused_existing_room,
        "session_id": session_id,
        "role": role,
        "url": None,
        "code": check["code"],
        "delivery": check,
        "relay_capacity": check["relay_capacity"],
        "error": check["message"],
        "hint": check["hint"],
    }
    if lan_summary is not None:
        out["lan_launch"] = lan_summary
    if share is not None:
        out["share"] = share
    return out


def _find_or_prepare_record_share(
    ws: ProjectWorkspace,
    *,
    role: str,
    origin: str,
    reuse_existing: bool,
    create_if_missing: bool,
    expires_at: str | None,
    with_video: bool,
) -> tuple[str | None, _sr.PresentedShare | None, bool]:
    from podcast_mcp.services.record import RecordSessionService, invalidate_record_session_cache

    service = ShareService(ws)
    if reuse_existing:
        invalidate_record_session_cache(ws.project)
        active_sid = RecordSessionService.active_session_id(ws.project)
        if active_sid:
            record_svc = RecordSessionService(ws.project, session_id=active_sid)
            matching = [
                row
                for row in list_room_shares(ws.project, active_sid)
                if row.get("kind") == SHARE_KIND_RECORD
                and str(row.get("role") or "") == role
                and share_is_usable(row)
            ]
            open_rows = [
                row for row in matching if record_svc.invite_closed(share_id_of(row)) is None
            ]
            open_row = next((row for row in open_rows if not hidden_from_caller(row)), None)
            if open_row is not None:
                return (
                    active_sid,
                    present_share(open_row, public_base_url=origin, invite_closed=False),
                    True,
                )
            if open_rows:
                # Only a person's, which an assistant is not handed: add one to the same room.
                source = open_rows[0]
                with suppress_nested_sharing_activity():
                    added = service.create_record_token(
                        role=role,
                        session_id=active_sid,
                        public_base_url=origin,
                        expires_at=kept_expires_at(source),
                        with_video=has_capability(
                            list(source.get("capabilities") or []), CAP_VIDEO
                        ),
                    )
                return active_sid, added, True
            closed_row = next((row for row in matching if row.get("token")), None)
            if closed_row is not None:
                with suppress_nested_sharing_activity():
                    replaced = service.replace_closed_record_invite(
                        str(closed_row["token"]),
                        public_base_url=origin,
                    )
                return active_sid, replaced, True

    if not create_if_missing:
        return None, None, False

    with suppress_nested_sharing_activity():
        created = service.create_record_room(
            public_base_url=origin,
            expires_at=expires_at,
            with_video=with_video,
        )
    chosen = created["producer"] if role == "producer" else created["guest"]
    return created["session_id"], chosen, False


def _lan_launch_failure(
    *,
    role: str,
    tls: bool,
    lan_summary: LanLaunchSummary,
    tls_fp: str | None,
    tunnel_status: _sr.TunnelStatusRecord | None,
) -> RecordInviteDeliveryResult:
    capacity = relay_capacity_report(tunnel_status)
    check = _unready_check(
        url=None,
        scheme="https" if tls else "http",
        is_https=tls,
        is_loopback=is_loopback_host(lan_summary["host"]),
        http_status=None,
        code="lan_viewer_launch_failed",
        message=lan_summary["error"] or "Could not start the LAN viewer.",
        hint=lan_summary["hint"],
        capacity=capacity,
        tls_fingerprint_sha256=tls_fp,
    )
    return _unready_record_result(
        role=role,
        session_id=None,
        reused_existing_room=False,
        check=check,
        lan_summary=lan_summary,
    )


def _missing_room_result(
    *,
    role: str,
    origin: str,
    lan_summary: LanLaunchSummary | None,
    tls_fp: str | None,
    tunnel_status: _sr.TunnelStatusRecord | None,
) -> RecordInviteDeliveryResult:
    capacity = relay_capacity_report(tunnel_status)
    missing = _unready_check(
        url=None,
        scheme="https",
        is_https=True,
        is_loopback=is_loopback_host(urlparse(origin).hostname or ""),
        http_status=None,
        code="record_room_not_found",
        message="No active recording room exists for this project.",
        hint="Create a recording room or allow creating one when missing.",
        capacity=capacity,
        tls_fingerprint_sha256=tls_fp,
    )
    return _unready_record_result(
        role=role,
        session_id=None,
        reused_existing_room=False,
        check=missing,
        lan_summary=lan_summary,
    )


def _host_keys_unavailable_result(
    *,
    role: str,
    session_id: str,
    reused: bool,
    origin: str,
    delivery: ShareDeliveryCheck,
    lan_summary: LanLaunchSummary | None,
    share: _sr.PresentedShare,
    tls_fp: str | None,
) -> RecordInviteDeliveryResult:
    hint = (
        f"Open this project in ShareCut Studio at {origin} on the host computer so the active "
        "hosting browser is connected to the same HTTPS Studio process serving this room."
        if is_direct_ip_origin(origin)
        else (
            "Open this project in ShareCut Studio on the host computer so the active hosting "
            "browser can attach the room's live E2EE keys without exposing private keys."
        )
    )
    no_keys = _unready_check(
        url=None,
        scheme="https",
        is_https=True,
        is_loopback=delivery["is_loopback"],
        http_status=delivery["http_status"],
        code="host_browser_keys_unavailable",
        message=(
            "Live E2EE media keys are only available while ShareCut Studio is open in the "
            "active hosting browser on this computer."
        ),
        hint=hint,
        capacity=delivery["relay_capacity"],
        tls_fingerprint_sha256=tls_fp,
    )
    return _unready_record_result(
        role=role,
        session_id=session_id,
        reused_existing_room=reused,
        check=no_keys,
        lan_summary=lan_summary,
        share=share,
    )


def _ready_record_result(
    ws: ProjectWorkspace,
    req: RecordInviteDeliveryRequest,
    *,
    role: str,
    session_id: str,
    reused: bool,
    keys: RecordInviteKeyMaterial,
    share: _sr.PresentedShare,
    delivery: ShareDeliveryCheck,
    lan_summary: LanLaunchSummary | None,
    grant_id: str | None,
) -> RecordInviteDeliveryResult:
    base_url = str(share.get("url") or "").split("#", 1)[0]
    keyed_url = attach_e2ee_fragment(base_url, keys)
    keyed_share: _sr.PresentedShare = {**share, "url": keyed_url}
    record_delegated_sharing_activity(
        ws,
        action="deliver_record_invite",
        surface=req.surface,
        outcome="applied",
        grant_id=grant_id,
        details={
            "session_id": session_id,
            "role": role,
            "kind": SHARE_KIND_RECORD,
            "reused_existing_room": reused,
            "has_live_keys": True,
            "ok": True,
        },
    )
    out: RecordInviteDeliveryResult = {
        "ok": True,
        "delivery_ready": True,
        "has_live_keys": True,
        "reused_existing_room": reused,
        "session_id": session_id,
        "role": role,
        "url": keyed_url,
        "code": "ready",
        "delivery": delivery,
        "relay_capacity": delivery["relay_capacity"],
        "share": keyed_share,
        "qr_text": render_qr_terminal(keyed_url),
        "qr_svg": render_qr_svg(keyed_url),
        "error": None,
        "hint": delivery["hint"],
    }
    if lan_summary is not None:
        out["lan_launch"] = lan_summary
    return out


def _non_https_origin_result(
    *,
    role: str,
    origin: str,
    lan_summary: LanLaunchSummary | None,
    tls_fp: str | None,
    tunnel_status: _sr.TunnelStatusRecord | None,
) -> RecordInviteDeliveryResult:
    precheck = assess_share_delivery(
        origin,
        probe=False,
        tunnel_status=tunnel_status,
        tls_fingerprint_sha256=tls_fp,
    )
    return _unready_record_result(
        role=role,
        session_id=None,
        reused_existing_room=False,
        check=precheck,
        lan_summary=lan_summary,
    )


def deliver_record_invite(
    ws: ProjectWorkspace,
    request: RecordInviteDeliveryRequest | None = None,
    *,
    probe_fn: ProbeFn | None = None,
    key_resolver: KeyResolverFn | None = None,
) -> RecordInviteDeliveryResult:
    """Deliver a verified HTTPS keyed recording-room invite + QR code across GUI, CLI, and MCP."""
    req = request or RecordInviteDeliveryRequest()
    role = _normalize_record_role(req.role)
    decision = require_delegated_sharing_allowed(ws.path, "create_record_room")
    if role == "producer" and isinstance(peek_actor(), HostAgent):
        raise CodedPermissionError(
            "Producer invites are host-only; delegated assistants may only deliver guest invites.",
            code="producer_invite_host_only",
        )

    origin, verify_cafile, tls_fp, lan_summary = _resolve_delivery_origin(
        ws,
        public_base_url=req.public_base_url,
        lan_host=req.lan_host,
        lan_port=req.lan_port,
        tls=req.tls,
        surface=req.surface,
    )
    if lan_summary is not None and not lan_summary["ok"]:
        return _lan_launch_failure(
            role=role,
            tls=req.tls,
            lan_summary=lan_summary,
            tls_fp=tls_fp,
            tunnel_status=req.tunnel_status,
        )
    if (urlparse(origin).scheme or "").lower() != "https":
        return _non_https_origin_result(
            role=role,
            origin=origin,
            lan_summary=lan_summary,
            tls_fp=tls_fp,
            tunnel_status=req.tunnel_status,
        )

    session_id, share, reused = _find_or_prepare_record_share(
        ws,
        role=role,
        origin=origin,
        reuse_existing=req.reuse_existing,
        create_if_missing=req.create_if_missing,
        expires_at=req.expires_at,
        with_video=req.with_video,
    )
    if session_id is None or share is None:
        return _missing_room_result(
            role=role,
            origin=origin,
            lan_summary=lan_summary,
            tls_fp=tls_fp,
            tunnel_status=req.tunnel_status,
        )

    # Probe ONLY the fragment-free base URL so E2EE keys never touch any network or relay request.
    base_url = str(share.get("url") or "").split("#", 1)[0]
    delivery = assess_share_delivery(
        base_url,
        probe=req.probe,
        verify_cafile=verify_cafile if verify_cafile is not None else req.verify_cafile,
        timeout_sec=req.timeout_sec,
        tunnel_status=req.tunnel_status,
        tls_fingerprint_sha256=tls_fp,
        probe_fn=probe_fn,
    )
    if not delivery["delivery_ready"]:
        return _unready_record_result(
            role=role,
            session_id=session_id,
            reused_existing_room=reused,
            check=delivery,
            lan_summary=lan_summary,
            share=share,
        )

    keys = (
        key_resolver(ws, session_id)
        if key_resolver is not None
        else resolve_live_record_invite_keys(
            ws, session_id, expected_origin=origin, timeout_sec=req.key_timeout_sec
        )
    )
    if keys is None:
        return _host_keys_unavailable_result(
            role=role,
            session_id=session_id,
            reused=reused,
            origin=origin,
            delivery=delivery,
            lan_summary=lan_summary,
            share=share,
            tls_fp=tls_fp,
        )

    return _ready_record_result(
        ws,
        req,
        role=role,
        session_id=session_id,
        reused=reused,
        keys=keys,
        share=share,
        delivery=delivery,
        lan_summary=lan_summary,
        grant_id=decision.grant_id,
    )


def record_share_qr_for_host(
    ws: ProjectWorkspace,
    row: Mapping[str, Any],
    *,
    origin: str,
    probe: bool = True,
    verify_cafile: str | Path | None = None,
    timeout_sec: float = 3.0,
    tunnel_status: _sr.TunnelStatusRecord | None = None,
    probe_fn: ProbeFn | None = None,
) -> ShareQrResult:
    """Return a keyed HTTPS QR SVG for one open live recording-room invite, or a truthful refusal."""
    from podcast_mcp.services.record import RecordSessionService

    require_delegated_sharing_allowed(ws.path, "create_record_room")
    token = str(row.get("token") or "")
    role = str(row.get("role") or "guest").strip().lower() or "guest"
    if role == "producer" and isinstance(peek_actor(), HostAgent):
        raise CodedPermissionError(
            "Producer invites are host-only; delegated assistants may only deliver guest invites.",
            code="producer_invite_host_only",
        )
    require_visible_link(row)
    session_id = str(row.get("session_id") or "").strip()
    rec_url = f"{origin}/rec/{token}"
    parsed = urlparse(rec_url)
    scheme = (parsed.scheme or "").lower() or None
    host = (parsed.hostname or "").strip().lower()
    if session_id and RecordSessionService(ws.project, session_id=session_id).invite_closed(
        share_id_of(row)
    ):
        return {
            "token": token,
            "url": None,
            "role": role,
            "svg": None,
            "delivery": _unready_check(
                url=None,
                scheme=scheme,
                is_https=scheme == "https",
                is_loopback=is_loopback_host(host) if host else False,
                http_status=None,
                code="record_invite_closed",
                message="This recording-room invite is closed and can no longer be scanned.",
                hint="Replace the closed invite to generate a new keyed link and QR code.",
                capacity=relay_capacity_report(tunnel_status),
            ),
        }

    delivery = assess_share_delivery(
        rec_url,
        probe=probe,
        verify_cafile=verify_cafile,
        timeout_sec=timeout_sec,
        tunnel_status=tunnel_status,
        probe_fn=probe_fn,
    )
    if not delivery["delivery_ready"]:
        return {
            "token": token,
            "url": None,
            "role": role,
            "svg": None,
            "delivery": delivery,
        }

    keys = (
        resolve_live_record_invite_keys(ws, session_id, expected_origin=origin)
        if session_id
        else None
    )
    if keys is None:
        return {
            "token": token,
            "url": None,
            "role": role,
            "svg": None,
            "delivery": _unready_check(
                url=None,
                scheme=scheme,
                is_https=scheme == "https",
                is_loopback=delivery["is_loopback"],
                http_status=delivery["http_status"],
                code="host_browser_keys_unavailable",
                message=(
                    "Live E2EE media keys are only available while ShareCut Studio is open in the "
                    "active hosting browser on this computer."
                ),
                hint=(
                    "Open this project in ShareCut Studio on the host computer so the active "
                    "hosting browser can attach the room's live E2EE keys without exposing private keys."
                ),
                capacity=delivery["relay_capacity"],
            ),
        }

    keyed_url = attach_e2ee_fragment(rec_url, keys)
    return {
        "token": token,
        "url": keyed_url,
        "role": role,
        "svg": render_qr_svg(keyed_url),
        "delivery": delivery,
    }
