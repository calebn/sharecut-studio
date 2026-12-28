"""Focused unit tests for services/share_auth/flows.py (#7058)."""

from __future__ import annotations

from pathlib import Path
from typing import cast

import pytest

from podcast_mcp.services.share_auth import (
    AuthFlowError,
    OAuthUserProfile,
    ShareIdentityStore,
    ShareUserRecord,
    auth_login_options_view,
    auth_providers_view,
    complete_magic_link_login,
    complete_oidc_login,
    complete_passkey_login,
    complete_passkey_registration,
    create_magic_link_result,
    login_password_session,
    logout_session,
    mint_user_agent_credential,
    register_password_session,
    require_session_user,
    start_oidc_login,
)
from podcast_mcp.util.coded_error import CodedValueError


def _store(tmp_path: Path) -> ShareIdentityStore:
    return ShareIdentityStore(tmp_path / "identity.sqlite")


def test_password_register_login_logout_and_session_resolution(tmp_path: Path) -> None:
    store = _store(tmp_path)
    short_pw = "tiny"
    valid_pw = "correct horse battery staple"

    with pytest.raises(AuthFlowError) as short_err:
        register_password_session(store, email="ada@example.com", password=short_pw)
    assert short_err.value.status == 400
    assert short_err.value.code == "password_too_short"

    reg = register_password_session(
        store, email="ada@example.com", password=valid_pw, display_name="Ada"
    )
    assert reg["user"]["email"] == "ada@example.com"
    assert reg["user"]["has_password"] is True

    with pytest.raises(AuthFlowError) as dup_err:
        register_password_session(store, email="ada@example.com", password="other-password-attempt")
    assert dup_err.value.status == 409
    assert dup_err.value.code == "account_exists"

    with pytest.raises(AuthFlowError) as bad_cred:
        login_password_session(store, email="ada@example.com", password="wrong-password")
    assert bad_cred.value.status == 401
    assert bad_cred.value.code == "invalid_credentials"

    logged = login_password_session(store, email="  ADA@Example.COM ", password=valid_pw)
    token = logged["session"]
    assert require_session_user(store, token)["id"] == reg["user"]["id"]
    assert (
        require_session_user(store, None, authorization=f"Bearer {token}")["id"]
        == reg["user"]["id"]
    )

    assert logout_session(store, token) == {"ok": True}
    with pytest.raises(AuthFlowError) as expired:
        require_session_user(store, token)
    assert expired.value.status == 401
    assert expired.value.code == "sign_in_required"

    store.mark_email_verified(reg["user"]["id"])
    with pytest.raises(AuthFlowError) as verified_dup_err:
        register_password_session(store, email="ada@example.com", password=valid_pw)
    assert verified_dup_err.value.status == 409
    assert verified_dup_err.value.code == "account_exists"


def test_magic_link_and_agent_credential_flows(tmp_path: Path) -> None:
    store = _store(tmp_path)
    hidden = create_magic_link_result(
        store,
        email="  Ben@Example.com ",
        share_token="calm-otter-42",
        next_path="/after",
        base_origin="https://studio.example/",
        show_link=False,
    )
    assert hidden == {"ok": True, "email": "ben@example.com", "dev_link": None}

    shown = create_magic_link_result(
        store,
        email="ben@example.com",
        share_token="calm-otter-42",
        next_path="/after",
        base_origin="https://studio.example/",
        show_link=True,
    )
    assert shown["dev_link"] is not None
    raw_token = shown["dev_link"].split("token=")[1].split("&")[0]

    with pytest.raises(AuthFlowError) as bad_link:
        complete_magic_link_login(store, token="invalid-magic-token", fallback_next="/")
    assert bad_link.value.status == 400
    assert bad_link.value.code == "magic_link_invalid"

    outcome = complete_magic_link_login(store, token=raw_token, fallback_next="/after")
    assert outcome.redirect_to == "/r/calm-otter-42"

    with pytest.raises(AuthFlowError) as anon_err:
        mint_user_agent_credential(
            store, cookie_token=None, share_token="calm-otter-42", ttl_hours=24
        )
    assert anon_err.value.status == 401

    with pytest.raises(AuthFlowError) as denied_err:
        mint_user_agent_credential(
            store, cookie_token=outcome.session, share_token="other-share", ttl_hours=24
        )
    assert denied_err.value.status == 403
    assert denied_err.value.code == "share_acl_denied"

    user = require_session_user(store, outcome.session)
    store.invite_to_share("calm-otter-42", email=user["email"], role="editor")
    cred = mint_user_agent_credential(
        store, cookie_token=outcome.session, share_token="calm-otter-42", ttl_hours=24
    )
    assert cred["share_token"] == "calm-otter-42"
    assert cred["role"] == "editor"
    assert cred["authorization"] == f"Bearer {cred['token']}"


