"""Share identity: Restricted ACL, OAuth loaders, magic link, password, passkeys."""

from __future__ import annotations

import json
import logging
import threading
from datetime import UTC
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes.deps import ERROR_CODE_HEADER
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests
from podcast_mcp.services.share_auth.access import access_required, normalize_general_access
from podcast_mcp.services.share_auth.oauth_credentials import (
    load_github_oauth,
    load_google_oauth,
)
from podcast_mcp.services.share_auth.oauth_flow import exchange_code, make_pkce_pair
from podcast_mcp.services.share_auth.passkeys import (
    begin_authentication,
    begin_registration,
    finish_authentication,
    finish_registration,
)
from podcast_mcp.services.share_auth.passwords import hash_password, verify_password
from podcast_mcp.services.share_auth.store import (
    ShareIdentityStore,
    reset_identity_store_for_tests,
)
from podcast_mcp.util.coded_error import CodedValueError


def _verified_user(store: ShareIdentityStore, email: str) -> dict:
    user = store.create_or_get_email_user(email, email_verified=True)
    store._conn.execute(
        "UPDATE users SET password_hash = ? WHERE id = ?", (hash_password("password1"), user["id"])
    )
    store._conn.commit()
    return user


@pytest.fixture
def identity_store(tmp_path, monkeypatch):
    from podcast_mcp.extensions import loader
    from podcast_mcp.extensions.api_version import HOST_API_VERSION
    from podcast_mcp.extensions.features import FEATURE_ONLINE_ACCOUNT
    from podcast_mcp.extensions.registry import FeatureRegistry

    class TestAccountProvider:
        api_version = HOST_API_VERSION
        name = "test-account-provider"

        def compatible(self, host_api_version: int) -> bool:
            return host_api_version >= self.api_version

        def contribute(self, registry: FeatureRegistry) -> None:
            from podcast_mcp.gui.routes import auth

            registry.add_router(auth.router, source=self.name, feature_id=None)
            registry.add(FEATURE_ONLINE_ACCOUNT, source=self.name)

    class AccountProviderEntryPoint:
        name = "test-account-provider"

        @staticmethod
        def load():
            return TestAccountProvider

    db = tmp_path / "identity.sqlite"
    monkeypatch.setenv("PODCAST_SHARE_IDENTITY", str(db))
    monkeypatch.setenv("PODCAST_SHARE_ACCOUNTS", "1")
    monkeypatch.setenv("PODCAST_EXTENSIONS", "collaboration,test-account-provider")
    monkeypatch.setattr(loader, "_iter_entry_points", lambda: [AccountProviderEntryPoint()])
    reset_identity_store_for_tests()
    store = ShareIdentityStore(db)
    yield store
    store.close()
    reset_identity_store_for_tests()


def _seed_premix(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def test_normalize_general_access() -> None:
    assert normalize_general_access("LINK") == "link"
    assert normalize_general_access("restricted") == "restricted"
    with pytest.raises(ValueError):
        normalize_general_access("public")


def test_password_hash_roundtrip() -> None:
    enc = hash_password("s3cret!!")
    assert verify_password("s3cret!!", enc)
    assert not verify_password("nope", enc)


def test_verified_email_merges_google_and_github(identity_store: ShareIdentityStore) -> None:
    g = identity_store.upsert_user_from_oidc(
        provider="google",
        subject="g-sub-1",
        email="a@example.com",
        email_verified=True,
        display_name="A",
    )
    h = identity_store.upsert_user_from_oidc(
        provider="github",
        subject="42",
        email="a@example.com",
        email_verified=True,
        display_name="A",
    )
    assert g["id"] == h["id"]
    user = identity_store.get_user(g["id"])
    assert user is not None
    assert user["google_sub"] == "g-sub-1"
    assert user["github_sub"] == "42"


def test_oauth_credential_loaders(tmp_path, monkeypatch) -> None:
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(cfg))
    monkeypatch.delenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("PODCAST_GITHUB_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("PODCAST_GITHUB_OAUTH_CLIENT_SECRET", raising=False)
    assert load_google_oauth() is None
    assert load_github_oauth() is None

    (cfg / "google-oauth-client.json").write_text(
        json.dumps(
            {
                "web": {
                    "client_id": "gid",
                    "client_secret": "gsecret",
                }
            }
        ),
        encoding="utf-8",
    )
    (cfg / "github-oauth.json").write_text(
        json.dumps({"client_id": "hid", "client_secret": "hsecret"}),
        encoding="utf-8",
    )
    g = load_google_oauth()
    h = load_github_oauth()
    assert g is not None and g.client_id == "gid"
    assert h is not None and h.client_id == "hid"

    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", "env-g")
    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", "env-gs")
    g2 = load_google_oauth()
    assert g2 is not None and g2.client_id == "env-g"


def test_oauth_exchange_google_injectable(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", "cid")
    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", "sec")
    monkeypatch.setenv(
        "PODCAST_GOOGLE_OAUTH_REDIRECT_URI", "http://127.0.0.1:8765/auth/callback/google"
    )

    def post(url, **kwargs):
        return {"access_token": "tok"}

    def get(url, **kwargs):
        return {
            "sub": "sub1",
            "email": "u@example.com",
            "email_verified": True,
            "name": "U",
        }

    profile = exchange_code("google", code="c", code_verifier="v", http_post=post, http_get=get)
    assert profile["email"] == "u@example.com"
    assert make_pkce_pair()[0]


def test_restricted_share_requires_acl(
    minimal_project, sample_wav, tmp_workspace, identity_store, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="restricted")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        public_base_url="http://example.test",
        capabilities=["play", "comment"],
        general_access="restricted",
    )
    assert access_required(share)
    token = share["token"]
    identity_store.invite_to_share(token, email="guest@example.com", role="commenter")

    client = TestClient(create_app())
    denied = client.get(f"/api/review/{token}/project")
    assert denied.status_code == 401

    # Password register + session cookie
    reg = client.post(
        "/auth/password/register",
        json={"email": "guest@example.com", "password": "password1"},
    )
    assert reg.status_code == 200
    ok = client.get(f"/api/review/{token}/project")
    assert ok.status_code == 200

    # Outsider blocked
    client2 = TestClient(create_app())
    client2.post(
        "/auth/password/register",
        json={"email": "other@example.com", "password": "password1"},
    )
    assert client2.get(f"/api/review/{token}/project").status_code == 403


def test_link_share_stays_anonymous(
    minimal_project, sample_wav, tmp_workspace, identity_store, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="link")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "comment"],
        general_access="link",
    )
    assert not access_required(share)
    client = TestClient(create_app())
    assert client.get(f"/api/review/{share['token']}/project").status_code == 200


def test_require_sign_in_on_link_share(
    minimal_project, sample_wav, tmp_workspace, identity_store, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="force")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "comment"],
        general_access="link",
        require_sign_in=True,
    )
    token = share["token"]
    identity_store.invite_to_share(token, email="force@example.com")
    client = TestClient(create_app())
    assert client.get(f"/api/review/{token}/project").status_code == 401
    client.post(
        "/auth/password/register",
        json={"email": "force@example.com", "password": "password1"},
    )
    assert client.get(f"/api/review/{token}/project").status_code == 200


def test_magic_link_and_agent_credential(
    minimal_project, sample_wav, tmp_workspace, identity_store, monkeypatch
):
    monkeypatch.setenv("PODCAST_MAGIC_LINK_PRINT", "1")
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="magic")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "comment", "mcp"],
        general_access="restricted",
    )
    token = share["token"]
    identity_store.invite_to_share(token, email="m@example.com")
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    ml = client.post(
        "/auth/magic-link",
        json={"email": "m@example.com", "share_token": token},
    )
    assert ml.status_code == 200
    link = ml.json()["dev_link"]
    assert "token=" in link
    raw = link.split("token=")[1].split("&")[0]
    consumed = client.get(f"/auth/magic-link/consume?token={raw}", follow_redirects=False)
    assert consumed.status_code == 302

    agent = client.post(
        "/auth/agent-credential",
        json={"share_token": token},
    )
    assert agent.status_code == 200
    bearer = agent.json()["token"]
    client3 = TestClient(create_app())
    assert client3.get(f"/api/review/{token}/project").status_code == 401
    ok = client3.get(
        f"/api/review/{token}/project",
        headers={"Authorization": f"Bearer {bearer}"},
    )
    assert ok.status_code == 200


def _magic_link_post(client, headers=None):
    return client.post("/auth/magic-link", json={"email": "m@example.com"}, headers=headers or {})


def _assert_link_not_logged(caplog):
    assert not [
        r.getMessage()
        for r in caplog.records
        if "magic-link/consume" in r.getMessage() or "token=" in r.getMessage()
    ]


