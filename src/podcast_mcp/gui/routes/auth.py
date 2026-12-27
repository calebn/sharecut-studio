"""Guest auth routes: Google/GitHub OIDC, magic link, password, passkeys."""

from __future__ import annotations

import logging
import secrets
from typing import Any
from urllib.parse import urlencode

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
    PasskeyLoginBeginOptions,
    PasskeyRegisterBeginOptions,
    PasskeyRegisterFinishResult,
    authorization_url,
    begin_authentication,
    begin_registration,
    exchange_code,
    finish_authentication,
    finish_registration,
    get_identity_store,
    make_pkce_pair,
    oauth_providers_available,
)
from podcast_mcp.util.coded_error import CodedError, guest_message_for_code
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


@router.get("/auth/providers", response_model=AuthProvidersResponse)
def auth_providers() -> dict[str, Any]:
    return {
        "providers": oauth_providers_available(),
        "password": True,
        "magic_link": True,
        "passkeys": True,
        "note": (
            "Apple Sign In is a later follow-on. MCP SDK OAuth is not used as the document ACL."
        ),
    }


@router.get("/auth/me", response_model=AuthMeResponse)
def auth_me(request: Request) -> dict[str, Any]:
    store = get_identity_store()
    raw = request.cookies.get(SESSION_COOKIE)
    user = store.resolve_session(raw)
    if not user:
        bearer = request.headers.get("authorization") or ""
        if bearer.lower().startswith("bearer "):
            user = store.resolve_session(bearer.split(None, 1)[1].strip())
    if not user:
        raise coded_http_error(
            401, guest_message_for_code("sign_in_required"), code="sign_in_required"
        )
    return {"user": user}


@router.post("/auth/logout", response_model=AuthLogoutResponse)
def auth_logout(request: Request, response: Response) -> dict[str, Any]:
    store = get_identity_store()
    raw = request.cookies.get(SESSION_COOKIE)
    if raw:
        store.revoke_session(raw)
    response.delete_cookie(SESSION_COOKIE, path="/")
    return {"ok": True}


@router.get("/auth/login/{provider}")
def auth_login_start(provider: str, next: str | None = None) -> RedirectResponse:
    if provider not in {"google", "github"}:
        raise coded_http_error(
            404, guest_message_for_code("auth_provider_unknown"), code="auth_provider_unknown"
        )
    state = secrets.token_urlsafe(24)
    verifier, challenge = make_pkce_pair()
    try:
        url, _cfg = authorization_url(provider, state=state, code_challenge=challenge)
    except RuntimeError as exc:
        log.warning("oauth provider unavailable (%s): %s", provider, exc)
        raise coded_http_error(
            503,
            guest_message_for_code("oauth_provider_unavailable"),
            code="oauth_provider_unavailable",
        ) from exc
    response = RedirectResponse(url, status_code=302)
    _set_oauth_flow_cookie(response, _OAUTH_STATE_COOKIE, state)
    _set_oauth_flow_cookie(response, _OAUTH_VERIFIER_COOKIE, verifier)
    _set_oauth_flow_cookie(response, _OAUTH_PROVIDER_COOKIE, provider)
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
    if error:
        log.warning("oauth callback error for %s: %r", provider, error)
        raise coded_http_error(
            400, guest_message_for_code("oauth_provider_error"), code="oauth_provider_error"
        )
    if not code or not state:
        raise coded_http_error(
            400,
            guest_message_for_code("oauth_callback_incomplete"),
            code="oauth_callback_incomplete",
        )
    if provider not in {"google", "github"}:
        raise coded_http_error(
            404, guest_message_for_code("auth_provider_unknown"), code="auth_provider_unknown"
        )
    expect_state = request.cookies.get(_OAUTH_STATE_COOKIE)
    verifier = request.cookies.get(_OAUTH_VERIFIER_COOKIE)
    cookie_provider = request.cookies.get(_OAUTH_PROVIDER_COOKIE)
    nxt = safe_next_path(request.cookies.get(_OAUTH_NEXT_COOKIE))
    if not expect_state or not verifier or state != expect_state or cookie_provider != provider:
        raise coded_http_error(
            400, guest_message_for_code("oauth_state_invalid"), code="oauth_state_invalid"
        )
    try:
        profile = exchange_code(provider, code=code, code_verifier=verifier)
    except Exception as exc:
        log.warning("oauth exchange failed: %s", exc, exc_info=True)
        raise coded_http_error(
            400, guest_message_for_code("oauth_exchange_failed"), code="oauth_exchange_failed"
        ) from exc
    if not profile.get("sub") or not profile.get("email"):
        raise coded_http_error(
            400, guest_message_for_code("oauth_email_missing"), code="oauth_email_missing"
        )
    store = get_identity_store()
    user = store.upsert_user_from_oidc(
        provider=provider,
        subject=str(profile["sub"]),
        email=str(profile["email"]),
        email_verified=bool(profile.get("email_verified", True)),
        display_name=str(profile.get("display_name") or "") or None,
    )
    session = store.create_session(user["id"])
    response = RedirectResponse(nxt, status_code=302)
    _set_session_cookie(response, session)
    _clear_oauth_cookies(response)
    return response


