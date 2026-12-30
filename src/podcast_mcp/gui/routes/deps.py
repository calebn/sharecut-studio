"""Shared FastAPI helpers for GUI route authz and project path resolution."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import Depends, HTTPException, Query, Request, WebSocket
from fastapi.exception_handlers import http_exception_handler
from filelock import Timeout
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse, Response

from podcast_mcp.config.defaults import DefaultsFileError
from podcast_mcp.gui.host_file_dialog import HOST_PICK_LOCK, HostPickResult
from podcast_mcp.gui.host_reveal import REVEAL_REFUSED
from podcast_mcp.models.actor import HostAgent, HostPerson, acting_as, parse_agent_slug
from podcast_mcp.models.episode import ProjectUnreadableError
from podcast_mcp.models.project_format import (
    ProjectVersionNewerError,
    ProjectVersionUnsupportedError,
)
from podcast_mcp.project.io import ensure_utf8_path
from podcast_mcp.services.app import WorkspaceQuiescingError
from podcast_mcp.services.document_sync import CLIENT_OUTDATED_CODE, DocumentConflictError
from podcast_mcp.services.media import (
    PLAY_ID_PATTERN,
    SourceRestoringError,
    TranscriptContextBusyError,
)
from podcast_mcp.services.session_sync import (
    HostCredential,
    authorize_client,
    authorize_host,
    is_loopback_host,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import (
    AccessDeniedError,
    CodedError,
    GuardRefusal,
    HostSetupError,
    SignInRequiredError,
    guest_message_for_code,
)
from podcast_mcp.util.host_session_wire import SESSION_COOKIE
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.project_state import PROJECT_BUSY_CODE, busy_message
from podcast_mcp.util.proxy_paths import is_relayed_request
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.tool_refusal import tool_refusal
from podcast_mcp.util.workspace_admission import StaleWorkspaceError, WorkspaceAuthorityError
from podcast_mcp.util.workspace_paths import SourceReleasedError

logger = logging.getLogger(__name__)

ERROR_CODE_HEADER = "X-Sharecut-Error-Code"
NO_STORE = {"Cache-Control": "no-store"}
RESTORING_RETRY_AFTER_SEC = "2"
RESTORE_JOB_HEADER = "X-Sharecut-Restore-Job"
SHARE_LOGIN_PATH = "/auth/login"
PROJECT_NOT_FOUND_CODE = "project_not_found"
AGENT_HEADER = "X-Sharecut-Agent"
STUDIO_PERSON = HostPerson("studio", "host-gui")


def attachment_disposition(name: str) -> str:
    fallback = re.sub(r'[^\x20-\x7e]|["\\]', "_", name)
    header = f'attachment; filename="{fallback}"'
    if fallback != name:
        header += f"; filename*=utf-8''{quote(name)}"
    return header


class _AsciiJSONResponse(JSONResponse):
    def render(self, content: Any) -> bytes:
        return json.dumps(content, allow_nan=False, separators=(",", ":")).encode("ascii")


async def http_exception_response(request: Request, exc: StarletteHTTPException) -> Response:
    """FastAPI's HTTPException response; a lone surrogate in the detail renders as a \\udcXX escape."""
    try:
        return await http_exception_handler(request, exc)
    except UnicodeEncodeError:
        return _AsciiJSONResponse(
            {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
        )


def coded_http_error(
    status_code: int, detail: Any, *, code: str, headers: Mapping[str, str] | None = None
) -> HTTPException:
    """The one place an HTTP error gets its ``X-Sharecut-Error-Code`` header (the refusal's *code*)."""
    return HTTPException(
        status_code=status_code,
        detail=detail,
        headers={**(headers or {}), ERROR_CODE_HEADER: code},
    )


SCRUBBED_PATH_DETAIL = (
    "That request couldn't be completed. Check the selected file or project and try again."
)


def safe_coded_detail(exc: CodedError) -> str:
    """Return ``str(exc)`` unless it exposes a host path, logging the withheld raw text."""
    raw = str(exc)
    if mentions_host_path(raw):
        logger.warning("Refusal %s withheld a host path: %r", exc.code, raw)
        return SCRUBBED_PATH_DETAIL
    return raw


def document_conflict_error(
    exc: DocumentConflictError, *, for_guest: bool = False
) -> HTTPException:
    """HTTP 409 for a refused document command, with its code as ``X-Sharecut-Error-Code``
    (``document_conflict``, or a stale guard's own code such as ``history_stale``).

    Shared by the host and guest document-command routes.
    """
    message = exc.guest_message() if for_guest else str(exc)
    detail: dict[str, Any] = {"detail": message, "conflict": True}
    if exc.code == CLIENT_OUTDATED_CODE:
        detail["code"] = exc.code
    return coded_http_error(409, detail, code=exc.code)


def room_tone_measuring_error(exc: Exception, *, for_guest: bool = False) -> HTTPException:
    """503 ``room_tone_measuring`` with ``Retry-After``: ask again once the room tone is measured (#4874)."""
    from podcast_mcp.services.document import MEASURING_RETRY_AFTER_SEC

    detail = guest_message_for_code("room_tone_measuring") if for_guest else str(exc)
    return coded_http_error(
        503,
        detail,
        code="room_tone_measuring",
        headers={"Retry-After": str(MEASURING_RETRY_AFTER_SEC), "Cache-Control": "no-store"},
    )


def coded_exception_error(status_code: int, exc: Exception, *, code: str) -> HTTPException:
    """HTTP error carrying *exc*'s message; a ``CodedError`` sends its own code, else *code*.

    A ``GuardRefusal`` delegates to ``guard_http_error`` so its canonical status, 401 login
    payload, and host-path scrubbing are never bypassed. *code* is the route's fallback for an
    exception that is not coded (a lookup that raised a bare ``KeyError``): name what the route
    refused, not the exception class.
    """
    if isinstance(exc, GuardRefusal):
        return guard_http_error(exc)
    return coded_http_error(
        status_code, str(exc), code=exc.code if isinstance(exc, CodedError) else code
    )


def bad_request_error(exc: ValueError) -> HTTPException:
    """HTTP 400 with the refusal's message; a ``CodedError`` also sends its code."""
    return coded_exception_error(400, exc, code="invalid_request")


def guard_http_error(exc: GuardRefusal, *, for_guest: bool = True) -> HTTPException:
    """HTTP 401 (sign-in needed), 403 (denied) or 404 (unknown share) for an auth guard's refusal.

    The 401 detail is a dict the sign-in page reads; the others are the message as a string.
    Guest callers always receive approved copy for ``exc.code`` (never raw exception text);
    host callers receive ``str(exc)`` unless it names a host path (defense in depth).
    """
    raw = str(exc)
    has_host_path = mentions_host_path(raw)
    if has_host_path:
        logger.warning("Guard refusal %s withheld a host path: %r", exc.code, raw)
    message = guest_message_for_code(exc.code) if for_guest or has_host_path else raw
    if isinstance(exc, SignInRequiredError):
        detail = {"error": exc.code, "message": message, "login_path": SHARE_LOGIN_PATH}
        return coded_http_error(401, detail, code=exc.code)
    status = 404 if isinstance(exc, KeyError) else 403
    return coded_http_error(status, message, code=exc.code)


_GUEST_ROUTE_PREFIXES = ("/api/review/", "/api/rec/", "/mcp/", "/r/", "/rec/", "/auth/")


def _is_guest_route_path(path: str) -> bool:
    return path.startswith(_GUEST_ROUTE_PREFIXES)


def _is_guest_request(request: Request) -> bool:
    return (
        is_relayed_request(request.headers)
        or _is_guest_route_path(request.url.path)
        or not _is_host(request)
    )


async def guard_exception_handler(request: Request, exc: Exception) -> Response:
    """App-wide: an auth guard's refusal leaves as ``guard_http_error``."""
    assert isinstance(exc, GuardRefusal)
    for_guest = is_relayed_request(request.headers) or _is_guest_route_path(request.url.path)
    return await http_exception_response(request, guard_http_error(exc, for_guest=for_guest))


async def project_busy_exception_handler(request: Request, exc: Exception) -> Response:
    """The one busy mapping: a lock ``Timeout``, busy transcript context, or quiescing workspace becomes 503 ``project_busy``.

    Installed on the FastAPI app (``app.add_exception_handler``), so routes do not catch
    ``Timeout`` themselves (#488, #1810). The text is fixed and never names the lock path.
    Starlette only calls a handler registered on a class with an instance of it; the assert
    documents that and narrows the type. Busy answers are never cached.
    """
    assert isinstance(exc, (Timeout, TranscriptContextBusyError, WorkspaceQuiescingError))
    if _is_guest_request(request):
        message = guest_message_for_code(PROJECT_BUSY_CODE)
    elif isinstance(exc, (TranscriptContextBusyError, WorkspaceQuiescingError)):
        message = str(exc)
    else:
        message = busy_message(exc)
    return await http_exception_response(
        request, coded_http_error(503, message, code=PROJECT_BUSY_CODE, headers=NO_STORE)
    )


AskedToPlay = Annotated[
    bool, Query(description="The guest asked to play: fetch freed originals back first")
]
PlayPress = Annotated[
    str | None,
    Query(
        pattern=PLAY_ID_PATTERN,
        description="A new id for each Play press, kept when the page resends the request",
    ),
]


def source_restoring_error(exc: SourceRestoringError, *, for_guest: bool = False) -> HTTPException:
    """503 ``source_restoring`` with ``Retry-After``: freed originals are downloading.

    The host also gets the job to follow and cancel.
    """
    headers = {**NO_STORE, "Retry-After": RESTORING_RETRY_AFTER_SEC}
    if exc.job_id is not None and not for_guest:
        headers[RESTORE_JOB_HEADER] = exc.job_id
    return coded_http_error(
        503,
        exc.guest_message() if for_guest else str(exc),
        code=exc.code,
        headers=headers,
    )


async def source_restoring_exception_handler(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, SourceRestoringError)
    return await http_exception_response(
        request, source_restoring_error(exc, for_guest=_is_guest_request(request))
    )


async def source_released_exception_handler(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, SourceReleasedError)
    message = exc.guest_message() if _is_guest_request(request) else str(exc)
    return await http_exception_response(
        request, coded_http_error(404, message, code=exc.code, headers=NO_STORE)
    )


async def project_unreadable_exception_handler(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, (ProjectUnreadableError, WorkspaceAuthorityError))
    message = guest_message_for_code(exc.code) if _is_guest_request(request) else str(exc)
    return await http_exception_response(
        request, coded_http_error(500, message, code=exc.code, headers=NO_STORE)
    )


async def stale_workspace_exception_handler(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, StaleWorkspaceError)
    message = guest_message_for_code(exc.code) if _is_guest_request(request) else str(exc)
    return await http_exception_response(
        request, coded_http_error(404, message, code=exc.code, headers=NO_STORE)
    )


async def project_version_exception_handler(request: Request, exc: Exception) -> Response:
    assert isinstance(exc, (ProjectVersionNewerError, ProjectVersionUnsupportedError))
    message = guest_message_for_code(exc.code) if _is_guest_request(request) else str(exc)
    return await http_exception_response(
        request, coded_http_error(400, message, code=exc.code, headers=NO_STORE)
    )


@dataclass(frozen=True)
class CredentialSources:
    """Where a route reads the owner's token: the ``X-Podcast-Token`` header, then these query keys."""

    header: bool = True
    query: tuple[str, ...] = ("token",)


OWNER_API = CredentialSources(query=())
MEDIA_QUERY = CredentialSources()
SOCKET_QUERY = CredentialSources(header=False)
PAGE_TOKEN_PARAM = "session_token"
PAGE_QUERY = CredentialSources(header=False, query=(PAGE_TOKEN_PARAM,))

TOKEN_HEADER = "X-Podcast-Token"


def host_credential(
    connection: HTTPConnection,
    sources: CredentialSources = OWNER_API,
    *,
    body_token: str | None = None,
) -> HostCredential:
    """The credential this request presents as the owner, from the one place that reads it.

    Every owner route, page and socket asks here. A host whose loopback is trusted reads the
    shared token from the first of *sources* that carries one, then from *body_token*. A host
    whose loopback is not trusted reads only the browser session cookie, whatever else the
    request carries.
    """
    if not host_platform.current().loopback_is_trusted:
        return HostCredential(session=_session_is_live(connection))
    token = next((v for key in sources.query if (v := connection.query_params.get(key))), None)
    if not token and sources.header:
        token = connection.headers.get(TOKEN_HEADER)
    return HostCredential(token=token or body_token or None)


def _session_is_live(connection: HTTPConnection) -> bool:
    sessions = getattr(connection.app.state, "host_sessions", None)
    return sessions is not None and sessions.is_live(connection.cookies.get(SESSION_COOKIE))


def page_credential_query(request: Request) -> dict[str, str]:
    """The page-link credential a recovery link must carry forward: ``{}`` when the request has none."""
    token = host_credential(request, PAGE_QUERY).token
    return {PAGE_TOKEN_PARAM: token} if token else {}


def untrusted_without_session(request: Request) -> bool:
    """True on a host whose loopback is not trusted when the request has no live owner session."""
    return not host_platform.current().loopback_is_trusted and not host_credential(request).session


def _is_host(request: Request) -> bool:
    credential = host_credential(request)
    return authorize_host(
        peer_host=peer_host(request),
        token=credential.token,
        session=credential.session,
        relayed=is_relayed_request(request.headers),
    ).allowed


async def host_setup_exception_handler(request: Request, exc: Exception) -> Response:
    """App-wide fallback: a host file or folder that can't be used becomes HTTP 500 with the refusal.

    Covers every ``HostSetupError`` (the share registry and the review artifacts folder are not
    private) and a pipeline defaults file with a mistake.

    The host reads the message with its path and fix; any other caller (a relayed share guest)
    reads the refusal's guest message, like every refusal a guest sees (``util/tool_refusal.py``).
    """
    assert isinstance(exc, HostSetupError | DefaultsFileError)
    refusal = tool_refusal(exc, for_guest=_is_guest_request(request))
    assert refusal is not None
    return await http_exception_response(
        request, coded_http_error(500, refusal.message, code=refusal.code)
    )


async def model_missing_exception_handler(request: Request, exc: Exception) -> Response:
    """App-wide: an action that needs a model that is not installed becomes 409 ``model_needed``.

    The host reads the model's fields to offer the download; any other caller (a relayed share
    guest) reads only the guest copy, with no model, command or size.
    """
    assert isinstance(exc, ModelMissing)
    host = not _is_guest_request(request)
    refusal = tool_refusal(exc, for_guest=not host)
    assert refusal is not None
    detail = {"detail": refusal.message, **(refusal.extra or {})} if host else refusal.message
    return await http_exception_response(
        request, coded_http_error(409, detail, code=refusal.code, headers=NO_STORE)
    )


def peer_host(request: Request) -> str | None:
    if request.client:
        return request.client.host
    return None


def require_authz(
    request: Request,
    *,
    client_id: str | None = None,
    role: str | None = None,
    body_token: str | None = None,
) -> None:
    """Session-sync gate for a viewer, agent or editor client; raises ``AccessDeniedError`` when denied."""
    credential = host_credential(request, body_token=body_token)
    decision = authorize_client(
        client_id=client_id or "anonymous",
        role=role or "viewer",
        peer_host=peer_host(request),
        token=credential.token,
        session=credential.session,
        relayed=is_relayed_request(request.headers),
    )
    if not decision.allowed:
        raise AccessDeniedError(decision.reason, code="authz_denied")


def require_host(
    request: Request,
    *,
    sources: CredentialSources = OWNER_API,
    client_id: str = "host",
) -> None:
    """Host-role gate for owner GUI routes (#393); raises ``AccessDeniedError`` when denied."""
    credential = host_credential(request, sources)
    decision = authorize_host(
        client_id=client_id,
        peer_host=peer_host(request),
        token=credential.token,
        session=credential.session,
        relayed=is_relayed_request(request.headers),
    )
    if not decision.allowed:
        raise AccessDeniedError(decision.reason, code="authz_denied")


async def studio_actor(request: Request) -> AsyncIterator[None]:
    raw_agent = request.headers.get(AGENT_HEADER)
    if raw_agent and raw_agent.strip():
        actor: HostPerson | HostAgent = HostAgent(parse_agent_slug(raw_agent), "http-agent")
    else:
        actor = STUDIO_PERSON
    with acting_as(actor):
        yield


def host_gate(request: Request, _actor: None = Depends(studio_actor)) -> None:
    """``require_host`` as an include-time dependency."""
    require_host(request)


def media_host_gate(request: Request, _actor: None = Depends(studio_actor)) -> None:
    """``require_host`` as a route dependency for browser ``<audio>``/media URLs: header or ``token`` query."""
    require_host(request, sources=MEDIA_QUERY)


def host_gate_for_client(
    request: Request, client_id: str = Query("viewer"), _actor: None = Depends(studio_actor)
) -> None:
    """``require_host`` as a route dependency for the comment routes: ``client_id`` query, header token only."""
    require_host(request, client_id=client_id, sources=OWNER_API)


def dev_only(request: Request, *, enabled: bool) -> bool:
    """Return True only when an opt-in dev flag is enabled on a direct loopback request."""
    host = peer_host(request)
    return bool(
        enabled and host and is_loopback_host(host) and not is_relayed_request(request.headers)
    )


def is_loopback_peer(request: Request) -> bool:
    """Whether the request came straight from this computer. No peer address counts as no."""
    host = peer_host(request)
    return host is not None and is_loopback_host(host.removeprefix("::ffff:"))


def require_loopback_peer(
    request: Request, refusal: str = REVEAL_REFUSED, *, code: str = "reveal_not_allowed"
) -> None:
    """Refuse any peer that is not this computer (403 *code*, a reveal's by default).

    Stricter than the project-switch gate: a request with no peer address is refused too,
    because the file manager opens on the machine that runs the server.
    """
    if not is_loopback_peer(request):
        raise coded_http_error(403, refusal, code=code)


def host_pick(
    request: Request,
    ask: Callable[[], HostPickResult],
    answer: Callable[[HostPickResult], dict[str, object]],
) -> dict[str, object]:
    """The wire answer of an OS dialog on this computer; one is open at a time.

    *answer* words what was chosen. Only a loopback peer may ask, since it opens here.
    """
    require_loopback_peer(
        request, "The file window opens only on the computer that runs ShareCut Studio."
    )
    if not HOST_PICK_LOCK.acquire(blocking=False):
        raise coded_http_error(409, "A file dialog is already open", code="file_dialog_open")
    try:
        result = ask()
    finally:
        HOST_PICK_LOCK.release()
    if result.unavailable:
        return {"unavailable": True, "detail": result.detail}
    if result.cancelled or not (result.path or result.paths):
        return {"cancelled": True, **({"detail": result.detail} if result.detail else {})}
    return answer(result)


def refuse_relayed(request: Request) -> None:
    """Deny a relay-tunneled request on an owner route that a ticket, not a token, opens."""
    if is_relayed_request(request.headers):
        decision = authorize_host(relayed=True)
        raise AccessDeniedError(decision.reason, code="authz_denied")


def resolve_project(path: str, request: Request | WebSocket | None = None) -> Path:
    """Resolve *path* and optionally pin to ``app.state.served_project``.

    *request* may be a FastAPI ``Request`` or Starlette ``WebSocket`` (both expose
    ``.app``). When the GUI was started with ``--project``, other paths are 403.
    """
    try:
        project_path = Path(path).expanduser().resolve()
        exists = project_path.is_file()
    except ValueError as exc:
        raise coded_http_error(
            400, f"project path is not valid UTF-8: {path!a}", code="project_path_invalid"
        ) from exc
    if not exists:
        raise coded_http_error(
            404, f"Project not found: {project_path}", code=PROJECT_NOT_FOUND_CODE
        )
    try:
        ensure_utf8_path(project_path)
    except ValueError as exc:
        raise coded_exception_error(400, exc, code="project_path_invalid") from exc
    if request is not None:
        served = getattr(request.app.state, "served_project", None)
        if served is not None and project_path != Path(served).resolve():
            raise coded_http_error(
                403,
                "project path not allowed for this server instance",
                code="project_path_not_allowed",
            )
    return project_path
