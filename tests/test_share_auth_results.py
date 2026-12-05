from __future__ import annotations

import typing
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter

from podcast_mcp.gui.routes import auth as auth_routes
from podcast_mcp.services import share_auth as share_auth_facade
from podcast_mcp.services.share_auth import (
    AgentCredentialRecord,
    MagicLinkConsumeResult,
    OAuthProvidersMap,
    OAuthUserProfile,
    PasskeyAuthenticatorSelection,
    PasskeyCredentialDescriptor,
    PasskeyLoginBeginOptions,
    PasskeyLoginPublicKey,
    PasskeyPubKeyCredParam,
    PasskeyRecord,
    PasskeyRegisterBeginOptions,
    PasskeyRegisterFinishResult,
    PasskeyRegisterPublicKey,
    PasskeyRpInfo,
    PasskeyUserInfo,
    ShareAclRow,
    ShareIdentityStore,
    ShareInviteRecord,
    ShareUserRecord,
    WebAuthnChallengeRow,
    begin_authentication,
    begin_registration,
    exchange_code,
    finish_authentication,
    finish_registration,
    oauth_providers_available,
)
from podcast_mcp.services.share_auth import oauth_credentials as oauth_creds_mod
from podcast_mcp.services.share_auth import oauth_flow as oauth_flow_mod
from podcast_mcp.services.share_auth import passkeys as passkeys_mod
from podcast_mcp.services.share_auth import results as results_mod


def _strict_validate(tp: Any, value: Any) -> Any:
    if hasattr(tp, "__required_keys__"):
        keys = set(value)
        assert tp.__required_keys__ <= keys <= (tp.__required_keys__ | tp.__optional_keys__)
    return TypeAdapter(tp).validate_python(value, strict=True, extra="forbid")


def test_public_result_types_exported_from_share_auth_facade() -> None:
    exported = (
        ("AgentCredentialRecord", AgentCredentialRecord),
        ("MagicLinkConsumeResult", MagicLinkConsumeResult),
        ("OAuthProvidersMap", OAuthProvidersMap),
        ("OAuthUserProfile", OAuthUserProfile),
        ("PasskeyAuthenticatorSelection", PasskeyAuthenticatorSelection),
        ("PasskeyCredentialDescriptor", PasskeyCredentialDescriptor),
        ("PasskeyLoginBeginOptions", PasskeyLoginBeginOptions),
        ("PasskeyLoginPublicKey", PasskeyLoginPublicKey),
        ("PasskeyPubKeyCredParam", PasskeyPubKeyCredParam),
        ("PasskeyRecord", PasskeyRecord),
        ("PasskeyRegisterBeginOptions", PasskeyRegisterBeginOptions),
        ("PasskeyRegisterFinishResult", PasskeyRegisterFinishResult),
        ("PasskeyRegisterPublicKey", PasskeyRegisterPublicKey),
        ("PasskeyRpInfo", PasskeyRpInfo),
        ("PasskeyUserInfo", PasskeyUserInfo),
        ("ShareAclRow", ShareAclRow),
        ("ShareInviteRecord", ShareInviteRecord),
        ("ShareUserRecord", ShareUserRecord),
        ("WebAuthnChallengeRow", WebAuthnChallengeRow),
    )
    for name, cls in exported:
        assert getattr(share_auth_facade, name) is cls
        assert getattr(results_mod, name) is cls


