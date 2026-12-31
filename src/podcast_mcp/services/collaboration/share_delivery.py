"""Truthful HTTPS share delivery, live reachability checks, relay capacity reporting, and QR codes (#7096)."""

from __future__ import annotations

import http.client
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired
from urllib.parse import urlparse

from typing_extensions import TypedDict

from podcast_mcp.config.runtime import is_loopback_host, ready_relay_config
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import share_results as _sr
from podcast_mcp.services.collaboration.assistant_link import require_visible_link
from podcast_mcp.services.collaboration.delegated_sharing import (
    DelegatedSharingSurface,
    launch_viewer_for_sharing,
    require_delegated_sharing_allowed,
)
from podcast_mcp.services.collaboration.review_shares import list_shares
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import (
    capabilities_for_role,
    review_role_for_capabilities,
)
from podcast_mcp.services.collaboration.share_page import share_public_origin
from podcast_mcp.services.collaboration.share_registry import SHARE_KIND_RECORD, share_is_usable
from podcast_mcp.services.collaboration.tunnel_status import TunnelState, read_tunnel_status
from podcast_mcp.util.bind_address import is_wildcard_bind, network_address
from podcast_mcp.util.coded_error import CodedKeyError
from podcast_mcp.util.qr import render_qr_svg, render_qr_terminal


class RelayCapacityReport(TypedDict):
    state: str
    limit: str | None
    share_count: int | None
    at_capacity: bool
    public_base_url: str | None
    summary: str


class LanLaunchSummary(TypedDict):
    ok: bool
    url: str
    host: str
    port: int
    already_running: bool
    tls: bool
    tls_fingerprint_sha256: str | None
    error: str | None
    hint: str | None


class ShareDeliveryCheck(TypedDict):
    ok: bool
    delivery_ready: bool
    url: str | None
    scheme: str | None
    is_https: bool
    is_loopback: bool
    reachable: bool
    http_status: int | None
    code: str
    message: str
    hint: str | None
    relay_capacity: RelayCapacityReport
    tls_fingerprint_sha256: NotRequired[str | None]


class ShareDeliveryResult(TypedDict):
    ok: bool
    delivery_ready: bool
    url: str | None
    role: str
    code: str
    delivery: ShareDeliveryCheck
    relay_capacity: RelayCapacityReport
    share: NotRequired[_sr.PresentedShare]
    qr_text: NotRequired[str]
    qr_svg: NotRequired[str]
    lan_launch: NotRequired[LanLaunchSummary]
    error: NotRequired[str | None]
    hint: NotRequired[str | None]


class ShareQrResult(TypedDict):
    token: str
    url: str | None
    role: str | None
    svg: str | None
    delivery: ShareDeliveryCheck


class ProbeOutcome(TypedDict):
    reachable: bool
    http_status: int | None
    error_code: str | None
    detail: str | None


ProbeFn = Callable[[str, float, str | Path | None], ProbeOutcome]


@dataclass(frozen=True)
class ReviewShareDeliveryRequest:
    """Parameters for delivering a verified role-scoped HTTPS review/editor share."""

    role: str = "editor"
    public_base_url: str | None = None
    lan_host: str | None = None
    lan_port: int = 8765
    tls: bool = True
    with_mcp: bool = False
    mcp_profile: str | None = None
    review_version_id: str | None = None
    pin: bool = False
    expires_at: str | None = None
    existing_token: str | None = None
    surface: DelegatedSharingSurface = "internal"
    probe: bool = True
    verify_cafile: str | Path | None = None
    timeout_sec: float = 3.0
    tunnel_status: _sr.TunnelStatusRecord | None = None