def test_magic_link_default_env_hides_link(identity_store, monkeypatch, capsys, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.delenv("PODCAST_MAGIC_LINK_PRINT", raising=False)
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    res = _magic_link_post(client)
    assert res.status_code == 200
    assert res.json()["dev_link"] is None
    assert "PODCAST_MAGIC_LINK" not in capsys.readouterr().out
    _assert_link_not_logged(caplog)


@pytest.mark.parametrize("host", ["testclient", "2001:db8::1"])
def test_magic_link_flag_on_non_loopback_peer_hides_link(
    identity_store, monkeypatch, capsys, caplog, host
):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("PODCAST_MAGIC_LINK_PRINT", "1")
    client = TestClient(create_app(), client=(host, 50000))
    res = _magic_link_post(client)
    assert res.status_code == 200
    assert res.json()["dev_link"] is None
    assert "PODCAST_MAGIC_LINK" not in capsys.readouterr().out
    _assert_link_not_logged(caplog)


def test_magic_link_flag_on_relayed_loopback_hides_link(
    identity_store, monkeypatch, capsys, caplog
):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("PODCAST_MAGIC_LINK_PRINT", "1")
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    res = _magic_link_post(client, headers={"x-sharecut-relayed": "1"})
    assert res.status_code == 200
    assert res.json()["dev_link"] is None
    assert "PODCAST_MAGIC_LINK" not in capsys.readouterr().out
    _assert_link_not_logged(caplog)


@pytest.mark.parametrize("host", ["127.0.0.1", "::1"])
def test_magic_link_flag_on_loopback_shows_and_prints_link(
    identity_store, monkeypatch, capsys, caplog, host
):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("PODCAST_MAGIC_LINK_PRINT", "1")
    client = TestClient(create_app(), client=(host, 50000))
    res = _magic_link_post(client)
    assert res.status_code == 200
    link = res.json()["dev_link"]
    assert "/auth/magic-link/consume?token=" in link
    assert f"PODCAST_MAGIC_LINK m@example.com {link}" in capsys.readouterr().out
    assert any(link in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    ("enabled", "client", "headers", "expected"),
    [
        (False, ("127.0.0.1", 50000), [], False),
        (True, ("127.0.0.1", 50000), [], True),
        (True, ("::1", 50000), [], True),
        (True, ("localhost", 50000), [], True),
        (True, ("203.0.113.9", 50000), [], False),
        (True, ("testclient", 50000), [], False),
        (True, None, [], False),
        (True, ("", 0), [], False),
        (True, ("127.0.0.1", 50000), [(b"x-sharecut-relayed", b"1")], False),
    ],
)
def test_dev_only_guard(
    enabled: bool,
    client: tuple[str, int] | None,
    headers: list[tuple[bytes, bytes]],
    expected: bool,
) -> None:
    from starlette.requests import Request

    from podcast_mcp.gui.routes.deps import dev_only

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/auth/magic-link",
        "raw_path": b"/auth/magic-link",
        "query_string": b"",
        "headers": headers,
        "client": client,
        "server": ("127.0.0.1", 80),
    }

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    req = Request(scope, receive)
    assert dev_only(req, enabled=enabled) is expected