@router.post("/auth/password/register", response_model=AuthSessionResponse)
def auth_password_register(body: PasswordRegisterRequest, response: Response) -> dict[str, Any]:
    store = get_identity_store()
    if len(body.password) < 8:
        raise coded_http_error(
            400, guest_message_for_code("password_too_short"), code="password_too_short"
        )
    user, ok = store.register_email_password(
        body.email,
        body.password,
        display_name=body.display_name,
    )
    session = store.create_registration_session(user["id"]) if ok else None
    if session is None:
        raise coded_http_error(409, guest_message_for_code("account_exists"), code="account_exists")
    _set_session_cookie(response, session)
    return {"user": store.get_user(user["id"]), "session": session}


@router.post("/auth/password/login", response_model=AuthSessionResponse)
def auth_password_login(
    body: PasswordLoginRequest, request: Request, response: Response
) -> dict[str, Any]:
    _limit_auth("auth_password_login", peer_host(request))
    email = body.email.strip().lower()
    _limit_auth("auth_password_account", short_digest(email, length=64))
    store = get_identity_store()
    user = store.verify_email_password(email, body.password)
    if not user:
        raise coded_http_error(
            401, guest_message_for_code("invalid_credentials"), code="invalid_credentials"
        )
    session = store.create_session(user["id"])
    _set_session_cookie(response, session)
    return {"user": user, "session": session}


@router.post("/auth/magic-link", response_model=AuthMagicLinkResponse)
def auth_magic_link(body: MagicLinkRequest, request: Request) -> dict[str, Any]:
    _limit_auth("auth_magic_request", peer_host(request))
    _limit_auth("auth_magic_email", body.email.strip().lower())
    with guest_boundary(log, "magic link"):
        store = get_identity_store()
        raw = store.create_magic_link(body.email, share_token=body.share_token)
    show_link = dev_only(request, enabled=settings.value("PODCAST_MAGIC_LINK_PRINT", "0") == "1")
    origin = str(request.base_url).rstrip("/")
    q = urlencode({"token": raw, "next": safe_next_path(body.next)})
    link = f"{origin}/auth/magic-link/consume?{q}"
    if show_link:
        log.info("magic link for %s: %s", body.email, link)
        print(f"PODCAST_MAGIC_LINK {body.email} {link}", flush=True)
    return {
        "ok": True,
        "email": body.email.strip().lower(),
        "dev_link": link if show_link else None,
    }


@router.get("/auth/magic-link/consume")
def auth_magic_consume(
    token: str, request: Request, response: Response, next: str = "/"
) -> RedirectResponse:
    _limit_auth("auth_magic_consume", peer_host(request))
    store = get_identity_store()
    result = store.consume_magic_link(token)
    user = result.get("user") if result else None
    if user is None:
        raise coded_http_error(
            400, guest_message_for_code("magic_link_invalid"), code="magic_link_invalid"
        )
    session = store.create_session(user["id"])
    dest = safe_next_path(next)
    share_token = result.get("share_token") if result else None
    if share_token:
        dest = f"/r/{share_token}"
    redirect = RedirectResponse(dest, status_code=302)
    _set_session_cookie(redirect, session)
    return redirect