def test_typeddict_required_and_optional_keys() -> None:
    expected: dict[Any, frozenset[str]] = {
        OAuthProvidersMap: frozenset({"google", "github"}),
        OAuthUserProfile: frozenset({"sub", "email", "email_verified", "display_name"}),
        PasskeyRpInfo: frozenset({"name", "id"}),
        PasskeyUserInfo: frozenset({"id", "name", "displayName"}),
        PasskeyPubKeyCredParam: frozenset({"type", "alg"}),
        PasskeyCredentialDescriptor: frozenset({"type", "id"}),
        PasskeyAuthenticatorSelection: frozenset({"residentKey", "userVerification"}),
        PasskeyRegisterPublicKey: frozenset(
            {
                "challenge",
                "rp",
                "user",
                "pubKeyCredParams",
                "excludeCredentials",
                "authenticatorSelection",
                "timeout",
            }
        ),
        PasskeyRegisterBeginOptions: frozenset({"publicKey"}),
        PasskeyRegisterFinishResult: frozenset({"ok", "credential_id"}),
        PasskeyLoginPublicKey: frozenset(
            {"challenge", "rpId", "allowCredentials", "userVerification", "timeout"}
        ),
        PasskeyLoginBeginOptions: frozenset({"publicKey"}),
        ShareUserRecord: frozenset(
            {
                "id",
                "email",
                "email_verified",
                "display_name",
                "has_password",
                "google_sub",
                "github_sub",
                "created_at",
            }
        ),
        ShareInviteRecord: frozenset({"share_token", "user_id", "email", "role"}),
        ShareAclRow: frozenset({"share_token", "user_id", "role", "invited_email", "created_at"}),
        MagicLinkConsumeResult: frozenset({"user", "share_token"}),
        AgentCredentialRecord: frozenset({"share_token", "user"}),
        PasskeyRecord: frozenset(
            {
                "credential_id",
                "user_id",
                "public_key_b64",
                "sign_count",
                "transports",
                "created_at",
            }
        ),
        WebAuthnChallengeRow: frozenset({"challenge", "user_id", "purpose", "expires_at"}),
    }
    for td, keys in expected.items():
        assert td.__required_keys__ == keys
        assert td.__optional_keys__ == frozenset()


def test_share_auth_return_annotations_have_no_bare_dicts() -> None:
    assert (
        typing.get_type_hints(oauth_creds_mod.oauth_providers_available)["return"]
        is OAuthProvidersMap
    )
    assert typing.get_type_hints(oauth_flow_mod.exchange_code)["return"] is OAuthUserProfile
    assert typing.get_type_hints(oauth_flow_mod._default_post)["return"] == Mapping[str, Any]

    assert (
        typing.get_type_hints(passkeys_mod.begin_registration)["return"]
        is PasskeyRegisterBeginOptions
    )
    assert (
        typing.get_type_hints(passkeys_mod.finish_registration)["return"]
        is PasskeyRegisterFinishResult
    )
    assert (
        typing.get_type_hints(passkeys_mod.begin_authentication)["return"]
        is PasskeyLoginBeginOptions
    )
    assert typing.get_type_hints(passkeys_mod.finish_authentication)["return"] is ShareUserRecord

    assert typing.get_type_hints(ShareIdentityStore._user_row)["return"] == ShareUserRecord | None
    assert typing.get_type_hints(ShareIdentityStore.get_user)["return"] == ShareUserRecord | None
    assert (
        typing.get_type_hints(ShareIdentityStore.get_user_by_email)["return"]
        == ShareUserRecord | None
    )
    assert (
        typing.get_type_hints(ShareIdentityStore.upsert_user_from_oidc)["return"] is ShareUserRecord
    )
    assert (
        typing.get_type_hints(ShareIdentityStore.create_or_get_email_user)["return"]
        is ShareUserRecord
    )
    assert (
        typing.get_type_hints(ShareIdentityStore.register_email_password)["return"]
        == tuple[ShareUserRecord, bool]
    )
    assert (
        typing.get_type_hints(ShareIdentityStore.verify_email_password)["return"]
        == ShareUserRecord | None
    )
    assert (
        typing.get_type_hints(ShareIdentityStore.resolve_session)["return"]
        == ShareUserRecord | None
    )
    assert typing.get_type_hints(ShareIdentityStore.invite_to_share)["return"] is ShareInviteRecord
    assert typing.get_type_hints(ShareIdentityStore.acl_allows)["return"] == ShareAclRow | None
    assert (
        typing.get_type_hints(ShareIdentityStore.consume_magic_link)["return"]
        == MagicLinkConsumeResult | None
    )
    assert (
        typing.get_type_hints(ShareIdentityStore.resolve_agent_credential)["return"]
        == AgentCredentialRecord | None
    )
    assert typing.get_type_hints(ShareIdentityStore.list_passkeys)["return"] == list[PasskeyRecord]
    assert typing.get_type_hints(ShareIdentityStore.get_passkey)["return"] == PasskeyRecord | None
    assert (
        typing.get_type_hints(ShareIdentityStore.take_webauthn_challenge)["return"]
        == WebAuthnChallengeRow | None
    )

    assert (
        typing.get_type_hints(auth_routes.passkey_register_begin)["return"]
        is PasskeyRegisterBeginOptions
    )
    assert (
        typing.get_type_hints(auth_routes.passkey_register_finish)["return"]
        is PasskeyRegisterFinishResult
    )
    assert (
        typing.get_type_hints(auth_routes.passkey_login_begin)["return"] is PasskeyLoginBeginOptions
    )