def test_body_share_token_auth_faults_use_the_generic_guest_error(
    identity_store, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.share_auth import SESSION_COOKIE

    secret = "private-identity-store-path-do-not-leak"
    client = TestClient(create_app(), raise_server_exceptions=False)
    monkeypatch.setattr("podcast_mcp.gui.routes.auth.get_identity_store", lambda: identity_store)

    def fail(*_args, **_kwargs):
        raise ValueError(f"identity store failed at {secret}")

    from podcast_mcp.gui.routes.guest_errors import GUEST_INTERNAL_ERROR

    monkeypatch.setattr(identity_store, "create_magic_link", fail)
    magic = client.post(
        "/auth/magic-link",
        json={"email": "fault@example.com", "share_token": "private-share-token"},
    )
    assert magic.status_code == 500
    assert magic.json() == {"detail": GUEST_INTERNAL_ERROR}
    assert secret not in magic.text and "private-share-token" not in magic.text

    user = identity_store.create_or_get_email_user("agent@example.com")
    client.cookies.set(SESSION_COOKIE, identity_store.create_session(user["id"]))
    monkeypatch.setattr(identity_store, "acl_allows", fail)
    agent = client.post("/auth/agent-credential", json={"share_token": "private-share-token"})
    assert agent.status_code == 500
    assert agent.json() == {"detail": GUEST_INTERNAL_ERROR}
    assert secret not in agent.text and "private-share-token" not in agent.text

    monkeypatch.setattr(identity_store, "acl_allows", lambda *_args: {"role": "editor"})
    monkeypatch.setattr(identity_store, "mint_agent_credential", fail)
    agent_mint = client.post("/auth/agent-credential", json={"share_token": "private-share-token"})
    assert agent_mint.status_code == 500
    assert agent_mint.json() == {"detail": GUEST_INTERNAL_ERROR}
    assert secret not in agent_mint.text and "private-share-token" not in agent_mint.text


def test_passkey_register_and_login(
    identity_store: ShareIdentityStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PODCAST_WEBAUTHN_TEST_MODE", raising=False)
    user = _verified_user(identity_store, "pk@example.com")
    begin = begin_registration(identity_store, user)
    challenge = begin["publicKey"]["challenge"]
    with pytest.raises(CodedValueError) as exc_info:
        finish_registration(
            identity_store,
            user,
            credential_id="cred-1",
            public_key_b64="pubkey",
            challenge=challenge,
        )
    assert exc_info.value.code == "passkey_signature_required"
    assert identity_store.list_passkeys(user["id"]) == []

    monkeypatch.setenv("PODCAST_WEBAUTHN_TEST_MODE", "1")
    begin = begin_registration(identity_store, user)
    challenge = begin["publicKey"]["challenge"]
    finish_registration(
        identity_store,
        user,
        credential_id="cred-1",
        public_key_b64="pubkey",
        challenge=challenge,
    )
    auth_begin = begin_authentication(identity_store, email="pk@example.com")
    ch2 = auth_begin["publicKey"]["challenge"]
    logged = finish_authentication(
        identity_store,
        credential_id="cred-1",
        challenge=ch2,
    )
    assert logged["email"] == "pk@example.com"


def test_auth_providers_endpoint(identity_store, monkeypatch) -> None:
    monkeypatch.delenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", raising=False)
    client = TestClient(create_app())
    r = client.get("/auth/providers")
    assert r.status_code == 200
    assert r.json()["password"] is True
    assert "MCP SDK OAuth" in r.json()["note"]


def test_password_edge_cases() -> None:
    with pytest.raises(ValueError):
        hash_password("")
    assert verify_password("x", "not-a-hash") is False
    assert verify_password("x", "bcrypt$aa$bb") is False
    assert verify_password("x", "scrypt$zz$yy") is False


def test_oauth_public_origin_redirect(monkeypatch) -> None:
    from podcast_mcp.services.share_auth.oauth_credentials import _default_redirect

    monkeypatch.delenv("PODCAST_GOOGLE_OAUTH_REDIRECT_URI", raising=False)
    monkeypatch.setenv("PODCAST_PUBLIC_ORIGIN", "https://share.example.test")
    assert _default_redirect("google") == "https://share.example.test/auth/callback/google"


def test_parse_google_top_level_and_bad_json(tmp_path, monkeypatch) -> None:
    from podcast_mcp.services.share_auth.oauth_credentials import (
        _parse_google_json,
        oauth_providers_available,
    )

    cid, secret = _parse_google_json({"client_id": "a", "client_secret": "b"})
    assert cid == "a" and secret == "b"
    with pytest.raises(ValueError):
        _parse_google_json({"web": {"client_id": ""}})

    cfg = tmp_path / "cfg"
    cfg.mkdir()
    monkeypatch.setenv("PODCAST_CONFIG_DIR", str(cfg))
    monkeypatch.delenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("PODCAST_GITHUB_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("PODCAST_GITHUB_OAUTH_CLIENT_SECRET", raising=False)
    (cfg / "google-oauth-client.json").write_text("{not json", encoding="utf-8")
    (cfg / "github-oauth.json").write_text("[]", encoding="utf-8")
    assert load_google_oauth() is None
    assert load_github_oauth() is None
    assert oauth_providers_available() == {"google": False, "github": False}

    (cfg / "google-oauth-client.json").write_text(
        json.dumps({"web": {"client_id": "x", "client_secret": ""}}),
        encoding="utf-8",
    )
    assert load_google_oauth() is None
    (cfg / "github-oauth.json").write_text(json.dumps({"client_id": "only"}), encoding="utf-8")
    assert load_github_oauth() is None


def test_authorization_url_and_github_exchange(monkeypatch) -> None:
    from podcast_mcp.services.share_auth.oauth_flow import authorization_url

    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", "gid")
    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", "gsec")
    monkeypatch.setenv("PODCAST_GITHUB_OAUTH_CLIENT_ID", "hid")
    monkeypatch.setenv("PODCAST_GITHUB_OAUTH_CLIENT_SECRET", "hsec")
    monkeypatch.setenv(
        "PODCAST_GOOGLE_OAUTH_REDIRECT_URI",
        "http://127.0.0.1:8765/auth/callback/google",
    )
    monkeypatch.setenv(
        "PODCAST_GITHUB_OAUTH_REDIRECT_URI",
        "http://127.0.0.1:8765/auth/callback/github",
    )
    g_url, g_cfg = authorization_url("google", state="s", code_challenge="cc")
    assert "accounts.google.com" in g_url and g_cfg.client_id == "gid"
    h_url, h_cfg = authorization_url("github", state="s", code_challenge="cc")
    assert "github.com/login" in h_url and h_cfg.client_id == "hid"
    with pytest.raises(ValueError):
        authorization_url("apple", state="s", code_challenge="cc")

    def post(url, **kwargs):
        return {"access_token": "tok"}

    def get(url, **kwargs):
        if url.endswith("/user/emails"):
            return [
                {"email": "sec@ex.com", "primary": False, "verified": True},
                {"email": "pri@ex.com", "primary": True, "verified": True},
            ]
        return {"id": 99, "login": "octo", "email": None, "name": None}

    profile = exchange_code("github", code="c", code_verifier="v", http_post=post, http_get=get)
    assert profile["email"] == "pri@ex.com"
    assert profile["sub"] == "99"

    def get_with_email(url, **kwargs):
        return {"id": 1, "email": "e@ex.com", "name": "N", "login": "l"}

    p2 = exchange_code(
        "github",
        code="c",
        code_verifier="v",
        http_post=post,
        http_get=get_with_email,
    )
    assert p2["email"] == "e@ex.com" and p2["email_verified"] is True

    with pytest.raises(RuntimeError, match="token exchange failed"):
        exchange_code(
            "google",
            code="c",
            code_verifier="v",
            http_post=lambda *a, **k: {},
            http_get=lambda *a, **k: {},
        )
    with pytest.raises(ValueError):
        exchange_code("apple", code="c", code_verifier="v")


def test_authorization_url_unconfigured(monkeypatch) -> None:
    from podcast_mcp.services.share_auth.oauth_flow import authorization_url

    monkeypatch.delenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("PODCAST_CONFIG_DIR", "/tmp/podcast-mcp-no-oauth-cfg")
    with pytest.raises(RuntimeError, match="Google OAuth"):
        authorization_url("google", state="s", code_challenge="c")


def test_store_acl_sessions_revoke(identity_store: ShareIdentityStore) -> None:
    user = _verified_user(identity_store, "acl@ex.com")
    identity_store.invite_to_share("tok-1", email="acl@ex.com", role="editor")
    assert identity_store.acl_allows("tok-1", user["id"])["role"] == "editor"
    assert identity_store.revoke_acl("tok-1", email="acl@ex.com") is True
    assert identity_store.acl_allows("tok-1", user["id"]) is None

    session = identity_store.create_session(user["id"], ttl_hours=1)
    assert identity_store.resolve_session(session)["id"] == user["id"]
    identity_store.revoke_session(session)
    assert identity_store.resolve_session(session) is None
    assert identity_store.resolve_session(None) is None
    assert identity_store.resolve_agent_credential("not-an-agent") is None
    assert identity_store.verify_email_password("acl@ex.com", "wrong") is None
    with pytest.raises(ValueError):
        identity_store.revoke_acl("tok-1")


def test_passkey_fails_closed_by_default_and_rejects_hmac_proof(
    identity_store, monkeypatch
) -> None:
    import hashlib
    import hmac

    monkeypatch.delenv("PODCAST_WEBAUTHN_TEST_MODE", raising=False)
    user = _verified_user(identity_store, "pk2@ex.com")

    # Registration without attestation fields fails closed under default settings.
    begin = begin_registration(identity_store, user)
    with pytest.raises(CodedValueError) as reg_exc:
        finish_registration(
            identity_store,
            user,
            credential_id="cred-hmac",
            public_key_b64="pk-secret",
            challenge=begin["publicKey"]["challenge"],
        )
    assert reg_exc.value.code == "passkey_signature_required"
    assert identity_store.list_passkeys(user["id"]) == []

    # Opt in to test mode to seed a passkey record for authentication checks.
    monkeypatch.setenv("PODCAST_WEBAUTHN_TEST_MODE", "1")
    begin = begin_registration(identity_store, user)
    finish_registration(
        identity_store,
        user,
        credential_id="cred-hmac",
        public_key_b64="pk-secret",
        challenge=begin["publicKey"]["challenge"],
    )

    # Under both unset default and explicit "0", unsigned login and HMAC proof are rejected.
    for env_val in (None, "0", "true"):
        if env_val is None:
            monkeypatch.delenv("PODCAST_WEBAUTHN_TEST_MODE", raising=False)
        else:
            monkeypatch.setenv("PODCAST_WEBAUTHN_TEST_MODE", env_val)

        auth = begin_authentication(identity_store, email="pk2@ex.com")
        ch = auth["publicKey"]["challenge"]
        with pytest.raises(CodedValueError) as unsigned_exc:
            finish_authentication(
                identity_store,
                credential_id="cred-hmac",
                challenge=ch,
            )
        assert unsigned_exc.value.code == "passkey_signature_required"

        auth2 = begin_authentication(identity_store, email="pk2@ex.com")
        ch2 = auth2["publicKey"]["challenge"]
        hmac_proof = hmac.new(b"pk-secret", ch2.encode("utf-8"), hashlib.sha256).hexdigest()
        with pytest.raises(CodedValueError) as hmac_exc:
            finish_authentication(
                identity_store,
                credential_id="cred-hmac",
                challenge=ch2,
                signature=hmac_proof,
            )
        assert hmac_exc.value.code == "passkey_signature_required"

    # HTTP routes reject unsigned / HMAC logins and fail closed with 503 when WebAuthn verifier is absent.
    monkeypatch.delenv("PODCAST_WEBAUTHN_TEST_MODE", raising=False)
    client = TestClient(create_app())
    client.post("/auth/password/login", json={"email": "pk2@ex.com", "password": "password1"})
    reg_begin = client.post("/auth/passkey/register/begin").json()
    reg_missing = client.post(
        "/auth/passkey/register/finish",
        json={
            "credential_id": "cred-http-unverified",
            "public_key_b64": "pk-secret",
            "challenge": reg_begin["publicKey"]["challenge"],
        },
    )
    assert reg_missing.status_code == 400
    assert reg_missing.headers[ERROR_CODE_HEADER] == "passkey_signature_required"

    reg_begin2 = client.post("/auth/passkey/register/begin").json()
    reg_unavail = client.post(
        "/auth/passkey/register/finish",
        json={
            "credential_id": "cred-http-unverified",
            "public_key_b64": "pk-secret",
            "challenge": reg_begin2["publicKey"]["challenge"],
            "attestation_object": "att",
            "client_data_json": "cd",
        },
    )
    assert reg_unavail.status_code == 503
    assert reg_unavail.headers[ERROR_CODE_HEADER] == "passkey_verification_unavailable"

    client.post("/auth/logout")
    assert client.get("/auth/me").status_code == 401

    login_begin = client.post("/auth/passkey/login/begin", json={"email": "pk2@ex.com"}).json()
    login_ch = login_begin["publicKey"]["challenge"]
    hmac_sig = hmac.new(b"pk-secret", login_ch.encode("utf-8"), hashlib.sha256).hexdigest()
    login_hmac = client.post(
        "/auth/passkey/login/finish",
        json={"credential_id": "cred-hmac", "challenge": login_ch, "signature": hmac_sig},
    )
    assert login_hmac.status_code == 400
    assert login_hmac.headers[ERROR_CODE_HEADER] == "passkey_signature_required"
    assert client.get("/auth/me").status_code == 401

    login_begin2 = client.post("/auth/passkey/login/begin", json={"email": "pk2@ex.com"}).json()
    login_unavail = client.post(
        "/auth/passkey/login/finish",
        json={
            "credential_id": "cred-hmac",
            "challenge": login_begin2["publicKey"]["challenge"],
            "authenticator_data": "ad",
            "client_data_json": "cd",
            "signature": "sig",
        },
    )
    assert login_unavail.status_code == 503
    assert login_unavail.headers[ERROR_CODE_HEADER] == "passkey_verification_unavailable"
    assert client.get("/auth/me").status_code == 401


def test_secure_cookie_flag(monkeypatch) -> None:
    from podcast_mcp.gui.routes import auth as auth_routes

    monkeypatch.setenv("PODCAST_AUTH_COOKIE_SECURE", "true")
    assert auth_routes._secure_cookie() is True
    monkeypatch.delenv("PODCAST_AUTH_COOKIE_SECURE", raising=False)
    assert auth_routes._secure_cookie() is False


def test_auth_http_password_logout_me_passkeys(identity_store, monkeypatch) -> None:
    monkeypatch.delenv("PODCAST_AUTH_COOKIE_SECURE", raising=False)
    monkeypatch.setenv("PODCAST_WEBAUTHN_TEST_MODE", "1")
    client = TestClient(create_app())
    assert client.get("/auth/login").status_code == 200
    assert client.get("/auth/me").status_code == 401

    bad = client.post(
        "/auth/password/register",
        json={"email": "short@ex.com", "password": "short"},
    )
    assert bad.status_code == 400

    reg = client.post(
        "/auth/password/register",
        json={
            "email": "http@ex.com",
            "password": "password1",
            "display_name": "H",
        },
    )
    assert reg.status_code == 200
    assert client.get("/auth/me").status_code == 200

    login = client.post(
        "/auth/password/login",
        json={"email": "http@ex.com", "password": "password1"},
    )
    assert login.status_code == 200
    assert (
        client.post(
            "/auth/password/login",
            json={"email": "http@ex.com", "password": "nope"},
        ).status_code
        == 401
    )

    begin = client.post("/auth/passkey/register/begin")
    assert begin.status_code == 200
    challenge = begin.json()["publicKey"]["challenge"]
    fin = client.post(
        "/auth/passkey/register/finish",
        json={
            "credential_id": "http-cred",
            "public_key_b64": "k",
            "challenge": challenge,
        },
    )
    assert fin.status_code == 200

    client.post("/auth/logout")
    assert client.get("/auth/me").status_code == 401

    start = client.post("/auth/passkey/login/begin", json={"email": "http@ex.com"})
    assert start.status_code == 200
    ch = start.json()["publicKey"]["challenge"]
    done = client.post(
        "/auth/passkey/login/finish",
        json={"credential_id": "http-cred", "challenge": ch},
    )
    assert done.status_code == 200
    assert client.get("/auth/me").status_code == 200


def test_oauth_login_redirect_and_callback(identity_store, monkeypatch) -> None:
    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", "gid")
    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", "gsec")
    monkeypatch.setenv(
        "PODCAST_GOOGLE_OAUTH_REDIRECT_URI",
        "http://testserver/auth/callback/google",
    )
    client = TestClient(create_app())
    assert client.get("/auth/login/apple").status_code == 404
    start = client.get("/auth/login/google?next=/r/demo", follow_redirects=False)
    assert start.status_code == 302
    assert "accounts.google.com" in start.headers["location"]
    assert start.cookies.get("podcast_oauth_next", "").strip('"') == "/r/demo"

    # Missing cookies → invalid state
    assert (
        client.get("/auth/callback/google?code=c&state=bad", follow_redirects=False).status_code
        == 400
    )

    start = client.get("/auth/login/google", follow_redirects=False)
    state = start.cookies.get("podcast_oauth_state")
    verifier = start.cookies.get("podcast_oauth_verifier")
    assert state and verifier

    def fake_exchange(provider, **kwargs):
        return {
            "sub": "g1",
            "email": "oauth@ex.com",
            "email_verified": True,
            "display_name": "O",
        }

    monkeypatch.setattr("podcast_mcp.gui.routes.auth.exchange_code", fake_exchange)
    cb = client.get(
        f"/auth/callback/google?code=abc&state={state}",
        follow_redirects=False,
    )
    assert cb.status_code == 302
    assert client.get("/auth/me").status_code == 200


def test_oauth_login_unconfigured(monkeypatch, identity_store) -> None:
    monkeypatch.delenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("PODCAST_CONFIG_DIR", "/tmp/no-oauth-here-xyz")
    client = TestClient(create_app())
    assert client.get("/auth/login/google").status_code == 503


def test_agent_credential_requires_acl(identity_store, monkeypatch) -> None:
    client = TestClient(create_app())
    client.post(
        "/auth/password/register",
        json={"email": "agentless@ex.com", "password": "password1"},
    )
    denied = client.post(
        "/auth/agent-credential",
        json={"share_token": "nope"},
    )
    assert denied.status_code == 403
    anon = TestClient(create_app())
    assert anon.post("/auth/agent-credential", json={"share_token": "x"}).status_code == 401


def test_magic_link_invalid_and_expired(identity_store: ShareIdentityStore) -> None:
    client = TestClient(create_app())
    assert (
        client.get("/auth/magic-link/consume?token=garbage", follow_redirects=False).status_code
        == 400
    )
    raw = identity_store.create_magic_link("exp@ex.com", ttl_minutes=-1)
    # negative ttl still stores past expiry via timedelta - consume should fail
    # (expires_at in the past)
    from datetime import datetime, timedelta

    # Force-expire by rewriting
    th = __import__("hashlib").sha256(raw.encode()).hexdigest()
    identity_store._conn.execute(
        "UPDATE magic_links SET expires_at = ? WHERE token_hash = ?",
        (
            (datetime.now(UTC) - timedelta(hours=1)).isoformat(),
            th,
        ),
    )
    identity_store._conn.commit()
    assert identity_store.consume_magic_link(raw) is None


def test_upsert_unverified_and_by_sub(identity_store: ShareIdentityStore) -> None:
    with pytest.raises(ValueError):
        identity_store.upsert_user_from_oidc(
            provider="google", subject="s", email="", email_verified=True
        )
    with pytest.raises(ValueError):
        identity_store.upsert_user_from_oidc(
            provider="apple", subject="s", email="a@b.com", email_verified=True
        )
    u = identity_store.upsert_user_from_oidc(
        provider="google",
        subject="sub-x",
        email="x@ex.com",
        email_verified=False,
        display_name="X",
    )
    again = identity_store.upsert_user_from_oidc(
        provider="google",
        subject="sub-x",
        email="x2@ex.com",
        email_verified=True,
        display_name="X2",
    )
    assert u["id"] == again["id"]


def test_oauth_flow_unconfigured_and_token_failures(monkeypatch) -> None:
    from podcast_mcp.services.share_auth.oauth_flow import authorization_url

    monkeypatch.delenv("PODCAST_GITHUB_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("PODCAST_GITHUB_OAUTH_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("PODCAST_CONFIG_DIR", "/tmp/no-gh-oauth")
    with pytest.raises(RuntimeError, match="GitHub OAuth"):
        authorization_url("github", state="s", code_challenge="c")

    monkeypatch.delenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="Google OAuth"):
        exchange_code(
            "google",
            code="c",
            code_verifier="v",
            http_post=lambda *a, **k: {"access_token": "t"},
            http_get=lambda *a, **k: {},
        )

    monkeypatch.setenv("PODCAST_GITHUB_OAUTH_CLIENT_ID", "hid")
    monkeypatch.setenv("PODCAST_GITHUB_OAUTH_CLIENT_SECRET", "hsec")
    with pytest.raises(RuntimeError, match="GitHub token"):
        exchange_code(
            "github",
            code="c",
            code_verifier="v",
            http_post=lambda *a, **k: {},
            http_get=lambda *a, **k: {},
        )

    monkeypatch.delenv("PODCAST_GITHUB_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("PODCAST_GITHUB_OAUTH_CLIENT_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="GitHub OAuth"):
        exchange_code(
            "github",
            code="c",
            code_verifier="v",
            http_post=lambda *a, **k: {"access_token": "t"},
            http_get=lambda *a, **k: {},
        )

    monkeypatch.setenv("PODCAST_GITHUB_OAUTH_CLIENT_ID", "hid")
    monkeypatch.setenv("PODCAST_GITHUB_OAUTH_CLIENT_SECRET", "hsec")

    def get_empty_emails(url, **kwargs):
        if url.endswith("/emails"):
            return []
        return {"id": 7, "email": None, "login": "z"}

    profile = exchange_code(
        "github",
        code="c",
        code_verifier="v",
        http_post=lambda *a, **k: {"access_token": "t"},
        http_get=get_empty_emails,
    )
    assert profile["email"] == ""


def test_passkey_error_paths(identity_store: ShareIdentityStore, monkeypatch) -> None:
    monkeypatch.setenv("PODCAST_WEBAUTHN_TEST_MODE", "1")
    user = identity_store.register_email_password("err@ex.com", "password1")[0]
    with pytest.raises(ValueError, match="registration challenge"):
        finish_registration(
            identity_store,
            user,
            credential_id="c",
            public_key_b64="k",
            challenge="missing",
        )
    begin = begin_registration(identity_store, user)
    finish_registration(
        identity_store,
        user,
        credential_id="c1",
        public_key_b64="k1",
        challenge=begin["publicKey"]["challenge"],
    )
    with pytest.raises(ValueError, match="authentication challenge"):
        finish_authentication(identity_store, credential_id="c1", challenge="nope")
    auth = begin_authentication(identity_store, email="err@ex.com")
    with pytest.raises(ValueError, match="unknown passkey"):
        finish_authentication(
            identity_store,
            credential_id="missing",
            challenge=auth["publicKey"]["challenge"],
        )
    auth = begin_authentication(identity_store, email="err@ex.com")
    other = identity_store.register_email_password("other2@ex.com", "password1")[0]
    begin2 = begin_registration(identity_store, other)
    finish_registration(
        identity_store,
        other,
        credential_id="other-cred",
        public_key_b64="ko",
        challenge=begin2["publicKey"]["challenge"],
    )
    with pytest.raises(ValueError, match="does not match"):
        finish_authentication(
            identity_store,
            credential_id="other-cred",
            challenge=auth["publicKey"]["challenge"],
        )
    monkeypatch.setenv("PODCAST_WEBAUTHN_TEST_MODE", "0")
    auth = begin_authentication(identity_store, email="err@ex.com")
    ch = auth["publicKey"]["challenge"]
    with pytest.raises(CodedValueError) as exc_info:
        finish_authentication(
            identity_store,
            credential_id="c1",
            challenge=ch,
            signature="deadbeef",
        )
    assert exc_info.value.code == "passkey_signature_required"
    auth_blank = begin_authentication(identity_store, email="err@ex.com")
    with pytest.raises(CodedValueError) as blank_exc:
        finish_authentication(
            identity_store,
            credential_id="c1",
            challenge=auth_blank["publicKey"]["challenge"],
            authenticator_data="   ",
            client_data_json="cd",
            signature="sig",
        )
    assert blank_exc.value.code == "passkey_signature_required"
    begin_authentication(identity_store)  # no email
    monkeypatch.setenv("PODCAST_WEBAUTHN_RP_ID", "  ")
    begin_registration(identity_store, user)


def test_auth_me_bearer_and_oauth_errors(identity_store, monkeypatch) -> None:
    client = TestClient(create_app())
    store = identity_store
    user = store.register_email_password("bear@ex.com", "password1")[0]
    session = store.create_session(user["id"])
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {session}"})
    assert me.status_code == 200

    assert (
        client.get("/auth/callback/google?error=access_denied", follow_redirects=False).status_code
        == 400
    )
    assert client.get("/auth/callback/google", follow_redirects=False).status_code == 400
    assert (
        client.get("/auth/callback/apple?code=c&state=s", follow_redirects=False).status_code == 404
    )

    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", "gid")
    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", "gsec")
    monkeypatch.setenv(
        "PODCAST_GOOGLE_OAUTH_REDIRECT_URI",
        "http://testserver/auth/callback/google",
    )
    start = client.get("/auth/login/google", follow_redirects=False)
    state = start.cookies.get("podcast_oauth_state")

    def boom(*a, **k):
        raise RuntimeError("nope")

    monkeypatch.setattr("podcast_mcp.gui.routes.auth.exchange_code", boom)
    assert (
        client.get(
            f"/auth/callback/google?code=x&state={state}",
            follow_redirects=False,
        ).status_code
        == 400
    )

    start = client.get("/auth/login/google", follow_redirects=False)
    state = start.cookies.get("podcast_oauth_state")

    def no_email(*a, **k):
        return {"sub": "1", "email": "", "email_verified": True}

    monkeypatch.setattr("podcast_mcp.gui.routes.auth.exchange_code", no_email)
    assert (
        client.get(
            f"/auth/callback/google?code=x&state={state}",
            follow_redirects=False,
        ).status_code
        == 400
    )


def test_auth_passkey_http_errors(identity_store, monkeypatch) -> None:
    client = TestClient(create_app())
    assert client.post("/auth/passkey/register/begin").status_code == 401
    assert (
        client.post(
            "/auth/passkey/register/finish",
            json={
                "credential_id": "x",
                "public_key_b64": "y",
                "challenge": "z",
            },
        ).status_code
        == 401
    )
    client.post(
        "/auth/password/register",
        json={"email": "pkhttp@ex.com", "password": "password1"},
    )
    bad = client.post(
        "/auth/passkey/register/finish",
        json={
            "credential_id": "x",
            "public_key_b64": "y",
            "challenge": "bad",
        },
    )
    assert bad.status_code == 400
    assert (
        client.post(
            "/auth/passkey/login/finish",
            json={"credential_id": "x", "challenge": "bad"},
        ).status_code
        == 400
    )


def test_magic_link_redirects_to_share(identity_store, monkeypatch) -> None:
    client = TestClient(create_app())
    raw = identity_store.create_magic_link("shareme@ex.com", share_token="cool-name-token")
    resp = client.get(f"/auth/magic-link/consume?token={raw}", follow_redirects=False)
    assert resp.status_code == 302
    assert resp.headers["location"] == "/r/cool-name-token"


def test_passkey_webauthn_stub_paths(identity_store, monkeypatch) -> None:
    import importlib.util

    monkeypatch.setenv("PODCAST_WEBAUTHN_TEST_MODE", "0")
    user = identity_store.register_email_password("wa@ex.com", "password1")[0]
    begin = begin_registration(identity_store, user)
    with pytest.raises(CodedValueError, match=r"webauthn|configure") as reg_stub_exc:
        finish_registration(
            identity_store,
            user,
            credential_id="wa1",
            public_key_b64="k",
            challenge=begin["publicKey"]["challenge"],
            attestation_object="att",
            client_data_json="cd",
        )
    assert reg_stub_exc.value.code == "passkey_verification_unavailable"
    # Re-register in test mode then hit auth webauthn stub
    monkeypatch.setenv("PODCAST_WEBAUTHN_TEST_MODE", "1")
    begin = begin_registration(identity_store, user)
    finish_registration(
        identity_store,
        user,
        credential_id="wa1",
        public_key_b64="k",
        challenge=begin["publicKey"]["challenge"],
    )
    monkeypatch.setenv("PODCAST_WEBAUTHN_TEST_MODE", "0")
    auth = begin_authentication(identity_store, email="wa@ex.com")
    with pytest.raises(CodedValueError, match=r"webauthn|configure") as auth_stub_exc:
        finish_authentication(
            identity_store,
            credential_id="wa1",
            challenge=auth["publicKey"]["challenge"],
            authenticator_data="ad",
            client_data_json="cd",
            signature="sig",
        )
    assert auth_stub_exc.value.code == "passkey_verification_unavailable"

    # Also verify fail-closed path when find_spec("webauthn") is non-None.
    monkeypatch.setattr(
        importlib.util, "find_spec", lambda name: object() if name == "webauthn" else None
    )
    begin2 = begin_registration(identity_store, user)
    with pytest.raises(CodedValueError, match="configure") as reg_cfg_exc:
        finish_registration(
            identity_store,
            user,
            credential_id="wa2",
            public_key_b64="k",
            challenge=begin2["publicKey"]["challenge"],
            attestation_object="att",
            client_data_json="cd",
        )
    assert reg_cfg_exc.value.code == "passkey_verification_unavailable"
    auth2 = begin_authentication(identity_store, email="wa@ex.com")
    with pytest.raises(CodedValueError, match="configure") as auth_cfg_exc:
        finish_authentication(
            identity_store,
            credential_id="wa1",
            challenge=auth2["publicKey"]["challenge"],
            authenticator_data="ad",
            client_data_json="cd",
            signature="sig",
        )
    assert auth_cfg_exc.value.code == "passkey_verification_unavailable"


def test_expired_session_and_policy_bearer(identity_store: ShareIdentityStore) -> None:
    from datetime import datetime, timedelta

    from starlette.requests import Request as StarletteRequest

    from podcast_mcp.services.share_auth.policy import extract_bearer

    user = identity_store.register_email_password("exp@ex.com", "password1")[0]
    raw = identity_store.create_session(user["id"])
    th = __import__("hashlib").sha256(raw.encode()).hexdigest()
    identity_store._conn.execute(
        "UPDATE sessions SET expires_at = ? WHERE token_hash = ?",
        ((datetime.now(UTC) - timedelta(days=1)).isoformat(), th),
    )
    identity_store._conn.commit()
    assert identity_store.resolve_session(raw) is None

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "headers": [(b"authorization", b"Token nope")],
        "client": ("127.0.0.1", 123),
        "server": ("test", 80),
    }
    req = StarletteRequest(scope)
    assert extract_bearer(req) is None
    assert access_required(None) is False
    assert access_required({}) is False


def test_middleware_options_and_unknown_token(identity_store, monkeypatch) -> None:
    client = TestClient(create_app())
    # OPTIONS bypasses ACL enforcement
    assert client.options("/api/review/any-token/project").status_code in {200, 204, 405}
    assert client.get("/api/review/definitely-missing/project").status_code == 404


def test_public_mcp_path_enforces_share_identity(
    minimal_project, sample_wav, tmp_workspace, identity_store, monkeypatch
) -> None:
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="mcp-public-id")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "mcp"],
        general_access="link",
        require_sign_in=True,
    )
    token = share["token"]
    identity_store.invite_to_share(token, email="mcp-public@example.com")
    client = TestClient(create_app())
    assert client.get(f"/mcp/{token}").status_code == 401
    assert (
        client.post(
            f"/mcp/{token}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}},
        ).status_code
        == 401
    )
    client.post(
        "/auth/password/register",
        json={"email": "mcp-public@example.com", "password": "password1"},
    )
    assert client.get(f"/mcp/{token}").status_code == 200


