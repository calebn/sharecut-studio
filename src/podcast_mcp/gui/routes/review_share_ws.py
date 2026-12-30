"""Guest review WebSocket admission, presence handling, and socket lifecycle helpers."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from anyio import CancelScope
from fastapi import WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool
from starlette.websockets import WebSocketState

from podcast_mcp.gui.routes.guest_errors import guest_ws_error
from podcast_mcp.gui.routes.guest_ws_common import (
    GUEST_MALFORMED_LIMIT,
    GUEST_WS_REVOKED_REASON,
    GuestWsClose,
    GuestWsGuard,
    review_ws_unavailable_close,
)
from podcast_mcp.gui.routes.review_ws_guest import (
    GuestAdmission,
    GuestQueues,
    GuestResources,
    GuestSocket,
    GuestSocketPorts,
)
from podcast_mcp.gui.routes.session import apply_ws_client_message
from podcast_mcp.gui.routes.ws_quiescence import (
    WS_CLOSE_BUSY,
    WS_CLOSE_BUSY_REASON,
    WS_CLOSE_RELOCATING,
    WS_CLOSE_RELOCATING_REASON,
    WsQuiesceParticipant,
)
from podcast_mcp.services.app import (
    ProjectWorkspace,
    WorkspaceQuiescingError,
    assert_workspace_admitted,
)
from podcast_mcp.services.collaboration import (
    CAP_VIEW,
    SHARE_KIND_REVIEW,
    guest_progress_hub,
    has_capability,
    lookup_share,
    open_resolved_share_workspace,
    sanitize_guest_session_event,
    share_author,
    share_id_of,
    snapshot_for_share,
)
from podcast_mcp.services.document import cross_process_lease
from podcast_mcp.services.document_sync import document_hub_key
from podcast_mcp.services.remote_mcp import (
    get_host_limiters,
    host_rate_limit_enabled,
    ws_roster_request_allowed,
)
from podcast_mcp.services.session_sync import (
    GUEST_CLIENT_ID_PREFIX,
    ROSTER_REQUEST,
    GuestSeat,
    SessionSyncService,
    get_hub,
    strip_link_roles,
)
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError, guest_message_for_code
from podcast_mcp.util.ws_limits import GUEST_FRAME_MAX_BYTES

# Log to review_share so existing log-redaction assertions on that logger stay valid.
_review_log = logging.getLogger("podcast_mcp.gui.routes.review_share")

_GUEST_CLIENT_SUFFIX_RE = re.compile(r"[^A-Za-z0-9_-]")
GUEST_PRESENCE_FRAME_TYPES = ("Presence", ROSTER_REQUEST)


@dataclass
class GuestFrameResult:
    """One inbound guest frame's outcome: next ``seq``, malformed count, close reason, reply."""

    seq: int
    malformed: int
    close_reason: str | None
    reply: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ReviewSocketHooks:
    """Callbacks injected from ``review_share`` so test monkeypatches bind at the route module."""

    recheck_fn: Callable[[WebSocket, str], bool | GuestWsClose]
    handle_frame_fn: Callable[..., GuestFrameResult]
    session_frame_fn: Callable[..., Mapping[str, Any]]
    pump_progress_fn: Callable[[str, GuestWsGuard, asyncio.Queue[dict[str, Any]]], Any]
    guest_client_id_fn: Callable[[str, str | None], str]
    session_service_cls: Any = SessionSyncService
    snapshot_fn: Callable[..., Any] = snapshot_for_share
    hub_fn: Callable[[], Any] = get_hub
    progress_hub_fn: Callable[[], Any] = guest_progress_hub
    lease_fn: Callable[[ProjectWorkspace], Any] = cross_process_lease
    run_threadpool_fn: Callable[..., Any] = run_in_threadpool


def _guest_client_id(share_id: str, client_id: str | None) -> str:
    suffix = _GUEST_CLIENT_SUFFIX_RE.sub("", client_id or "")[:16]
    if not suffix:
        suffix = secrets.token_hex(4)
    return f"{GUEST_CLIENT_ID_PREFIX}{share_id}-{suffix}"