def test_oauth_results_wire_shape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(cfg))
    for var in (
        "PODCAST_GOOGLE_OAUTH_CLIENT_ID",
        "PODCAST_GOOGLE_OAUTH_CLIENT_SECRET",
        "PODCAST_GITHUB_OAUTH_CLIENT_ID",
        "PODCAST_GITHUB_OAUTH_CLIENT_SECRET",
    ):
        monkeypatch.delenv(var, raising=False)

    avail = oauth_providers_available()
    assert type(avail) is dict
    assert list(avail) == ["google", "github"]
    assert avail == {"google": False, "github": False}
    _strict_validate(OAuthProvidersMap, avail)

    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", "gid")
    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", "gsec")
    monkeypatch.setenv("PODCAST_GITHUB_OAUTH_CLIENT_ID", "hid")
    monkeypatch.setenv("PODCAST_GITHUB_OAUTH_CLIENT_SECRET", "hsec")

    avail_on = oauth_providers_available()
    assert avail_on == {"google": True, "github": True}
    _strict_validate(OAuthProvidersMap, avail_on)

    g_profile = exchange_code(
        "google",
        code="c",
        code_verifier="v",
        http_post=lambda *_a, **_kw: {"access_token": "tok"},
        http_get=lambda *_a, **_kw: {
            "sub": "g-sub",
            "email": "g@example.com",
            "email_verified": True,
            "name": "Google User",
        },
    )
    assert type(g_profile) is dict
    assert list(g_profile) == ["sub", "email", "email_verified", "display_name"]
    _strict_validate(OAuthUserProfile, g_profile)

    def github_get(url: str, **_kw: Any) -> Any:
        if url.endswith("/user/emails"):
            return [{"email": "gh@example.com", "primary": True, "verified": True}]
        return {"id": 42, "login": "octocat", "email": None, "name": None}

    gh_profile = exchange_code(
        "github",
        code="c",
        code_verifier="v",
        http_post=lambda *_a, **_kw: {"access_token": "tok"},
        http_get=github_get,
    )
    assert type(gh_profile) is dict
    assert list(gh_profile) == ["sub", "email", "email_verified", "display_name"]
    _strict_validate(OAuthUserProfile, gh_profile)