def test_oidc_and_passkey_error_mapping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = _store(tmp_path)

    assert auth_providers_view()["password"] is True
    assert auth_login_options_view()["paths"]["password"] == "/auth/password/login"

    with pytest.raises(AuthFlowError) as unknown:
        start_oidc_login("unknown")
    assert unknown.value.status == 404
    assert unknown.value.code == "auth_provider_unknown"

    monkeypatch.setattr(
        "podcast_mcp.services.share_auth.flows.authorization_url",
        lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("not configured")),
    )
    with pytest.raises(AuthFlowError) as unavailable:
        start_oidc_login("google")
    assert unavailable.value.status == 503
    assert unavailable.value.code == "oauth_provider_unavailable"

    monkeypatch.setattr(
        "podcast_mcp.services.share_auth.flows.authorization_url",
        lambda provider, state, code_challenge: (
            f"https://auth/{provider}?{state}&{code_challenge}",
            None,
        ),
    )
    challenge = start_oidc_login("google")
    assert challenge.provider == "google"
    assert challenge.url.startswith("https://auth/google?")

    with pytest.raises(AuthFlowError) as state_err:
        complete_oidc_login(
            store,
            provider="google",
            code="c1",
            state="wrong",
            error=None,
            expect_state="right",
            verifier="v1",
            cookie_provider="google",
            exchange_fn=lambda *_a, **_kw: cast(OAuthUserProfile, {}),
        )
    assert state_err.value.code == "oauth_state_invalid"

    def _make_profile(email: str) -> OAuthUserProfile:
        return {
            "sub": "sub-1",
            "email": email,
            "email_verified": True,
            "display_name": "Kai",
        }

    with pytest.raises(AuthFlowError) as missing_email:
        complete_oidc_login(
            store,
            provider="google",
            code="c1",
            state="right",
            error=None,
            expect_state="right",
            verifier="v1",
            cookie_provider="google",
            exchange_fn=lambda *_a, **_kw: _make_profile(""),
        )
    assert missing_email.value.code == "oauth_email_missing"

    session = complete_oidc_login(
        store,
        provider="google",
        code="c1",
        state="right",
        error=None,
        expect_state="right",
        verifier="v1",
        cookie_provider="google",
        exchange_fn=lambda *_a, **_kw: _make_profile("kai@example.com"),
    )
    assert require_session_user(store, session)["email"] == "kai@example.com"

    fake_user = cast(ShareUserRecord, require_session_user(store, session))
    monkeypatch.setattr(
        "podcast_mcp.services.share_auth.flows.finish_registration",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            CodedValueError("missing dep", code="passkey_verification_unavailable")
        ),
    )
    with pytest.raises(AuthFlowError) as reg_err:
        complete_passkey_registration(
            store,
            fake_user,
            credential_id="cred-1",
            public_key_b64="pk",
            challenge="ch",
            attestation_object=None,
            client_data_json=None,
        )
    assert reg_err.value.status == 503
    assert reg_err.value.code == "passkey_verification_unavailable"

    monkeypatch.setattr(
        "podcast_mcp.services.share_auth.flows.finish_authentication",
        lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("bad assertion")),
    )
    with pytest.raises(AuthFlowError) as auth_err:
        complete_passkey_login(
            store,
            credential_id="cred-1",
            challenge="ch",
            authenticator_data=None,
            client_data_json=None,
            signature=None,
            sign_count=0,
        )
    assert auth_err.value.status == 400
    assert auth_err.value.code == "passkey_invalid"