def test_restricted_share_ws_requires_auth(
    minimal_project, sample_wav, tmp_workspace, identity_store, monkeypatch
):
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="ws-restricted")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        capabilities=["play", "view"],
        general_access="restricted",
    )
    token = share["token"]
    identity_store.invite_to_share(token, email="ws@example.com", role="viewer")
    client = TestClient(create_app())
    try:
        with client.websocket_connect(f"/api/review/{token}/daw/ws") as ws_conn:
            ws_conn.receive_json()
            raise AssertionError("expected websocket close without auth")
    except Exception:
        pass
    client.post(
        "/auth/password/register",
        json={"email": "ws@example.com", "password": "password1"},
    )
    with client.websocket_connect(f"/api/review/{token}/daw/ws") as ws_conn:
        msg = ws_conn.receive_json()
        assert msg.get("type") == "Snapshot" or "plane" in msg


def test_get_identity_store_singleton(tmp_path, monkeypatch) -> None:
    from podcast_mcp.services.share_auth.store import (
        get_identity_store,
        reset_identity_store_for_tests,
    )

    db = tmp_path / "singleton.sqlite"
    monkeypatch.setenv("PODCAST_SHARE_IDENTITY", str(db))
    reset_identity_store_for_tests()
    a = get_identity_store()
    b = get_identity_store()
    assert a is b
    other = get_identity_store(tmp_path / "other.sqlite")
    assert other is not a
    other.close()
    reset_identity_store_for_tests()