def test_passkey_results_wire_shape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_WEBAUTHN_TEST_MODE", "1")
    with closing(ShareIdentityStore(tmp_path / "identity.sqlite")) as store:
        user, created = store.register_email_password(
            "pk-wire@example.com", "password123", display_name="PK User"
        )
        assert created is True
        _strict_validate(ShareUserRecord, user)

        reg_begin = begin_registration(store, user)
        assert type(reg_begin) is dict
        assert list(reg_begin) == ["publicKey"]
        _strict_validate(PasskeyRegisterBeginOptions, reg_begin)

        reg_finish = finish_registration(
            store,
            user,
            credential_id="cred-1",
            public_key_b64="cHVi",
            challenge=reg_begin["publicKey"]["challenge"],
        )
        assert type(reg_finish) is dict
        assert list(reg_finish) == ["ok", "credential_id"]
        _strict_validate(PasskeyRegisterFinishResult, reg_finish)

        reg_begin_with_existing = begin_registration(store, user)
        assert reg_begin_with_existing["publicKey"]["excludeCredentials"] == [
            {"type": "public-key", "id": "cred-1"}
        ]
        _strict_validate(PasskeyRegisterBeginOptions, reg_begin_with_existing)

        auth_begin = begin_authentication(store, email="pk-wire@example.com")
        assert type(auth_begin) is dict
        assert list(auth_begin) == ["publicKey"]
        assert auth_begin["publicKey"]["allowCredentials"] == [
            {"type": "public-key", "id": "cred-1"}
        ]
        _strict_validate(PasskeyLoginBeginOptions, auth_begin)

        auth_begin_anon = begin_authentication(store)
        assert auth_begin_anon["publicKey"]["allowCredentials"] == []
        _strict_validate(PasskeyLoginBeginOptions, auth_begin_anon)

        authed_user = finish_authentication(
            store,
            credential_id="cred-1",
            challenge=auth_begin["publicKey"]["challenge"],
            sign_count=1,
        )
        assert type(authed_user) is dict
        assert authed_user["id"] == user["id"]
        _strict_validate(ShareUserRecord, authed_user)


def test_store_results_wire_shape(tmp_path: Path) -> None:
    with closing(ShareIdentityStore(tmp_path / "identity.sqlite")) as store:
        user = store.create_or_get_email_user(
            "store-wire@example.com", email_verified=False, display_name="Store User"
        )
        assert type(user) is dict
        assert list(user) == [
            "id",
            "email",
            "email_verified",
            "display_name",
            "has_password",
            "google_sub",
            "github_sub",
            "created_at",
        ]
        _strict_validate(ShareUserRecord, user)

        fetched = store.get_user(user["id"])
        assert fetched is not None
        _strict_validate(ShareUserRecord, fetched)

        invite = store.invite_to_share("share-tok-1", email="store-wire@example.com", role="Editor")
        assert type(invite) is dict
        assert list(invite) == ["share_token", "user_id", "email", "role"]
        assert invite["role"] == "editor"
        _strict_validate(ShareInviteRecord, invite)

        acl = store.acl_allows("share-tok-1", user["id"])
        assert acl is not None
        assert type(acl) is dict
        assert list(acl) == ["share_token", "user_id", "role", "invited_email", "created_at"]
        _strict_validate(ShareAclRow, acl)

        agent_raw = store.mint_agent_credential("share-tok-1", user["id"])
        agent = store.resolve_agent_credential(agent_raw)
        assert agent is not None
        assert type(agent) is dict
        assert list(agent) == ["share_token", "user"]
        _strict_validate(AgentCredentialRecord, agent)

        store.store_passkey(
            user_id=user["id"],
            credential_id="pk-store-1",
            public_key_b64="cHVi",
            sign_count=3,
            transports="internal",
        )
        passkeys = store.list_passkeys(user["id"])
        assert len(passkeys) == 1
        assert list(passkeys[0]) == [
            "credential_id",
            "user_id",
            "public_key_b64",
            "sign_count",
            "transports",
            "created_at",
        ]
        _strict_validate(PasskeyRecord, passkeys[0])

        single_pk = store.get_passkey("pk-store-1")
        assert single_pk is not None
        assert list(single_pk) == [
            "credential_id",
            "user_id",
            "public_key_b64",
            "sign_count",
            "transports",
            "created_at",
        ]
        _strict_validate(PasskeyRecord, single_pk)

        store.put_webauthn_challenge("ch-1", purpose="register", user_id=user["id"])
        taken = store.take_webauthn_challenge("ch-1", purpose="register")
        assert taken is not None
        assert type(taken) is dict
        assert list(taken) == ["challenge", "user_id", "purpose", "expires_at"]
        _strict_validate(WebAuthnChallengeRow, taken)

        ml_raw = store.create_magic_link("store-wire@example.com", share_token="share-tok-1")
        consumed = store.consume_magic_link(ml_raw)
        assert consumed is not None
        assert type(consumed) is dict
        assert list(consumed) == ["user", "share_token"]
        _strict_validate(MagicLinkConsumeResult, consumed)
