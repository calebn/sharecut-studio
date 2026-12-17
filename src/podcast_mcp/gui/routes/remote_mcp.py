"""Remote MCP routes - token-gated Streamable HTTP JSON/SSE bridge.

Mounted by the ``collaboration`` extension (feature id ``share.remote_mcp``) and open only
to a share minted with the ``mcp`` capability. Tools are capability-filtered to match
the share recipient (not the full host stdio MCP surface).

Public URL: ``/mcp/{token}/mcp`` (printed ``mcp_url``).
Compatibility alias: ``/r/{token}/mcp`` (share URL + ``/mcp``).
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from podcast_mcp.gui.response_schemas_record import McpEndpointDiscoveryResponse
from podcast_mcp.gui.routes.deps import coded_http_error
from podcast_mcp.gui.routes.guest_errors import guest_boundary, guest_http_error
from podcast_mcp.gui.routes.share_common import rate_limit_share
from podcast_mcp.services.collaboration import share_allows_mcp
from podcast_mcp.services.remote_mcp import (
    check_host_bucket,
    classify_mcp_rpc,
    handle_mcp_jsonrpc,
    iter_mcp_sse,
    mcp_rate_limit_error,
    rpc_progress_token,
    run_guest_mcp_call,
)
from podcast_mcp.util.body_limits import (
    BodyTooLarge,
    payload_too_large_response,
    read_body_capped,
    remote_mcp_max_body_bytes,
)
from podcast_mcp.util.coded_error import AccessDeniedError, UnknownShareError
from podcast_mcp.util.mcp_profiles import mcp_url_query_suffix, normalize_mcp_profile
from podcast_mcp.util.rate_limit_http import rate_limited_response

router = APIRouter()
log = logging.getLogger(__name__)

_MCP_ACCEPT = "application/json"


def _require_mcp_capability(token: str) -> None:
    """Raise ``UnknownShareError`` / ``AccessDeniedError`` if the token is invalid or lacks ``mcp``."""
    try:
        allowed = share_allows_mcp(token)
    except KeyError as exc:
        raise UnknownShareError("share not found", code="share_not_found") from exc
    except Exception as exc:
        raise guest_http_error(exc, logger=log, operation="MCP preflight") from exc
    if not allowed:
        raise AccessDeniedError("share does not allow mcp", code="share_capability_required")


def accept_allows_json_rpc(accept: str) -> bool:
    """True when Claude/Cursor-style Accept headers should be allowed."""
    if not accept or accept.strip() == "*/*":
        return True
    lower = accept.lower()
    return _MCP_ACCEPT in lower or "text/event-stream" in lower or "*/*" in lower or "json" in lower


def _resolve_profile_query(profile: str | None) -> str | None:
    if profile is None:
        return None
    try:
        return normalize_mcp_profile(profile)
    except ValueError as exc:
        raise coded_http_error(400, str(exc), code="mcp_profile_unknown") from exc


@router.get("/mcp/{token}", response_model=McpEndpointDiscoveryResponse)
def mcp_info(token: str, profile: str | None = None) -> dict[str, Any]:
    """Return capability info for the token; 403 if mcp is not granted."""
    resolved = _resolve_profile_query(profile)
    _require_mcp_capability(token)
    rate_limit_share(token, "read")
    suffix = mcp_url_query_suffix(resolved)
    return {
        "ok": True,
        "token": token,
        "mcp_path": f"/mcp/{token}/mcp{suffix}",
        "mcp_alias_path": f"/r/{token}/mcp{suffix}",
        "transport": "streamable-http-json",
        "note": (
            "POST JSON-RPC to mcp_path (printed MCP URL) with Accept: application/json "
            "(Claude also sends text/event-stream). "
            "mcp_alias_path is the same bridge when a client appends /mcp to the share URL. "
            "Tools are filtered to this share's capabilities (and optional ?profile=). "
            "Link shares are authless (coolname in the URL); leave OAuth blank "
            "in Claude custom connectors."
        ),
    }


async def mcp_bridge(token: str, request: Request, profile: str | None = None) -> Any:
    """Capability-scoped guest MCP endpoint (JSON-RPC over Streamable HTTP)."""
    resolved_profile = _resolve_profile_query(profile)
    _require_mcp_capability(token)
    if request.method == "OPTIONS":
        return Response(
            status_code=204,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": (
                    "Content-Type, Accept, Authorization, Mcp-Session-Id"
                ),
            },
        )

    if request.method == "GET":
        rate_limit_share(token, "read")
        return JSONResponse(
            {
                "ok": True,
                "transport": "streamable-http-json",
                "hint": "POST JSON-RPC messages (initialize, tools/list, tools/call)",
            }
        )

    accept = request.headers.get("accept", "")
    if not accept_allows_json_rpc(accept):
        return JSONResponse(
            {
                "jsonrpc": "2.0",
                "id": "server-error",
                "error": {
                    "code": -32600,
                    "message": (
                        "Not Acceptable: Client must accept application/json or text/event-stream"
                    ),
                },
            },
            status_code=406,
        )

    try:
        import json

        raw = await read_body_capped(request, remote_mcp_max_body_bytes())
        body = json.loads(raw.decode("utf-8"))
    except BodyTooLarge:
        return payload_too_large_response(remote_mcp_max_body_bytes())
    except Exception as exc:
        raise coded_http_error(400, "invalid JSON body", code="invalid_json_rpc") from exc

    if not isinstance(body, dict):
        raise coded_http_error(400, "JSON-RPC body must be an object", code="invalid_json_rpc")

    params = body.get("params") or {}
    tool_name = None
    if isinstance(params, dict):
        raw_name = params.get("name")
        tool_name = raw_name if isinstance(raw_name, str) else None
    kind = classify_mcp_rpc(body.get("method"), tool_name)
    decision = check_host_bucket(token, kind)
    if not decision.allowed:
        return rate_limited_response(decision, mcp_rate_limit_error(body.get("id"), decision))

    if rpc_progress_token(body) is not None:
        return StreamingResponse(
            iter_mcp_sse(token, body, profile=resolved_profile),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )

    # On the guest MCP pool, like the SSE path (iter_mcp_sse): a tool call may wait on
    # project_commit_lock / render_lock and must stall neither the event loop nor host routes.
    with guest_boundary(log, "MCP POST"):
        response = await run_guest_mcp_call(
            lambda: handle_mcp_jsonrpc(token, body, profile=resolved_profile)
        )
    if response is None:
        return Response(status_code=202)
    return JSONResponse(response, media_type="application/json")


# One route per method: FastAPI names every operation of a multi-method route after
# its first method, so a shared handler would emit duplicate operationIds.
for _path in ("/mcp/{token}/mcp", "/r/{token}/mcp"):
    for _method in ("GET", "POST", "OPTIONS"):
        router.add_api_route(_path, mcp_bridge, methods=[_method])