def _relay_summary(
    *,
    state: str,
    limit: str | None,
    share_count: int | None,
    reason: str | None,
) -> str:
    if state == TunnelState.LIMITED.value:
        if limit == "shares":
            noun = "share" if share_count == 1 else "shares"
            count_text = f" ({share_count} live {noun} active)" if share_count is not None else ""
            return (
                f"Relay live-share limit reached{count_text}; extra links return HTTP 503 "
                "until a relay slot frees up or you launch an explicit HTTPS LAN listener."
            )
        if limit == "bandwidth":
            return (
                "Relay monthly bandwidth allowance is spent; links return HTTP 503 "
                "until it resets or you launch an explicit HTTPS LAN listener."
            )
        return "Relay is limiting links right now; extra links may return HTTP 503."
    if state == TunnelState.ONLINE.value:
        count = share_count or 0
        noun = "share" if count == 1 else "shares"
        return f"Online relay is connected ({count} live {noun} registered)."
    if state == TunnelState.NOT_SET_UP.value:
        return "Online relay sharing is not set up on this computer."
    if state == TunnelState.OFF.value:
        return "Online relay sharing is set up but currently stopped."
    if state in (TunnelState.CONNECTING.value, TunnelState.RECONNECTING.value):
        return f"Online relay is {state}; links may return HTTP 503 until connected."
    extra = f" ({reason})" if reason else ""
    return f"Online relay is offline{extra}; links return HTTP 503 until reconnected."


def relay_capacity_report(
    tunnel_status: _sr.TunnelStatusRecord | None = None,
) -> RelayCapacityReport:
    """Return a truthful relay capacity and connectivity summary without leaking secrets."""
    if tunnel_status is None:
        configured = False
        try:
            configured = ready_relay_config() is not None
        except (OSError, ValueError):
            configured = False
        status = read_tunnel_status(relay_configured=configured)
    else:
        status = tunnel_status

    state = str(status.get("state") or TunnelState.NOT_SET_UP.value)
    limit = status.get("limit")
    share_count = status.get("share_count")
    public_base_url = status.get("public_base_url")
    reason = status.get("reason")
    at_capacity = state == TunnelState.LIMITED.value and bool(limit)
    return {
        "state": state,
        "limit": None if limit is None else str(limit),
        "share_count": None if share_count is None else int(share_count),
        "at_capacity": at_capacity,
        "public_base_url": None if public_base_url is None else str(public_base_url),
        "summary": _relay_summary(
            state=state,
            limit=None if limit is None else str(limit),
            share_count=None if share_count is None else int(share_count),
            reason=None if reason is None else str(reason),
        ),
    }


def _origin_key(url: str | None) -> str | None:
    if not url:
        return None
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"


def _probe_path_for_share_url(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path or "/"
    parts = [segment for segment in path.split("/") if segment]
    if len(parts) == 2 and parts[0] == "r":
        return f"/api/review/{parts[1]}/daw/meta"
    if len(parts) == 2 and parts[0] == "rec":
        return f"/api/rec/{parts[1]}/bootstrap"
    return path


def _default_probe_share_url(
    url: str,
    timeout_sec: float,
    verify_cafile: str | Path | None,
) -> ProbeOutcome:
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = parsed.hostname or ""
    if scheme not in ("http", "https") or not host:
        return {
            "reachable": False,
            "http_status": None,
            "error_code": "share_url_invalid",
            "detail": "Share URL must use http or https with a valid host.",
        }
    port = parsed.port or (443 if scheme == "https" else 80)
    probe_path = _probe_path_for_share_url(url)
    conn: http.client.HTTPConnection | None = None
    try:
        if scheme == "https":
            context = ssl.create_default_context()
            if verify_cafile is not None:
                context.load_verify_locations(cafile=str(verify_cafile))
            conn = http.client.HTTPSConnection(host, port, timeout=timeout_sec, context=context)
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout_sec)
        conn.request("GET", probe_path, headers={"Accept": "application/json"})
        resp = conn.getresponse()
        resp.read(256)
        status = int(resp.status)
        return {
            "reachable": status == 200,
            "http_status": status,
            "error_code": None if status == 200 else f"http_{status}",
            "detail": None if status == 200 else f"HTTP {status}",
        }
    except ssl.SSLCertVerificationError:
        return {
            "reachable": False,
            "http_status": None,
            "error_code": "tls_verification_failed",
            "detail": "TLS certificate verification failed while probing the HTTPS link.",
        }
    except TimeoutError:
        return {
            "reachable": False,
            "http_status": None,
            "error_code": "share_probe_timeout",
            "detail": "Timed out while checking whether the share link responds.",
        }
    except (OSError, http.client.HTTPException):
        return {
            "reachable": False,
            "http_status": None,
            "error_code": "share_unreachable",
            "detail": "Could not connect to the share host.",
        }
    finally:
        if conn is not None:
            conn.close()