def test_github_emails_verified_fallback(monkeypatch) -> None:
    monkeypatch.setenv("PODCAST_GITHUB_OAUTH_CLIENT_ID", "hid")
    monkeypatch.setenv("PODCAST_GITHUB_OAUTH_CLIENT_SECRET", "hsec")

    def get(url, **kwargs):
        if url.endswith("/emails"):
            return [{"email": "only@ex.com", "primary": False, "verified": True}]
        return {"id": 3, "email": None, "login": "u"}

    profile = exchange_code(
        "github",
        code="c",
        code_verifier="v",
        http_post=lambda *a, **k: {"access_token": "t"},
        http_get=get,
    )
    assert profile["email"] == "only@ex.com"


def test_expired_agent_and_require_sign_in_flag(identity_store: ShareIdentityStore) -> None:
    from datetime import datetime, timedelta

    from podcast_mcp.services.share_auth.access import access_required

    user = identity_store.register_email_password("ag@ex.com", "password1")[0]
    raw = identity_store.mint_agent_credential("share-t", user["id"], ttl_hours=1)
    th = __import__("hashlib").sha256(raw.encode()).hexdigest()
    identity_store._conn.execute(
        "UPDATE agent_credentials SET expires_at = ? WHERE token_hash = ?",
        ((datetime.now(UTC) - timedelta(hours=1)).isoformat(), th),
    )
    identity_store._conn.commit()
    assert identity_store.resolve_agent_credential(raw) is None
    assert access_required({"general_access": "link", "require_sign_in": True}) is True
    identity_store.invite_to_share("share-t", email="ag@ex.com", role="viewer")
    assert identity_store.revoke_acl("share-t", user_id=user["id"]) is True