@router.post("/auth/passkey/register/begin", response_model=PasskeyRegisterBeginResponse)
def passkey_register_begin(request: Request) -> PasskeyRegisterBeginOptions:
    store = get_identity_store()
    raw = request.cookies.get(SESSION_COOKIE)
    user = store.resolve_session(raw)
    if not user:
        raise coded_http_error(
            401, guest_message_for_code("sign_in_required"), code="sign_in_required"
        )
    return begin_registration(store, user)


@router.post("/auth/passkey/register/finish", response_model=PasskeyRegisterFinishResponse)
def passkey_register_finish(
    body: PasskeyRegisterFinish, request: Request
) -> PasskeyRegisterFinishResult:
    store = get_identity_store()
    user = store.resolve_session(request.cookies.get(SESSION_COOKIE))
    if not user:
        raise coded_http_error(
            401, guest_message_for_code("sign_in_required"), code="sign_in_required"
        )
    try:
        return finish_registration(
            store,
            user,
            credential_id=body.credential_id,
            public_key_b64=body.public_key_b64,
            challenge=body.challenge,
            attestation_object=body.attestation_object,
            client_data_json=body.client_data_json,
        )
    except ValueError as exc:
        code = exc.code if isinstance(exc, CodedError) else "passkey_invalid"
        status = 503 if code == "passkey_verification_unavailable" else 400
        log.warning("passkey registration failed (%s): %s", code, exc)
        raise coded_http_error(status, guest_message_for_code(code), code=code) from exc


@router.post("/auth/passkey/login/begin", response_model=PasskeyLoginBeginResponse)
def passkey_login_begin(body: PasskeyAuthBegin, request: Request) -> PasskeyLoginBeginOptions:
    _limit_auth("auth_passkey_begin", peer_host(request))
    return begin_authentication(get_identity_store(), email=body.email)


@router.post("/auth/passkey/login/finish", response_model=AuthSessionResponse)
def passkey_login_finish(
    body: PasskeyAuthFinish, request: Request, response: Response
) -> dict[str, Any]:
    _limit_auth("auth_passkey_finish", peer_host(request))
    store = get_identity_store()
    try:
        user = finish_authentication(
            store,
            credential_id=body.credential_id,
            challenge=body.challenge,
            authenticator_data=body.authenticator_data,
            client_data_json=body.client_data_json,
            signature=body.signature,
            sign_count=body.sign_count,
        )
    except ValueError as exc:
        code = exc.code if isinstance(exc, CodedError) else "passkey_invalid"
        status = 503 if code == "passkey_verification_unavailable" else 400
        log.warning("passkey login failed (%s): %s", code, exc)
        raise coded_http_error(status, guest_message_for_code(code), code=code) from exc
    session = store.create_session(user["id"])
    _set_session_cookie(response, session)
    return {"user": user, "session": session}


@router.post("/auth/agent-credential", response_model=AgentCredentialResponse)
def mint_agent_credential(body: AgentCredentialRequest, request: Request) -> dict[str, Any]:
    """Mint a user-bound agent token for Restricted share MCP (same role/ACL)."""
    _limit_auth("auth_agent_credential", peer_host(request))
    with guest_boundary(log, "agent credential"):
        store = get_identity_store()
        user = store.resolve_session(request.cookies.get(SESSION_COOKIE))
        if not user:
            raise coded_http_error(
                401, guest_message_for_code("sign_in_required"), code="sign_in_required"
            )
        acl = store.acl_allows(body.share_token, user["id"])
        if acl is None:
            raise coded_http_error(
                403, guest_message_for_code("share_acl_denied"), code="share_acl_denied"
            )
        raw = store.mint_agent_credential(body.share_token, user["id"], ttl_hours=body.ttl_hours)
    return {
        "token": raw,
        "share_token": body.share_token,
        "role": acl["role"],
        "authorization": f"Bearer {raw}",
        "note": (
            "Use this Bearer on /mcp/{share_token}/mcp for Restricted shares; "
            "coolname alone is insufficient."
        ),
    }


@router.get("/auth/login", response_model=AuthLoginOptionsResponse)
def auth_login_page() -> dict[str, Any]:
    """Machine-readable login options (SPA can render buttons)."""
    return {
        "providers": oauth_providers_available(),
        "paths": {
            "google": "/auth/login/google",
            "github": "/auth/login/github",
            "password": "/auth/password/login",
            "magic_link": "/auth/magic-link",
            "passkey": "/auth/passkey/login/begin",
        },
    }