def _unready_check(
    *,
    url: str | None,
    scheme: str | None,
    is_https: bool,
    is_loopback: bool,
    http_status: int | None,
    code: str,
    message: str,
    hint: str | None,
    capacity: RelayCapacityReport,
    tls_fingerprint_sha256: str | None = None,
) -> ShareDeliveryCheck:
    out: ShareDeliveryCheck = {
        "ok": False,
        "delivery_ready": False,
        "url": url,
        "scheme": scheme,
        "is_https": is_https,
        "is_loopback": is_loopback,
        "reachable": False,
        "http_status": http_status,
        "code": code,
        "message": message,
        "hint": hint,
        "relay_capacity": capacity,
    }
    if tls_fingerprint_sha256 is not None:
        out["tls_fingerprint_sha256"] = tls_fingerprint_sha256
    return out


def _validate_https_url(
    url: str | None,
    *,
    capacity: RelayCapacityReport,
) -> tuple[str | None, bool, ShareDeliveryCheck | None]:
    if not url or not url.strip():
        return (
            None,
            False,
            _unready_check(
                url=None,
                scheme=None,
                is_https=False,
                is_loopback=False,
                http_status=None,
                code="share_url_missing",
                message="Share has no URL yet.",
                hint="Configure online sharing or launch an explicit HTTPS LAN listener.",
                capacity=capacity,
            ),
        )
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower()
    if scheme not in ("http", "https") or not host:
        return (
            None,
            False,
            _unready_check(
                url=cleaned,
                scheme=scheme or None,
                is_https=False,
                is_loopback=False,
                http_status=None,
                code="share_url_invalid",
                message="Share URL must be an http:// or https:// address with a host.",
                hint=None,
                capacity=capacity,
            ),
        )
    is_loopback = is_loopback_host(host)
    if scheme != "https" and not is_loopback:
        return (
            None,
            False,
            _unready_check(
                url=cleaned,
                scheme=scheme,
                is_https=False,
                is_loopback=False,
                http_status=None,
                code="insecure_http_lan",
                message=(
                    "Plain HTTP on a LAN address cannot be delivered as a working editor link: "
                    "iPhone Safari requires HTTPS for shared audio playback and AudioWorklet."
                ),
                hint="Use the HTTPS online relay or launch Studio explicitly with HTTPS (--tls / tls=True).",
                capacity=capacity,
            ),
        )
    if scheme != "https" and is_loopback:
        return (
            None,
            True,
            _unready_check(
                url=cleaned,
                scheme=scheme,
                is_https=False,
                is_loopback=True,
                http_status=None,
                code="loopback_only",
                message=(
                    "Loopback HTTP links only open on this computer and cannot be opened on a phone "
                    "or another device."
                ),
                hint="Use the HTTPS online relay or pass a LAN host with explicit HTTPS (--lan-host <LAN-IP> --tls).",
                capacity=capacity,
            ),
        )
    return cleaned, is_loopback, None