def test_resolve_principal_from_headers(identity_store: ShareIdentityStore) -> None:
    from podcast_mcp.services.share_auth.policy import (
        SESSION_COOKIE,
        resolve_principal_from_headers,
    )

    user = identity_store.register_email_password("hdr@ex.com", "password1")[0]
    raw_agent = identity_store.mint_agent_credential("tok-a", user["id"], ttl_hours=1)
    assert (
        resolve_principal_from_headers(
            {"authorization": f"Bearer {raw_agent}"},
            {},
            share_token="other-token",
            store=identity_store,
        )
        is None
    )
    identity_store.invite_to_share("tok-a", email="hdr@ex.com", role="viewer")
    agent = resolve_principal_from_headers(
        {"authorization": f"Bearer {raw_agent}"},
        {},
        share_token="tok-a",
        store=identity_store,
    )
    assert agent is not None
    assert agent.source == "agent"
    assert resolve_principal_from_headers({}, {}, share_token="tok-a", store=identity_store) is None
    assert (
        resolve_principal_from_headers(
            {},
            {SESSION_COOKIE: "nope"},
            share_token="tok-a",
            store=identity_store,
        )
        is None
    )
    sess = identity_store.create_session(user["id"])
    session = resolve_principal_from_headers(
        {},
        {SESSION_COOKIE: sess},
        share_token="tok-a",
        store=identity_store,
    )
    assert session is not None
    assert session.source == "session"


def test_register_existing_password_conflict(identity_store: ShareIdentityStore) -> None:
    client = TestClient(create_app())
    first = client.post(
        "/auth/password/register", json={"email": "dup@ex.com", "password": "password1"}
    )
    assert first.status_code == 200
    second = TestClient(create_app()).post(
        "/auth/password/register", json={"email": "dup@ex.com", "password": "password2"}
    )
    assert second.status_code == 409
    assert second.headers["X-Sharecut-Error-Code"] == "account_exists"
    login = TestClient(create_app())
    assert (
        login.post(
            "/auth/password/login", json={"email": "dup@ex.com", "password": "password1"}
        ).status_code
        == 200
    )
    assert (
        login.post(
            "/auth/password/login", json={"email": "dup@ex.com", "password": "password2"}
        ).status_code
        == 401
    )


def test_register_same_password_signs_in(identity_store: ShareIdentityStore) -> None:
    body = {"email": "same@ex.com", "password": "password1"}
    assert TestClient(create_app()).post("/auth/password/register", json=body).status_code == 200
    again = TestClient(create_app()).post("/auth/password/register", json=body)
    assert again.status_code == 200
    assert again.json()["session"]


def test_register_claims_invited_passwordless_email(identity_store: ShareIdentityStore) -> None:
    identity_store.invite_to_share("tok-claim", email="invited@ex.com")
    client = TestClient(create_app())
    reg = client.post(
        "/auth/password/register", json={"email": "invited@ex.com", "password": "password1"}
    )
    assert reg.status_code == 200
    login = TestClient(create_app()).post(
        "/auth/password/login", json={"email": "invited@ex.com", "password": "password1"}
    )
    assert login.status_code == 200


def _seed_verified_passwordless(store: ShareIdentityStore, email: str) -> None:
    store.create_or_get_email_user(email, email_verified=True)


def _seed_unverified_oidc(store: ShareIdentityStore, email: str) -> None:
    store.upsert_user_from_oidc(
        provider="google", subject="g-unverified", email=email, email_verified=False
    )


def _seed_unverified_github(store: ShareIdentityStore, email: str) -> None:
    store.upsert_user_from_oidc(
        provider="github", subject="gh-unverified", email=email, email_verified=False
    )


def _seed_verified_with_password(store: ShareIdentityStore, email: str) -> None:
    _verified_user(store, email)


@pytest.mark.parametrize(
    "seed",
    [
        _seed_verified_passwordless,
        _seed_unverified_oidc,
        _seed_unverified_github,
        _seed_verified_with_password,
    ],
)
def test_register_existing_account_is_conflict(identity_store: ShareIdentityStore, seed) -> None:
    email = "existing@ex.com"
    seed(identity_store, email)
    before = identity_store.get_user_by_email(email)
    reg = TestClient(create_app()).post(
        "/auth/password/register", json={"email": email, "password": "password1"}
    )
    assert reg.status_code == 409
    assert reg.headers["X-Sharecut-Error-Code"] == "account_exists"
    assert not reg.cookies
    assert before is not None
    assert _session_count(identity_store, before["id"]) == 0
    if seed is not _seed_verified_with_password:
        assert identity_store.verify_email_password(email, "password1") is None