def guest_restricted_origin_allowed(origin: str | None) -> bool:
    """Allow loopback / missing Origin (tests, tunnel) or the public share origin."""
    from podcast_mcp.gui.middleware_host_binding import origin_is_loopback
    from podcast_mcp.services.collaboration import share_public_origin

    if origin_is_loopback(origin):
        return True
    parsed = urlparse(str(origin or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    allowed = share_public_origin().rstrip("/")
    candidate = f"{parsed.scheme}://{parsed.netloc}".rstrip("/")
    return candidate.casefold() == allowed.casefold()


def _restricted_principal_ok(websocket: WebSocket, token: str) -> bool:
    from podcast_mcp.services.share_auth import resolve_principal_from_headers

    principal = resolve_principal_from_headers(
        websocket.headers,
        websocket.cookies,
        share_token=token,
    )
    return principal is not None and principal.acl_role is not None


def _guest_session_frame(
    event: Mapping[str, Any], *, seat: GuestSeat, frozen: bool = False
) -> Mapping[str, Any]:
    framed = sanitize_guest_session_event(
        {**event, "plane": "session", "client_id": seat.client_id}, frozen=frozen
    )
    return strip_link_roles(framed, seat.access.get("link_role"))


def check_review_ws_denial(
    websocket: WebSocket,
    token: str,
    row: Mapping[str, Any],
    *,
    admission: bool,
    authorize_fn: Callable[..., Any],
    access_required_fn: Callable[[Mapping[str, Any]], bool],
    origin_allowed_fn: Callable[[str | None], bool],
    principal_ok_fn: Callable[[WebSocket, str], bool],
) -> GuestWsClose | None:
    """Return a close reason when a review WebSocket share fails token, auth, or cap checks."""
    decision = authorize_fn(token=token, expected_token=row.get("token"))
    if not decision.allowed:
        return GuestWsClose(4403, guest_message_for_code("share_token_mismatch"))
    if access_required_fn(row):
        if not origin_allowed_fn(websocket.headers.get("origin")):
            return GuestWsClose(4403, guest_message_for_code("authz_denied"))
        if not principal_ok_fn(websocket, token):
            code = "authentication_required" if admission else "authz_denied"
            return GuestWsClose(4401 if admission else 4403, guest_message_for_code(code))
    if not has_capability(row.get("capabilities"), CAP_VIEW):
        return GuestWsClose(4403, guest_message_for_code("share_capability_required"))
    return None


def resolve_review_ws_target(
    websocket: WebSocket,
    token: str,
    *,
    admission: bool,
    denial_fn: Callable[..., GuestWsClose | None],
    open_workspace_fn: Callable[[Mapping[str, Any]], tuple[Mapping[str, Any], ProjectWorkspace]] = (
        open_resolved_share_workspace
    ),
) -> tuple[Mapping[str, Any], ProjectWorkspace] | GuestWsClose:
    """Look up, verify, and open the review share workspace for WS admission or recheck."""
    try:
        row = lookup_share(token, kind=SHARE_KIND_REVIEW)
        denial = denial_fn(websocket, token, row, admission=admission)
        if denial is not None:
            return denial
        ws_raw = row.get("project_workspace")
        if ws_raw:
            assert_workspace_admitted(str(ws_raw))
        return open_workspace_fn(row)
    except WorkspaceQuiescingError:
        if admission:
            raise
        return GuestWsClose(WS_CLOSE_RELOCATING, WS_CLOSE_RELOCATING_REASON)
    except CodedValueError as exc:
        if (close := review_ws_unavailable_close(exc)) is None:
            raise
        return close
    except (KeyError, PermissionError, FileNotFoundError) as exc:
        if isinstance(exc, CodedKeyError) and exc.code == "review_version_not_found":
            return GuestWsClose(1013, guest_message_for_code(exc.code))
        if admission:
            raise
        return GuestWsClose(4403, GUEST_WS_REVOKED_REASON)


def handle_guest_presence_frame(
    text: str,
    *,
    session_svc: SessionSyncService,
    seat: GuestSeat,
    seq: int,
    token: str,
    share_id: str,
    websocket: WebSocket,
    malformed: int,
    is_frozen: Callable[[], bool] | None = None,
    rate_hooks: tuple[Callable[[], bool], Callable[[], Any]] | None = None,
) -> GuestFrameResult:
    """Parse one guest inbound frame (``Presence`` or ``RosterRequest``)."""
    if len(text) > GUEST_FRAME_MAX_BYTES:
        _review_log.info("guest presence rejected size share=%s", share_id)
        return GuestFrameResult(seq, malformed + 1, None)
    try:
        msg = json.loads(text)
    except ValueError:
        _review_log.info("guest presence rejected malformed share=%s", share_id)
        return GuestFrameResult(seq, malformed + 1, None)
    if not isinstance(msg, dict) or msg.get("type") not in GUEST_PRESENCE_FRAME_TYPES:
        _review_log.info("guest presence rejected type share=%s", share_id)
        return GuestFrameResult(seq, malformed + 1, None)
    rate_enabled_fn, limiters_fn = rate_hooks or (host_rate_limit_enabled, get_host_limiters)
    if rate_enabled_fn():
        lim = limiters_fn()
        conn_key = f"{token}:{id(websocket)}"
        if not lim.guest_ws_presence.allow(conn_key).allowed:
            _review_log.info("guest presence rejected rate share=%s", share_id)
            return GuestFrameResult(seq, malformed, None)
        if not lim.guest_ws_presence_token.allow(token).allowed:
            _review_log.info("guest presence rejected token-rate share=%s", share_id)
            return GuestFrameResult(seq, malformed, None)
    if msg.get("type") == ROSTER_REQUEST:
        # Keyed by the assigned guest client id so reconnects do not reset the roster budget.
        if not ws_roster_request_allowed(f"guest:{seat.client_id}"):
            return GuestFrameResult(seq, malformed, None)
        reply = _guest_session_frame(
            session_svc.roster_event(),
            seat=seat,
            frozen=is_frozen() if is_frozen is not None else False,
        )
        return GuestFrameResult(seq, malformed, None, reply=reply)
    try:
        _, seq = apply_ws_client_message(
            session_svc,
            msg,
            client_id=seat.client_id,
            role="viewer",
            label=seat.label,
            access=seat.access,
            seq=seq,
        )
    except (ValueError, TypeError, KeyError):
        _review_log.info("guest presence rejected validation share=%s", share_id)
        return GuestFrameResult(seq, malformed + 1, None)
    if malformed > GUEST_MALFORMED_LIMIT:
        return GuestFrameResult(seq, malformed, "too many malformed frames")
    return GuestFrameResult(seq, malformed, None)


async def _pump_guest_progress(
    share_id: str,
    guard: GuestWsGuard,
    q: asyncio.Queue[dict[str, Any]],
) -> None:
    try:
        while True:
            event = await q.get()
            await guard.send_json(event)
    except asyncio.CancelledError:
        raise
    except Exception:
        _review_log.exception("guest progress pump failed share=%s", share_id)
        with contextlib.suppress(Exception):
            await guard.close(1011, "progress pump failed")
        raise


async def admit_review_socket(
    websocket: WebSocket,
    token: str,
    *,
    share_row_fn: Callable[..., Any],
    resolve_fn: Callable[..., Any],
    admit_fn: Callable[..., Any],
    ws_reject_fn: Callable[..., Any],
    run_threadpool_fn: Callable[..., Any] = run_in_threadpool,
) -> GuestAdmission | None:
    """Admit the guest, or reject the socket with its close code and return ``None``."""
    try:
        if await share_row_fn(websocket, token, kind=SHARE_KIND_REVIEW) is None:
            return None
        resolved = await run_threadpool_fn(resolve_fn, websocket, token, admission=True)
        if isinstance(resolved, GuestWsClose):
            await ws_reject_fn(websocket, resolved.code, resolved.reason)
            return None
        row, ws_proj = resolved
        share_id = share_id_of(row)
        viewer = share_author(row)
        conn = await admit_fn(websocket, token, share_id=share_id, log_label="guest ws")
        if conn is None:
            return None
    except Exception as exc:
        failure = guest_ws_error(exc, logger=_review_log, operation="review admission")
        await ws_reject_fn(websocket, failure.close_code, failure.close_reason)
        return None
    return GuestAdmission(row, ws_proj, share_id, viewer, conn)


async def serve_guest_socket(
    websocket: WebSocket,
    participant: WsQuiesceParticipant,
    admission: GuestAdmission,
    *,
    token: str,
    client_id: str | None,
    name: str | None,
    hooks: ReviewSocketHooks,
    ws_reject_fn: Callable[..., Any],
) -> None:
    """Accept, subscribe and run one registered guest socket, then release all it holds."""
    row, ws_proj, conn = admission.row, admission.ws_proj, admission.conn
    session_key = str(ws_proj.project.workspace_path())
    document_key = document_hub_key(ws_proj.project)
    resources = GuestResources(conn, participant)
    guard: GuestWsGuard | None = None
    loop = asyncio.get_running_loop()
    try:
        guard = await conn.start(lambda: hooks.recheck_fn(websocket, token))
        hub = hooks.hub_fn()
        queues = GuestQueues(
            session=resources.subscribe(hub, session_key, loop),
            document=resources.subscribe(hub, document_key, loop),
            progress=resources.subscribe(hooks.progress_hub_fn(), token, loop),
        )
        ports = GuestSocketPorts(
            session_service=hooks.session_service_cls,
            handle_frame=hooks.handle_frame_fn,
            session_frame=hooks.session_frame_fn,
            pump_progress=hooks.pump_progress_fn,
            log=_review_log,
        )
        guest = GuestSocket(websocket, guard, participant, admission, token=token, ports=ports)
        # After subscribe, before hello snapshots (#695): foreign writes land in one or the other.
        await participant.run_in_threadpool(hooks.snapshot_fn, row, ws_proj)
        async with hooks.lease_fn(ws_proj):
            try:
                await guest.run(
                    queues, hooks.guest_client_id_fn(admission.share_id, client_id), name
                )
            except WorkspaceQuiescingError:
                pass
            finally:
                with CancelScope(shield=True):
                    try:
                        await resources.release(guard)
                    finally:
                        await guest.remove_presence()
    except (WebSocketDisconnect, WorkspaceQuiescingError):
        pass
    except Exception as exc:
        failure = guest_ws_error(exc, logger=_review_log, operation="review socket")
        with contextlib.suppress(Exception):
            if websocket.application_state == WebSocketState.CONNECTING:
                await ws_reject_fn(websocket, failure.close_code, failure.close_reason)
            elif guard is not None:
                await guard.close(failure.close_code, failure.close_reason)
            else:
                await websocket.close(code=failure.close_code, reason=failure.close_reason)
    finally:
        with CancelScope(shield=True):
            try:
                await resources.release(guard)
            finally:
                conn.release()
                participant.mark_drained()


async def run_review_ws(
    websocket: WebSocket,
    admission: GuestAdmission,
    *,
    token: str,
    client_id: str | None,
    name: str | None,
    participant_cls: type[WsQuiesceParticipant],
    serve_fn: Callable[..., Any],
    ws_reject_fn: Callable[..., Any],
    run_threadpool_fn: Callable[..., Any] = run_in_threadpool,
) -> None:
    """Register WS quiescence participant and run the admitted review guest socket."""
    participant = participant_cls(
        participant_id=f"review-ws:{admission.share_id}:{id(websocket)}",
        loop=asyncio.get_running_loop(),
        threadpool_runner=lambda fn, *a, **kw: run_threadpool_fn(fn, *a, **kw),
    )
    try:
        participant.register(admission.ws_proj.project.workspace_path())
    except WorkspaceQuiescingError:
        admission.conn.release()
        await ws_reject_fn(websocket, WS_CLOSE_BUSY, WS_CLOSE_BUSY_REASON)
        return
    await serve_fn(websocket, participant, admission, token=token, client_id=client_id, name=name)