def _classify_probe_outcome(
    cleaned: str,
    outcome: ProbeOutcome,
    *,
    is_loopback: bool,
    capacity: RelayCapacityReport,
    tls_fingerprint_sha256: str | None,
) -> ShareDeliveryCheck:
    status = outcome["http_status"]
    is_relay_url = _origin_key(cleaned) is not None and _origin_key(cleaned) == _origin_key(
        capacity["public_base_url"]
    )
    if outcome["reachable"] and status == 200:
        ready: ShareDeliveryCheck = {
            "ok": True,
            "delivery_ready": True,
            "url": cleaned,
            "scheme": "https",
            "is_https": True,
            "is_loopback": is_loopback,
            "reachable": True,
            "http_status": 200,
            "code": "ready",
            "message": "HTTPS link verified and reachable.",
            "hint": (
                "Accept the local ShareCut TLS certificate warning once in Safari on your phone."
                if tls_fingerprint_sha256
                else None
            ),
            "relay_capacity": capacity,
        }
        if tls_fingerprint_sha256 is not None:
            ready["tls_fingerprint_sha256"] = tls_fingerprint_sha256
        return ready
    if status == 503:
        if is_relay_url and capacity["at_capacity"]:
            return _unready_check(
                url=cleaned,
                scheme="https",
                is_https=True,
                is_loopback=is_loopback,
                http_status=503,
                code="relay_capacity_503",
                message=f"HTTPS link returned HTTP 503: {capacity['summary']}",
                hint="Free an occupied relay slot or deliver over an explicit host-authorized HTTPS LAN listener.",
                capacity=capacity,
                tls_fingerprint_sha256=tls_fingerprint_sha256,
            )
        return _unready_check(
            url=cleaned,
            scheme="https",
            is_https=True,
            is_loopback=is_loopback,
            http_status=503,
            code="relay_unavailable_503" if is_relay_url else "share_unreachable_503",
            message=(
                f"HTTPS link returned HTTP 503 ({capacity['summary']})."
                if is_relay_url
                else "HTTPS link returned HTTP 503 (service unavailable)."
            ),
            hint="Verify the host tunnel is connected or launch an explicit HTTPS LAN listener.",
            capacity=capacity,
            tls_fingerprint_sha256=tls_fingerprint_sha256,
        )
    err_code = outcome["error_code"] or "share_unreachable"
    detail = outcome["detail"] or "Share link did not respond with HTTP 200."
    return _unready_check(
        url=cleaned,
        scheme="https",
        is_https=True,
        is_loopback=is_loopback,
        http_status=status,
        code=err_code,
        message=f"HTTPS link is not reachable ({detail}).",
        hint="Confirm the HTTPS listener or online tunnel is running and reachable.",
        capacity=capacity,
        tls_fingerprint_sha256=tls_fingerprint_sha256,
    )


def assess_share_delivery(
    url: str | None,
    *,
    probe: bool = True,
    verify_cafile: str | Path | None = None,
    timeout_sec: float = 3.0,
    tunnel_status: _sr.TunnelStatusRecord | None = None,
    tls_fingerprint_sha256: str | None = None,
    probe_fn: ProbeFn | None = None,
) -> ShareDeliveryCheck:
    """Verify HTTPS safety, relay capacity, and live reachability for a share URL."""
    capacity = relay_capacity_report(tunnel_status)
    cleaned, is_loopback, invalid = _validate_https_url(url, capacity=capacity)
    if invalid is not None or cleaned is None:
        assert invalid is not None
        return invalid
    if not probe:
        return _unready_check(
            url=cleaned,
            scheme="https",
            is_https=True,
            is_loopback=is_loopback,
            http_status=None,
            code="reachability_unchecked",
            message="HTTPS link was not probed for live reachability.",
            hint="Enable reachability verification before treating this link as ready.",
            capacity=capacity,
            tls_fingerprint_sha256=tls_fingerprint_sha256,
        )
    prober = _default_probe_share_url if probe_fn is None else probe_fn
    outcome = prober(cleaned, timeout_sec, verify_cafile)
    return _classify_probe_outcome(
        cleaned,
        outcome,
        is_loopback=is_loopback,
        capacity=capacity,
        tls_fingerprint_sha256=tls_fingerprint_sha256,
    )


def _format_origin(host: str, port: int, *, tls: bool) -> str:
    scheme = "https" if tls else "http"
    formatted_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"{scheme}://{formatted_host}:{port}"