def test_register_concurrent_passwordless_single_winner(tmp_path) -> None:
    db = tmp_path / "race.sqlite"
    stores = [ShareIdentityStore(db), ShareIdentityStore(db)]
    try:
        stores[0].create_or_get_email_user("race@ex.com")
        barrier = threading.Barrier(2)
        results: dict[str, bool] = {}

        def attempt(store: ShareIdentityStore, password: str) -> None:
            barrier.wait()
            results[password] = store.register_email_password("race@ex.com", password)[1]

        threads = [
            threading.Thread(target=attempt, args=(store, pw))
            for store, pw in zip(stores, ("password1", "password2"), strict=True)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(results.values()) == [False, True]
        winner = next(pw for pw, ok in results.items() if ok)
        assert stores[0].verify_email_password("race@ex.com", winner) is not None
    finally:
        for store in stores:
            store.close()


def test_create_or_get_email_user_survives_insert_race(tmp_path, monkeypatch) -> None:
    db = tmp_path / "ins.sqlite"
    store = ShareIdentityStore(db)
    rival = ShareIdentityStore(db)
    try:
        original = store.get_user_by_email
        calls: list[str] = []

        def lookup(email: str):
            found = original(email)
            if not calls:
                calls.append(email)
                rival.create_or_get_email_user(email, email_verified=True)
            return found

        monkeypatch.setattr(store, "get_user_by_email", lookup)
        user = store.create_or_get_email_user("ins@ex.com")
        assert calls == ["ins@ex.com"]
        assert user["email"] == "ins@ex.com"
        assert user["email_verified"] is True
    finally:
        store.close()
        rival.close()


def _attacker_account(store: ShareIdentityStore, email: str) -> tuple[dict, str]:
    user = store.register_email_password(email, "attackerpw1")[0]
    store.invite_to_share("tok-hijack", email=email, role="commenter")
    session = store.create_session(user["id"])
    assert store.resolve_session(session) is not None
    return user, session


def _assert_attacker_locked_out(
    store: ShareIdentityStore, email: str, user_id: str, session: str
) -> None:
    assert store.get_user(user_id)["email_verified"] is True
    assert store.verify_email_password(email, "attackerpw1") is None
    assert store.resolve_session(session) is None
    assert store.acl_allows("tok-hijack", user_id) is not None


def test_magic_link_verification_drops_pre_registered_credentials(
    identity_store: ShareIdentityStore,
) -> None:
    email = "victim@ex.com"
    user, session = _attacker_account(identity_store, email)
    identity_store.store_passkey(
        credential_id="cred-x", user_id=user["id"], public_key_b64="a", sign_count=0
    )
    agent = identity_store.mint_agent_credential("tok-hijack", user_id=user["id"])
    raw = identity_store.create_magic_link(email)
    consumed = identity_store.consume_magic_link(raw)
    assert consumed is not None
    assert consumed["user"]["id"] == user["id"]
    _assert_attacker_locked_out(identity_store, email, user["id"], session)
    assert identity_store.list_passkeys(user["id"]) == []
    assert identity_store.resolve_agent_credential(agent) is None
    fresh = identity_store.create_session(user["id"])
    assert identity_store.resolve_session(fresh) is not None


def test_oidc_email_merge_drops_pre_registered_credentials(
    identity_store: ShareIdentityStore,
) -> None:
    email = "victim2@ex.com"
    user, session = _attacker_account(identity_store, email)
    merged = identity_store.upsert_user_from_oidc(
        provider="google", subject="g-ph", email=email, email_verified=True
    )
    assert merged["id"] == user["id"]
    _assert_attacker_locked_out(identity_store, email, user["id"], session)


def test_magic_link_keeps_credentials_of_already_verified_account(
    identity_store: ShareIdentityStore,
) -> None:
    email = "verified@ex.com"
    user = _verified_user(identity_store, email)
    session = identity_store.create_session(user["id"])
    identity_store.store_passkey(
        credential_id="cred-v", user_id=user["id"], public_key_b64="a", sign_count=0
    )
    raw = identity_store.create_magic_link(email)
    assert identity_store.consume_magic_link(raw) is not None
    assert identity_store.verify_email_password(email, "password1") is not None
    assert identity_store.resolve_session(session) is not None
    assert len(identity_store.list_passkeys(user["id"])) == 1


def test_magic_link_for_new_email_creates_verified_user(
    identity_store: ShareIdentityStore,
) -> None:
    raw = identity_store.create_magic_link("brandnew@ex.com", share_token="tok-new")
    consumed = identity_store.consume_magic_link(raw)
    assert consumed is not None
    assert consumed["share_token"] == "tok-new"
    assert consumed["user"]["email_verified"] is True
    assert (
        identity_store.resolve_session(identity_store.create_session(consumed["user"]["id"]))
        is not None
    )


def _session_count(store: ShareIdentityStore, user_id: str) -> int:
    row = store._conn.execute(
        "SELECT COUNT(*) AS n FROM sessions WHERE user_id = ?", (user_id,)
    ).fetchone()
    return int(row["n"])


def _verify_after_register(monkeypatch) -> None:
    original = ShareIdentityStore.register_email_password

    def racing(self, email, password, **kwargs):
        user, ok = original(self, email, password, **kwargs)
        self.mark_email_verified(user["id"])
        return user, ok

    monkeypatch.setattr(ShareIdentityStore, "register_email_password", racing)


def test_register_signed_in_path_rejects_session_when_verified_mid_flight(
    identity_store: ShareIdentityStore, monkeypatch
) -> None:
    client = TestClient(create_app())
    body = {"email": "race-in@example.com", "password": "password1"}
    assert client.post("/auth/password/register", json=body).status_code == 200
    client.cookies.clear()
    _verify_after_register(monkeypatch)
    resp = client.post("/auth/password/register", json=body)
    assert resp.status_code == 409
    assert resp.headers["X-Sharecut-Error-Code"] == "account_exists"
    assert not resp.cookies
    user = identity_store.get_user_by_email("race-in@example.com")
    assert user is not None
    assert _session_count(identity_store, user["id"]) == 0


def test_register_password_set_path_rejects_session_when_verified_mid_flight(
    identity_store: ShareIdentityStore, monkeypatch
) -> None:
    invited = identity_store.create_or_get_email_user("race-set@example.com")
    _verify_after_register(monkeypatch)
    client = TestClient(create_app())
    resp = client.post(
        "/auth/password/register",
        json={"email": "race-set@example.com", "password": "password1"},
    )
    assert resp.status_code == 409
    assert resp.headers["X-Sharecut-Error-Code"] == "account_exists"
    assert not resp.cookies
    assert _session_count(identity_store, invited["id"]) == 0


def test_register_normal_flow_returns_working_session(
    identity_store: ShareIdentityStore,
) -> None:
    client = TestClient(create_app())
    resp = client.post(
        "/auth/password/register",
        json={"email": "normal-reg@example.com", "password": "password1"},
    )
    assert resp.status_code == 200
    assert resp.cookies
    assert identity_store.resolve_session(resp.json()["session"]) is not None


_HOSTILE_NEXT = [
    "https://evil.example",
    "//evil.example",
    "/\\evil.example",
    "javascript:alert(1)",
    "%2F%2Fevil.example",
    "%5cevil",
]
_HOSTILE_NEXT_QUERY_ONLY = [" /evil.example", "/\u00e9vil"]


@pytest.mark.parametrize("hostile", _HOSTILE_NEXT + _HOSTILE_NEXT_QUERY_ONLY)
def test_magic_link_issue_drops_hostile_next(identity_store, monkeypatch, hostile) -> None:
    monkeypatch.setenv("PODCAST_MAGIC_LINK_PRINT", "1")
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    ml = client.post("/auth/magic-link", json={"email": "nx@example.com", "next": hostile})
    assert ml.status_code == 200
    query = parse_qs(urlsplit(ml.json()["dev_link"]).query)
    assert query["next"] == ["/"]


@pytest.mark.parametrize("hostile", _HOSTILE_NEXT + _HOSTILE_NEXT_QUERY_ONLY)
def test_magic_link_consume_redirects_hostile_next_to_root(identity_store, hostile) -> None:
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    raw = identity_store.create_magic_link("nx@example.com")
    consumed = client.get(
        "/auth/magic-link/consume",
        params={"token": raw, "next": hostile},
        follow_redirects=False,
    )
    assert consumed.status_code == 302
    assert consumed.headers["location"] == "/"
    assert client.get("/auth/me").status_code == 200


def test_magic_link_consume_keeps_legit_next_and_share_override(identity_store) -> None:
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    for dest in ["/", "/?project=x", "/rec/tok_abc"]:
        raw = identity_store.create_magic_link("ok@example.com")
        r = client.get(f"/auth/magic-link/consume?token={raw}&next={dest}", follow_redirects=False)
        assert r.status_code == 302
        assert r.headers["location"] == dest
    raw = identity_store.create_magic_link("ok@example.com", share_token="sharetok")
    r = client.get(
        f"/auth/magic-link/consume?token={raw}&next=https://evil.example",
        follow_redirects=False,
    )
    assert r.headers["location"] == "/r/sharetok"


@pytest.mark.parametrize("hostile", _HOSTILE_NEXT)
def test_oauth_next_is_validated_on_login_and_callback(
    identity_store, monkeypatch, hostile
) -> None:
    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", "gid")
    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", "gsec")
    monkeypatch.setenv(
        "PODCAST_GOOGLE_OAUTH_REDIRECT_URI", "http://testserver/auth/callback/google"
    )
    client = TestClient(create_app())
    start = client.get("/auth/login/google", params={"next": hostile}, follow_redirects=False)
    assert start.status_code == 302
    assert start.cookies.get("podcast_oauth_next", "").strip('"') in ("", "/")
    state = start.cookies.get("podcast_oauth_state")
    verifier = start.cookies.get("podcast_oauth_verifier")

    # The next cookie is client-settable: a hostile value written directly must still fall back.
    client.cookies.set("podcast_oauth_next", hostile)
    client.cookies.set("podcast_oauth_verifier", verifier)
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.auth.exchange_code",
        lambda provider, **kw: {"sub": "g9", "email": "cb@ex.com", "email_verified": True},
    )
    cb = client.get(
        f"/auth/callback/google?code=abc&state={state}",
        follow_redirects=False,
    )
    assert cb.status_code == 302
    assert cb.headers["location"] == "/"


