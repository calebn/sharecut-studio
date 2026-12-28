"""Identity, OAuth, password, magic-link, passkey, and agent-credential orchestration."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlencode

from podcast_mcp.services.share_auth.oauth_credentials import oauth_providers_available
from podcast_mcp.services.share_auth.oauth_flow import authorization_url, make_pkce_pair
from podcast_mcp.services.share_auth.passkeys import finish_authentication, finish_registration
from podcast_mcp.services.share_auth.results import (
    AgentCredentialResult,
    AuthLoginOptionsView,
    AuthLogoutView,
    AuthMagicLinkResult,
    AuthProvidersView,
    AuthSessionResult,
    OAuthUserProfile,
    PasskeyRegisterFinishResult,
    ShareUserRecord,
)
from podcast_mcp.services.share_auth.store import ShareIdentityStore
from podcast_mcp.util.coded_error import CodedError, guest_message_for_code
from podcast_mcp.util.safe_redirect import safe_next_path

log = logging.getLogger(__name__)

OAUTH_PROVIDERS = frozenset({"google", "github"})
_MIN_PASSWORD_CHARS = 8
_PROVIDERS_NOTE = (
    "Apple Sign In is a later follow-on. MCP SDK OAuth is not used as the document ACL."
)
_AGENT_CREDENTIAL_NOTE = (
    "Use this Bearer on /mcp/{share_token}/mcp for Restricted shares; "
    "coolname alone is insufficient."
)


class AuthFlowError(CodedError):
    """Auth flow refusal carrying an HTTP status and approved guest message."""

    def __init__(self, status: int, message: str, *, code: str) -> None:
        super().__init__(message, code=code)
        self.status = status


def _auth_error(status: int, code: str) -> AuthFlowError:
    return AuthFlowError(status, guest_message_for_code(code), code=code)


@dataclass(frozen=True, slots=True)
class OidcStartChallenge:
    """Redirect URL and PKCE flow state to bind into short-lived HTTP cookies."""

    url: str
    state: str
    verifier: str
    provider: str


@dataclass(frozen=True, slots=True)
class MagicLinkConsumeOutcome:
    """Minted session token and validated post-login destination."""

    session: str
    redirect_to: str


def normalize_login_email(email: str) -> str:
    """Canonicalize an email address for rate-limiting and account lookup."""
    return email.strip().lower()


def auth_providers_view() -> AuthProvidersView:
    """Return the supported auth provider capability payload."""
    return {
        "providers": oauth_providers_available(),
        "password": True,
        "magic_link": True,
        "passkeys": True,
        "note": _PROVIDERS_NOTE,
    }


def auth_login_options_view() -> AuthLoginOptionsView:
    """Return machine-readable login options and endpoint paths."""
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


def require_session_user(
    store: ShareIdentityStore,
    cookie_token: str | None,
    *,
    authorization: str | None = None,
) -> ShareUserRecord:
    """Resolve the active session user from cookie or optional Bearer header."""
    user = store.resolve_session(cookie_token)
    if not user and authorization and authorization.lower().startswith("bearer "):
        user = store.resolve_session(authorization.split(None, 1)[1].strip())
    if not user:
        raise _auth_error(401, "sign_in_required")
    return user


def logout_session(store: ShareIdentityStore, cookie_token: str | None) -> AuthLogoutView:
    """Revoke any active session token and return logout confirmation."""
    if cookie_token:
        store.revoke_session(cookie_token)
    return {"ok": True}


def start_oidc_login(provider: str) -> OidcStartChallenge:
    """Validate OAuth provider and construct an authorization URL + PKCE challenge."""
    if provider not in OAUTH_PROVIDERS:
        raise _auth_error(404, "auth_provider_unknown")
    state = secrets.token_urlsafe(24)
    verifier, challenge = make_pkce_pair()
    try:
        url, _cfg = authorization_url(provider, state=state, code_challenge=challenge)
    except RuntimeError as exc:
        log.warning("oauth provider unavailable (%s): %s", provider, exc)
        raise _auth_error(503, "oauth_provider_unavailable") from exc
    return OidcStartChallenge(url=url, state=state, verifier=verifier, provider=provider)


def complete_oidc_login(
    store: ShareIdentityStore,
    *,
    provider: str,
    code: str | None,
    state: str | None,
    error: str | None,
    expect_state: str | None,
    verifier: str | None,
    cookie_provider: str | None,
    exchange_fn: Callable[..., OAuthUserProfile],
) -> str:
    """Validate OIDC callback state, exchange code, upsert user, and mint a session."""
    if error:
        log.warning("oauth callback error for %s: %r", provider, error)
        raise _auth_error(400, "oauth_provider_error")
    if not code or not state:
        raise _auth_error(400, "oauth_callback_incomplete")
    if provider not in OAUTH_PROVIDERS:
        raise _auth_error(404, "auth_provider_unknown")
    if not expect_state or not verifier or state != expect_state or cookie_provider != provider:
        raise _auth_error(400, "oauth_state_invalid")
    try:
        profile = exchange_fn(provider, code=code, code_verifier=verifier)
    except Exception as exc:
        log.warning("oauth exchange failed: %s", exc, exc_info=True)
        raise _auth_error(400, "oauth_exchange_failed") from exc
    if not profile.get("sub") or not profile.get("email"):
        raise _auth_error(400, "oauth_email_missing")
    user = store.upsert_user_from_oidc(
        provider=provider,
        subject=str(profile["sub"]),
        email=str(profile["email"]),
        email_verified=bool(profile.get("email_verified", True)),
        display_name=str(profile.get("display_name") or "") or None,
    )
    return store.create_session(user["id"])


def register_password_session(
    store: ShareIdentityStore,
    *,
    email: str,
    password: str,
    display_name: str | None = None,
) -> AuthSessionResult:
    """Validate password length, register account, and return user + session."""
    if len(password) < _MIN_PASSWORD_CHARS:
        raise _auth_error(400, "password_too_short")
    user, ok = store.register_email_password(email, password, display_name=display_name)
    session = store.create_registration_session(user["id"]) if ok else None
    if session is None:
        raise _auth_error(409, "account_exists")
    refreshed = store.get_user(user["id"])
    return {"user": refreshed if refreshed is not None else user, "session": session}


def login_password_session(
    store: ShareIdentityStore, *, email: str, password: str
) -> AuthSessionResult:
    """Verify email/password credentials and mint a session."""
    user = store.verify_email_password(normalize_login_email(email), password)
    if not user:
        raise _auth_error(401, "invalid_credentials")
    session = store.create_session(user["id"])
    return {"user": user, "session": session}


def create_magic_link_result(
    store: ShareIdentityStore,
    *,
    email: str,
    share_token: str | None,
    next_path: str | None,
    base_origin: str,
    show_link: bool,
) -> AuthMagicLinkResult:
    """Create a magic-link token and assemble the optional dev consume URL."""
    raw = store.create_magic_link(email, share_token=share_token)
    query = urlencode({"token": raw, "next": safe_next_path(next_path)})
    link = f"{base_origin.rstrip('/')}/auth/magic-link/consume?{query}"
    if show_link:
        log.info("magic link for %s: %s", email, link)
    return {
        "ok": True,
        "email": normalize_login_email(email),
        "dev_link": link if show_link else None,
    }


def complete_magic_link_login(
    store: ShareIdentityStore, *, token: str, fallback_next: str
) -> MagicLinkConsumeOutcome:
    """Consume a magic link, create a session, and choose redirect destination."""
    result = store.consume_magic_link(token)
    user = result.get("user") if result else None
    if user is None:
        raise _auth_error(400, "magic_link_invalid")
    session = store.create_session(user["id"])
    dest = safe_next_path(fallback_next)
    share_token = result.get("share_token") if result else None
    if share_token:
        dest = f"/r/{share_token}"
    return MagicLinkConsumeOutcome(session=session, redirect_to=dest)


def _passkey_flow_error(action: str, exc: ValueError) -> AuthFlowError:
    code = exc.code if isinstance(exc, CodedError) else "passkey_invalid"
    status = 503 if code == "passkey_verification_unavailable" else 400
    log.warning("passkey %s failed (%s): %s", action, code, exc)
    return _auth_error(status, code)


def complete_passkey_registration(
    store: ShareIdentityStore,
    user: ShareUserRecord,
    *,
    credential_id: str,
    public_key_b64: str,
    challenge: str,
    attestation_object: str | None,
    client_data_json: str | None,
) -> PasskeyRegisterFinishResult:
    """Verify WebAuthn registration response or raise an AuthFlowError."""
    try:
        return finish_registration(
            store,
            user,
            credential_id=credential_id,
            public_key_b64=public_key_b64,
            challenge=challenge,
            attestation_object=attestation_object,
            client_data_json=client_data_json,
        )
    except ValueError as exc:
        raise _passkey_flow_error("registration", exc) from exc


def complete_passkey_login(
    store: ShareIdentityStore,
    *,
    credential_id: str,
    challenge: str,
    authenticator_data: str | None,
    client_data_json: str | None,
    signature: str | None,
    sign_count: int,
) -> AuthSessionResult:
    """Verify WebAuthn assertion, mint session, and return user + session."""
    try:
        user = finish_authentication(
            store,
            credential_id=credential_id,
            challenge=challenge,
            authenticator_data=authenticator_data,
            client_data_json=client_data_json,
            signature=signature,
            sign_count=sign_count,
        )
    except ValueError as exc:
        raise _passkey_flow_error("login", exc) from exc
    session = store.create_session(user["id"])
    return {"user": user, "session": session}


def mint_user_agent_credential(
    store: ShareIdentityStore,
    *,
    cookie_token: str | None,
    share_token: str,
    ttl_hours: int | None,
) -> AgentCredentialResult:
    """Verify share ACL for signed-in user and mint a Bearer credential for MCP."""
    user = require_session_user(store, cookie_token)
    acl = store.acl_allows(share_token, user["id"])
    if acl is None:
        raise _auth_error(403, "share_acl_denied")
    raw = store.mint_agent_credential(share_token, user["id"], ttl_hours=ttl_hours)
    return {
        "token": raw,
        "share_token": share_token,
        "role": acl["role"],
        "authorization": f"Bearer {raw}",
        "note": _AGENT_CREDENTIAL_NOTE,
    }