def _resolve_delivery_origin(
    ws: ProjectWorkspace,
    *,
    public_base_url: str | None,
    lan_host: str | None,
    lan_port: int,
    tls: bool,
    surface: DelegatedSharingSurface,
) -> tuple[str, str | None, str | None, LanLaunchSummary | None]:
    if lan_host is not None and lan_host.strip():
        bind_host = lan_host.strip()
        named = network_address(bind_host) if is_wildcard_bind(bind_host) else bind_host
        if named is None:
            unreachable: LanLaunchSummary = {
                "ok": False,
                "url": "",
                "host": bind_host,
                "port": lan_port,
                "already_running": False,
                "tls": tls,
                "tls_fingerprint_sha256": None,
                "error": f"This computer has no network address to put in a link for {bind_host}.",
                "hint": "Connect to a network, or pass this computer's address on your network "
                "as the LAN host.",
            }
            return "", None, None, unreachable
        launched = launch_viewer_for_sharing(
            ws.path,
            host=bind_host,
            port=lan_port,
            open_browser=False,
            tls=tls,
            surface=surface,
        )
        origin = _format_origin(named, lan_port, tls=launched.tls)
        # Never embed an owner session_token in LanLaunchSummary["url"]; expose the clean origin.
        # A share link needs the Studio up, not the owner's token: a Studio this launch found
        # running but could not get a link from still serves it.
        reachable = launched.ok or launched.already_running
        summary: LanLaunchSummary = {
            "ok": reachable,
            "url": origin,
            "host": launched.host,
            "port": launched.port,
            "already_running": launched.already_running,
            "tls": launched.tls,
            "tls_fingerprint_sha256": launched.tls_fingerprint_sha256,
            "error": None if reachable else launched.error,
            "hint": launched.hint,
        }
        return origin, launched.tls_certfile, launched.tls_fingerprint_sha256, summary

    if public_base_url is not None and public_base_url.strip():
        return public_base_url.strip().rstrip("/"), None, None, None

    return share_public_origin(), None, None, None


def _find_existing_review_share(
    ws: ProjectWorkspace, token: str, *, origin: str
) -> _sr.PresentedShare:
    service = ShareService(ws)
    for held in list_shares(ws.project):
        if held.get("token") == token:
            require_visible_link(held)
    for row in service.list_presented(public_base_url=origin):
        if row.get("token") == token and row.get("kind") != SHARE_KIND_RECORD and row.get("usable"):
            return row
    raise CodedKeyError("Review share not found or no longer usable.", code="share_not_found")


def _lan_launch_failure_result(
    *,
    role: str,
    tls: bool,
    lan_summary: LanLaunchSummary,
    tls_fp: str | None,
    tunnel_status: _sr.TunnelStatusRecord | None,
) -> ShareDeliveryResult:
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
    return {
        "ok": False,
        "delivery_ready": False,
        "url": None,
        "role": role,
        "code": check["code"],
        "delivery": check,
        "relay_capacity": capacity,
        "lan_launch": lan_summary,
        "error": check["message"],
        "hint": check["hint"],
    }


def _insecure_origin_result(
    origin: str,
    *,
    role: str,
    lan_summary: LanLaunchSummary | None,
    tls_fp: str | None,
    tunnel_status: _sr.TunnelStatusRecord | None,
) -> ShareDeliveryResult:
    precheck = assess_share_delivery(
        origin,
        probe=False,
        tunnel_status=tunnel_status,
        tls_fingerprint_sha256=tls_fp,
    )
    res: ShareDeliveryResult = {
        "ok": False,
        "delivery_ready": False,
        "url": None,
        "role": role,
        "code": precheck["code"],
        "delivery": precheck,
        "relay_capacity": precheck["relay_capacity"],
        "error": precheck["message"],
        "hint": precheck["hint"],
    }
    if lan_summary is not None:
        res["lan_launch"] = lan_summary
    return res