def test_oauth_callback_keeps_legit_next(identity_store, monkeypatch) -> None:
    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_ID", "gid")
    monkeypatch.setenv("PODCAST_GOOGLE_OAUTH_CLIENT_SECRET", "gsec")
    monkeypatch.setenv(
        "PODCAST_GOOGLE_OAUTH_REDIRECT_URI", "http://testserver/auth/callback/google"
    )
    client = TestClient(create_app())
    start = client.get("/auth/login/google?next=/r/demo", follow_redirects=False)
    state = start.cookies.get("podcast_oauth_state")
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.auth.exchange_code",
        lambda provider, **kw: {"sub": "g8", "email": "ok@ex.com", "email_verified": True},
    )
    cb = client.get(
        f"/auth/callback/google?code=abc&state={state}",
        follow_redirects=False,
    )
    assert cb.headers["location"] == "/r/demo"


def _tight_auth_limits(monkeypatch, **burst: int) -> None:
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    for name in ("REQUEST", "EMAIL", "CONSUME"):
        monkeypatch.setenv(f"PODCAST_AUTH_MAGIC_{name}_RPM", "1")
        monkeypatch.setenv(f"PODCAST_AUTH_MAGIC_{name}_BURST", str(burst.get(name.lower(), 1000)))
    reset_host_limiters_for_tests()


def _magic_post(client, email="m@example.com"):
    return client.post("/auth/magic-link", json={"email": email})


def test_magic_link_request_is_rate_limited_per_peer(identity_store, monkeypatch) -> None:
    _tight_auth_limits(monkeypatch, request=2)
    first = TestClient(create_app(), client=("127.0.0.1", 50000))
    other = TestClient(create_app(), client=("127.0.0.2", 50000))

    assert _magic_post(first, "a@example.com").status_code == 200
    assert _magic_post(first, "b@example.com").status_code == 200
    denied = _magic_post(first, "c@example.com")

    assert denied.status_code == 429
    assert denied.headers["X-Sharecut-Error-Code"] == "rate_limited"
    assert int(denied.headers["Retry-After"]) >= 1
    assert _magic_post(other, "d@example.com").status_code == 200


def test_magic_link_request_is_rate_limited_per_email(identity_store, monkeypatch) -> None:
    _tight_auth_limits(monkeypatch, email=2)
    one = TestClient(create_app(), client=("127.0.0.1", 50000))
    two = TestClient(create_app(), client=("127.0.0.2", 50000))
    three = TestClient(create_app(), client=("127.0.0.3", 50000))

    assert _magic_post(one, "Victim@Example.com").status_code == 200
    assert _magic_post(two, " victim@example.com ").status_code == 200
    denied = _magic_post(three, "victim@example.com")

    assert denied.status_code == 429
    assert denied.headers["X-Sharecut-Error-Code"] == "rate_limited"
    assert _magic_post(three, "someone-else@example.com").status_code == 200


def test_a_denied_magic_link_request_stores_no_link(identity_store, monkeypatch) -> None:
    _tight_auth_limits(monkeypatch, request=1)
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    _magic_post(client)

    assert _magic_post(client).status_code == 429

    rows = identity_store._conn.execute("SELECT COUNT(*) FROM magic_links").fetchone()[0]
    assert rows == 1


def test_magic_link_consume_is_rate_limited_per_peer(identity_store, monkeypatch) -> None:
    _tight_auth_limits(monkeypatch, consume=2)
    client = TestClient(create_app(), client=("127.0.0.1", 50000))
    other = TestClient(create_app(), client=("127.0.0.2", 50000))

    for _ in range(2):
        assert client.get("/auth/magic-link/consume?token=nope").status_code == 400
    denied = client.get("/auth/magic-link/consume?token=nope")

    assert denied.status_code == 429
    assert denied.headers["X-Sharecut-Error-Code"] == "rate_limited"
    assert other.get("/auth/magic-link/consume?token=nope").status_code == 400


def test_the_auth_limits_follow_the_host_off_switch(identity_store, monkeypatch) -> None:
    _tight_auth_limits(monkeypatch, request=1, consume=1)
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "0")
    reset_host_limiters_for_tests()
    client = TestClient(create_app(), client=("127.0.0.1", 50000))

    for _ in range(3):
        assert _magic_post(client).status_code == 200
        assert client.get("/auth/magic-link/consume?token=nope").status_code == 400


def test_default_auth_limits_leave_normal_sign_in_alone(identity_store) -> None:
    client = TestClient(create_app(), client=("127.0.0.1", 50000))

    for index in range(3):
        assert _magic_post(client, f"user{index}@example.com").status_code == 200


@pytest.mark.parametrize(
    ("path", "family", "body", "admitted_status"),
    [
        (
            "/auth/password/login",
            "PASSWORD_LOGIN",
            {"email": "local@example.com", "password": "fixture-password"},
            401,
        ),
        ("/auth/passkey/login/begin", "PASSKEY_BEGIN", {}, 200),
        (
            "/auth/passkey/login/finish",
            "PASSKEY_FINISH",
            {"credential_id": "fixture", "challenge": "fixture"},
            400,
        ),
        ("/auth/agent-credential", "AGENT_CREDENTIAL", {"share_token": "fixture"}, 401),
    ],
)
@pytest.mark.parametrize("enabled", [True, False])
def test_remaining_auth_limits_apply_per_peer(
    identity_store, monkeypatch, path, family, body, admitted_status, enabled
) -> None:
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1" if enabled else "0")
    monkeypatch.setenv(f"PODCAST_AUTH_{family}_RPM", "1")
    monkeypatch.setenv(f"PODCAST_AUTH_{family}_BURST", "1")
    reset_host_limiters_for_tests(clock=lambda: 0.0)
    app = create_app()
    first = TestClient(app, client=("127.0.0.1", 50000))
    other = TestClient(app, client=("127.0.0.2", 50000))

    assert first.post(path, json=body).status_code == admitted_status
    next_response = first.post(path, json=body)
    assert next_response.status_code == (429 if enabled else admitted_status)
    if enabled:
        assert next_response.headers["X-Sharecut-Error-Code"] == "rate_limited"
        assert next_response.headers["Retry-After"] == "60"
    assert other.post(path, json=body).status_code == admitted_status


def test_password_account_limit_uses_the_sign_in_email_across_peers(
    identity_store, monkeypatch
) -> None:
    _verified_user(identity_store, "local@example.com")
    _verified_user(identity_store, "second@example.com")
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_AUTH_PASSWORD_ACCOUNT_RPM", "1")
    monkeypatch.setenv("PODCAST_AUTH_PASSWORD_ACCOUNT_BURST", "1")
    reset_host_limiters_for_tests(clock=lambda: 0.0)
    app = create_app()
    first = TestClient(app, client=("127.0.0.1", 50000))
    other = TestClient(app, client=("127.0.0.2", 50000))
    path = "/auth/password/login"

    assert (
        first.post(path, json={"email": "local@example.com", "password": "password1"}).status_code
        == 200
    )
    denied = other.post(path, json={"email": " LOCAL@Example.com ", "password": "password1"})
    assert denied.status_code == 429
    assert denied.headers["X-Sharecut-Error-Code"] == "rate_limited"
    assert "set-cookie" not in denied.headers
    assert (
        other.post(path, json={"email": "second@example.com", "password": "password1"}).status_code
        == 200
    )
