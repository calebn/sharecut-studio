"""Guest auth routes: Google/GitHub OIDC, magic link, password, passkeys."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from podcast_mcp import settings
from podcast_mcp.gui.response_schemas_host import (
    AgentCredentialResponse,
    AuthLoginOptionsResponse,
    AuthLogoutResponse,
    AuthMagicLinkResponse,
    AuthMeResponse,
    AuthProvidersResponse,
    AuthSessionResponse,
    PasskeyLoginBeginResponse,
    PasskeyRegisterBeginResponse,
    PasskeyRegisterFinishResponse,
)
from podcast_mcp.gui.routes.deps import coded_http_error, dev_only, peer_host
from podcast_mcp.gui.routes.guest_errors import guest_boundary
from podcast_mcp.services.remote_mcp import get_host_limiters, host_rate_limit_enabled
from podcast_mcp.services.share_auth import (
    SESSION_COOKIE,
    AgentCredentialResult,
    AuthFlowError,
    AuthLoginOptionsView,
    AuthLogoutView,
    AuthMagicLinkResult,
    AuthMeView,
    AuthProvidersView,
    AuthSessionResult,
    PasskeyLoginBeginOptions,
    PasskeyRegisterBeginOptions,
    PasskeyRegisterFinishResult,
    auth_login_options_view,
    auth_providers_view,
    begin_authentication,
    begin_registration,
    complete_magic_link_login,
    complete_oidc_login,
    complete_passkey_login,
    complete_passkey_registration,
    create_magic_link_result,
    exchange_code,
    get_identity_store,
    login_password_session,
    logout_session,
    mint_user_agent_credential,
    normalize_login_email,
    register_password_session,
    require_session_user,
    start_oidc_login,
)
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.rate_limit_http import rate_limited_error
from podcast_mcp.util.safe_redirect import safe_next_path

log = logging.getLogger(__name__)
router = APIRouter(tags=["auth"])

_OAUTH_STATE_COOKIE = "podcast_oauth_state"
_OAUTH_VERIFIER_COOKIE = "podcast_oauth_verifier"
_OAUTH_PROVIDER_COOKIE = "podcast_oauth_provider"
_OAUTH_NEXT_COOKIE = "podcast_oauth_next"


class PasswordLoginRequest(BaseModel):
    email: str
    password: str


class PasswordRegisterRequest(BaseModel):
    email: str
    password: str
    display_name: str | None = None


class MagicLinkRequest(BaseModel):
    email: str
    share_token: str | None = None
    next: str | None = None


class PasskeyRegisterFinish(BaseModel):
    credential_id: str
    public_key_b64: str
    challenge: str
    attestation_object: str | None = None
    client_data_json: str | None = None


class PasskeyAuthBegin(BaseModel):
    email: str | None = None


class PasskeyAuthFinish(BaseModel):
    credential_id: str
    challenge: str
    authenticator_data: str | None = None
    client_data_json: str | None = None
    signature: str | None = None
    sign_count: int = 0


class AgentCredentialRequest(BaseModel):
    share_token: str
    ttl_hours: int | None = Field(default=24 * 30, ge=1)


def _limit_auth(limiter: str, key: str | None) -> None:
    if not host_rate_limit_enabled():
        return
    decision = getattr(get_host_limiters(), limiter).allow(key or "unknown")
    if not decision.allowed:
        raise rate_limited_error(decision)


def _secure_cookie() -> bool:
    return settings.text("PODCAST_AUTH_COOKIE_SECURE") in {
        "1",
        "true",
        "yes",
    }


def _set_session_cookie(response: Response, raw: str) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        raw,
        httponly=True,
        samesite="lax",
        secure=_secure_cookie(),
        max_age=60 * 60 * 24 * 14,
        path="/",
    )


def _set_oauth_flow_cookie(response: Response, name: str, value: str) -> None:
    response.set_cookie(
        name,
        value,
        httponly=True,
        samesite="lax",
        secure=_secure_cookie(),
        max_age=600,
        path="/",
    )


def _clear_oauth_cookies(response: Response) -> None:
    for name in (
        _OAUTH_STATE_COOKIE,
        _OAUTH_VERIFIER_COOKIE,
        _OAUTH_PROVIDER_COOKIE,
        _OAUTH_NEXT_COOKIE,
    ):
        response.delete_cookie(name, path="/")


@contextmanager
def _auth_errors() -> Iterator[None]:
    """Translate ``AuthFlowError`` refusals into coded HTTP responses."""
    try:
        yield
    except AuthFlowError as exc:
        raise coded_http_error(exc.status, str(exc), code=exc.code) from exc


@router.get("/auth/providers", response_model=AuthProvidersResponse)
def auth_providers() -> AuthProvidersView:
    return auth_providers_view()


@router.get("/auth/me", response_model=AuthMeResponse)
def auth_me(request: Request) -> AuthMeView:
    with _auth_errors():
        user = require_session_user(
            get_identity_store(),
            request.cookies.get(SESSION_COOKIE),
            authorization=request.headers.get("authorization"),
        )
    return {"user": user}


@router.post("/auth/logout", response_model=AuthLogoutResponse)
def auth_logout(request: Request, response: Response) -> AuthLogoutView:
    out = logout_session(get_identity_store(), request.cookies.get(SESSION_COOKIE))
    response.delete_cookie(SESSION_COOKIE, path="/")
    return out


@router.get("/auth/login/{provider}")
def auth_login_start(provider: str, next: str | None = None) -> RedirectResponse:
    with _auth_errors():
        challenge = start_oidc_login(provider)
    response = RedirectResponse(challenge.url, status_code=302)
    _set_oauth_flow_cookie(response, _OAUTH_STATE_COOKIE, challenge.state)
    _set_oauth_flow_cookie(response, _OAUTH_VERIFIER_COOKIE, challenge.verifier)
    _set_oauth_flow_cookie(response, _OAUTH_PROVIDER_COOKIE, challenge.provider)
    if next:
        _set_oauth_flow_cookie(response, _OAUTH_NEXT_COOKIE, safe_next_path(next))
    return response


@router.get("/auth/callback/{provider}")
def auth_callback(
    provider: str,
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> Response:
    nxt = safe_next_path(request.cookies.get(_OAUTH_NEXT_COOKIE))
    with _auth_errors():
        session = complete_oidc_login(
            get_identity_store(),
            provider=provider,
            code=code,
            state=state,
            error=error,
            expect_state=request.cookies.get(_OAUTH_STATE_COOKIE),
            verifier=request.cookies.get(_OAUTH_VERIFIER_COOKIE),
            cookie_provider=request.cookies.get(_OAUTH_PROVIDER_COOKIE),
            exchange_fn=exchange_code,
        )
    response = RedirectResponse(nxt, status_code=302)
    _set_session_cookie(response, session)
    _clear_oauth_cookies(response)
    return response


@router.post("/auth/password/register", response_model=AuthSessionResponse)
def auth_password_register(body: PasswordRegisterRequest, response: Response) -> AuthSessionResult:
    with _auth_errors():
        result = register_password_session(
            get_identity_store(),
            email=body.email,
            password=body.password,
            display_name=body.display_name,
        )
    _set_session_cookie(response, result["session"])
    return result


@router.post("/auth/password/login", response_model=AuthSessionResponse)
def auth_password_login(
    body: PasswordLoginRequest, request: Request, response: Response
) -> AuthSessionResult:
    _limit_auth("auth_password_login", peer_host(request))
    _limit_auth("auth_password_account", short_digest(normalize_login_email(body.email), length=64))
    with _auth_errors():
        result = login_password_session(
            get_identity_store(), email=body.email, password=body.password
        )
    _set_session_cookie(response, result["session"])
    return result


@router.post("/auth/magic-link", response_model=AuthMagicLinkResponse)
def auth_magic_link(body: MagicLinkRequest, request: Request) -> AuthMagicLinkResult:
    _limit_auth("auth_magic_request", peer_host(request))
    _limit_auth("auth_magic_email", normalize_login_email(body.email))
    show_link = dev_only(request, enabled=settings.value("PODCAST_MAGIC_LINK_PRINT", "0") == "1")
    with guest_boundary(log, "magic link"):
        result = create_magic_link_result(
            get_identity_store(),
            email=body.email,
            share_token=body.share_token,
            next_path=body.next,
            base_origin=str(request.base_url),
            show_link=show_link,
        )
    if show_link and result["dev_link"] is not None:
        print(f"PODCAST_MAGIC_LINK {body.email} {result['dev_link']}", flush=True)
    return result


@router.get("/auth/magic-link/consume")
def auth_magic_consume(
    token: str, request: Request, response: Response, next: str = "/"
) -> RedirectResponse:
    _limit_auth("auth_magic_consume", peer_host(request))
    with _auth_errors():
        outcome = complete_magic_link_login(get_identity_store(), token=token, fallback_next=next)
    redirect = RedirectResponse(outcome.redirect_to, status_code=302)
    _set_session_cookie(redirect, outcome.session)
    return redirect


@router.post("/auth/passkey/register/begin", response_model=PasskeyRegisterBeginResponse)
def passkey_register_begin(request: Request) -> PasskeyRegisterBeginOptions:
    store = get_identity_store()
    with _auth_errors():
        user = require_session_user(store, request.cookies.get(SESSION_COOKIE))
    return begin_registration(store, user)


@router.post("/auth/passkey/register/finish", response_model=PasskeyRegisterFinishResponse)
def passkey_register_finish(
    body: PasskeyRegisterFinish, request: Request
) -> PasskeyRegisterFinishResult:
    store = get_identity_store()
    with _auth_errors():
        user = require_session_user(store, request.cookies.get(SESSION_COOKIE))
        return complete_passkey_registration(
            store,
            user,
            credential_id=body.credential_id,
            public_key_b64=body.public_key_b64,
            challenge=body.challenge,
            attestation_object=body.attestation_object,
            client_data_json=body.client_data_json,
        )


@router.post("/auth/passkey/login/begin", response_model=PasskeyLoginBeginResponse)
def passkey_login_begin(body: PasskeyAuthBegin, request: Request) -> PasskeyLoginBeginOptions:
    _limit_auth("auth_passkey_begin", peer_host(request))
    return begin_authentication(get_identity_store(), email=body.email)


@router.post("/auth/passkey/login/finish", response_model=AuthSessionResponse)
def passkey_login_finish(
    body: PasskeyAuthFinish, request: Request, response: Response
) -> AuthSessionResult:
    _limit_auth("auth_passkey_finish", peer_host(request))
    with _auth_errors():
        result = complete_passkey_login(
            get_identity_store(),
            credential_id=body.credential_id,
            challenge=body.challenge,
            authenticator_data=body.authenticator_data,
            client_data_json=body.client_data_json,
            signature=body.signature,
            sign_count=body.sign_count,
        )
    _set_session_cookie(response, result["session"])
    return result


@router.post("/auth/agent-credential", response_model=AgentCredentialResponse)
def mint_agent_credential(body: AgentCredentialRequest, request: Request) -> AgentCredentialResult:
    """Mint a user-bound agent token for Restricted share MCP (same role/ACL)."""
    _limit_auth("auth_agent_credential", peer_host(request))
    with guest_boundary(log, "agent credential"), _auth_errors():
        return mint_user_agent_credential(
            get_identity_store(),
            cookie_token=request.cookies.get(SESSION_COOKIE),
            share_token=body.share_token,
            ttl_hours=body.ttl_hours,
        )


@router.get("/auth/login", response_model=AuthLoginOptionsResponse)
def auth_login_page() -> AuthLoginOptionsView:
    """Machine-readable login options (SPA can render buttons)."""
    return auth_login_options_view()