def deliver_review_share(
    ws: ProjectWorkspace,
    request: ReviewShareDeliveryRequest | None = None,
    *,
    probe_fn: ProbeFn | None = None,
) -> ShareDeliveryResult:
    """Deliver a verified role-scoped HTTPS review/editor link and QR code across GUI, CLI, and MCP."""
    req = request or ReviewShareDeliveryRequest()
    require_delegated_sharing_allowed(ws.path, "create_review_share")
    caps = capabilities_for_role(req.role, with_mcp=req.with_mcp)
    normalized_role = review_role_for_capabilities(caps) or req.role

    origin, verify_cafile, tls_fp, lan_summary = _resolve_delivery_origin(
        ws,
        public_base_url=req.public_base_url,
        lan_host=req.lan_host,
        lan_port=req.lan_port,
        tls=req.tls,
        surface=req.surface,
    )
    if lan_summary is not None and not lan_summary["ok"]:
        return _lan_launch_failure_result(
            role=normalized_role,
            tls=req.tls,
            lan_summary=lan_summary,
            tls_fp=tls_fp,
            tunnel_status=req.tunnel_status,
        )

    # Refuse plain-HTTP LAN or loopback-only origins before minting a new dead token.
    if (urlparse(origin).scheme or "").lower() != "https":
        return _insecure_origin_result(
            origin,
            role=normalized_role,
            lan_summary=lan_summary,
            tls_fp=tls_fp,
            tunnel_status=req.tunnel_status,
        )

    if req.existing_token:
        share = _find_existing_review_share(ws, req.existing_token, origin=origin)
        normalized_role = str(share.get("docs_role") or normalized_role)
    else:
        service = ShareService(ws)
        share = service.create(
            review_version_id=service.resolve_start_version(req.review_version_id or None),
            public_base_url=origin,
            capabilities=caps,
            expires_at=req.expires_at,
            follow_latest=not (req.review_version_id or req.pin),
            mcp_profile=req.mcp_profile,
        )

    effective_cafile = verify_cafile if verify_cafile is not None else req.verify_cafile
    share_url = share.get("url")
    delivery = assess_share_delivery(
        share_url,
        probe=req.probe,
        verify_cafile=effective_cafile,
        timeout_sec=req.timeout_sec,
        tunnel_status=req.tunnel_status,
        tls_fingerprint_sha256=tls_fp,
        probe_fn=probe_fn,
    )
    out: ShareDeliveryResult = {
        "ok": delivery["ok"],
        "delivery_ready": delivery["delivery_ready"],
        "url": share_url,
        "role": normalized_role,
        "code": delivery["code"],
        "delivery": delivery,
        "relay_capacity": delivery["relay_capacity"],
        "share": share,
        "error": None if delivery["ok"] else delivery["message"],
        "hint": delivery["hint"],
    }
    if lan_summary is not None:
        out["lan_launch"] = lan_summary
    if delivery["delivery_ready"] and share_url:
        out["qr_text"] = render_qr_terminal(share_url)
        out["qr_svg"] = render_qr_svg(share_url)
    return out


def share_qr_for_host(
    ws: ProjectWorkspace,
    token: str,
    *,
    public_base_url: str | None = None,
    probe: bool = True,
    verify_cafile: str | Path | None = None,
    timeout_sec: float = 3.0,
    tunnel_status: _sr.TunnelStatusRecord | None = None,
    probe_fn: ProbeFn | None = None,
) -> ShareQrResult:
    """Return a QR SVG and truthful delivery check for an existing host share."""
    origin = (public_base_url or share_public_origin()).rstrip("/")
    row = next(
        (r for r in list_shares(ws.project) if r.get("token") == token and share_is_usable(r)),
        None,
    )
    if row is None:
        require_delegated_sharing_allowed(ws.path, "create_review_share")
        raise CodedKeyError("Share not found or no longer usable.", code="share_not_found")
    kind = str(row.get("kind") or "review")
    if kind == SHARE_KIND_RECORD:
        from podcast_mcp.services.collaboration.record_delivery import record_share_qr_for_host

        return record_share_qr_for_host(
            ws,
            row,
            origin=origin,
            probe=probe,
            verify_cafile=verify_cafile,
            timeout_sec=timeout_sec,
            tunnel_status=tunnel_status,
            probe_fn=probe_fn,
        )
    require_delegated_sharing_allowed(ws.path, "create_review_share")
    require_visible_link(row)
    url = f"{origin}/r/{token}"
    caps = row.get("capabilities")
    cap_list = caps if isinstance(caps, list) else None
    role = review_role_for_capabilities(cap_list)
    delivery = assess_share_delivery(
        url,
        probe=probe,
        verify_cafile=verify_cafile,
        timeout_sec=timeout_sec,
        tunnel_status=tunnel_status,
        probe_fn=probe_fn,
    )
    svg = render_qr_svg(url) if delivery["delivery_ready"] else None
    return {
        "token": token,
        "url": url,
        "role": role,
        "svg": svg,
        "delivery": delivery,
    }
