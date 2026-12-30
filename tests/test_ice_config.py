"""Tests for TURN/STUN ICE config, HMAC-SHA1 minting, provider seam, redaction, and endpoints (#3709)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.server
import json
import logging
import socketserver
import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from podcast_mcp.config.ice import (
    DEFAULT_ICE_STUN_URLS,
    MAX_TURN_TTL_SECONDS,
    MIN_TURN_TTL_SECONDS,
    IceConfig,
)
from podcast_mcp.config.runtime import (
    RuntimeConfigError,
    configured_secrets,
    load_host_runtime_config,
    load_ice_config,
)
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    ReviewService,
    ShareService,
    record_bootstrap,
    resolve_ice_servers,
    sanitize_ice_scope,
    validate_ice_url,
)
from podcast_mcp.services.collaboration.record_share import lookup_record_share
from podcast_mcp.services.record import RecordSessionService
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.service import next_record_client_seq
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests
from podcast_mcp.util.proxy_paths import RELAYED_REQUEST_HEADER
from podcast_mcp.util.redact import redact_secrets, sanitize

ROOT = Path(__file__).resolve().parents[1]


def _expected_hmac_credential(secret: str, username: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), username.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


def _seed_project(minimal_project: Path, sample_wav: Path) -> ProjectWorkspace:
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _find_slash_prefixed_credential(secret: str, scope: str) -> tuple[float, str, str]:
    """Find a deterministic timestamp whose RFC 5389 base64 HMAC-SHA1 credential starts with '/'."""
    for base_ts in range(1_700_000_000, 1_700_005_000):
        expiry = base_ts + 3600
        username = f"{expiry}:{scope}"
        cred = _expected_hmac_credential(secret, username)
        if cred.startswith("/"):
            return float(base_ts), username, cred
    raise AssertionError("could not find slash-prefixed base64 credential")


# ---- STUN default, URL validation, and scope sanitization -----------------------------------


def test_resolve_ice_servers_defaults_to_stun_only() -> None:
    bundle = resolve_ice_servers("sess-1", config=IceConfig(), now_s=1_700_000_000.0)
    assert bundle == {
        "ice_servers": [{"urls": list(DEFAULT_ICE_STUN_URLS)}],
        "expires_at_ms": None,
        "has_turn": False,
    }


def test_resolve_ice_servers_empty_stun_or_incomplete_turn_falls_back_to_stun_only() -> None:
    empty_stun = resolve_ice_servers("sess-1", config=IceConfig(stun_urls=()))
    assert empty_stun["ice_servers"] == [{"urls": list(DEFAULT_ICE_STUN_URLS)}]
    assert empty_stun["has_turn"] is False
    assert empty_stun["expires_at_ms"] is None

    no_secret = resolve_ice_servers(
        "sess-1",
        config=IceConfig(turn_urls=("turn:turn.example.test:3478?transport=udp",), turn_secret=""),
    )
    assert no_secret["has_turn"] is False
    assert no_secret["expires_at_ms"] is None

    no_urls = resolve_ice_servers(
        "sess-1",
        config=IceConfig(turn_urls=(), turn_secret="top-secret-key"),
    )
    assert no_urls["has_turn"] is False
    assert no_urls["expires_at_ms"] is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("stun:stun.l.google.com:19302", "stun:stun.l.google.com:19302"),
        ("  STUNS:stun.example.test:5349  ", "stuns:stun.example.test:5349"),
        ("turn:turn.example.test:3478?transport=udp", "turn:turn.example.test:3478?transport=udp"),
        ("turns:turn.example.test:443?transport=tcp", "turns:turn.example.test:443?transport=tcp"),
        ("turn:[2001:db8::1]:3478", "turn:[2001:db8::1]:3478"),
        ("http://evil.example.test:3478", None),
        ("https://evil.example.test", None),
        ("javascript:alert(1)", None),
        ("turn:user:pass@turn.example.test:3478", None),
        ("turn:///slash-prefix", None),
        ("turn:host/path:3478", None),
        ("stun:example.test/extra?transport=udp", None),
        ("stun:host:99999", None),
        ("stun:host:0", None),
        ("stun:host with space", None),
        ("", None),
    ],
)
def test_validate_ice_url_enforces_schemes_and_syntax(raw: str, expected: str | None) -> None:
    assert validate_ice_url(raw) == expected


def test_sanitize_ice_scope_strips_unsafe_chars_and_never_leaks_paths() -> None:
    assert sanitize_ice_scope("rec_abc-123:room") == "rec_abc-123:room"
    assert sanitize_ice_scope("   ") == "room"
    assert sanitize_ice_scope("room with spaces & !@#") == "roomwithspaces"
    assert len(sanitize_ice_scope("a" * 120)) == 64

    posix_scope = sanitize_ice_scope("/srv/podcasts/alice/secret-ep")
    assert "alice" not in posix_scope
    assert "secret" not in posix_scope
    assert posix_scope.startswith("s-")

    win_scope = sanitize_ice_scope(r"C:\Users\bob\Podcasts\ep1")
    assert "bob" not in win_scope
    assert win_scope.startswith("s-")


# ---- RFC 5389 / coturn HMAC-SHA1 credential minting -----------------------------------------


def test_turn_rest_hmac_sha1_minting_and_expiry_progression() -> None:
    secret = "coturn-shared-secret-value-0123456789"
    cfg = IceConfig(
        stun_urls=("stun:stun.example.test:3478",),
        turn_urls=(
            "turn:turn.example.test:3478?transport=udp",
            "turn:turn.example.test:3478?transport=tcp",
            "turns:turn.example.test:443?transport=tcp",
        ),
        turn_secret=secret,
        turn_ttl_seconds=1800,
    )
    assert secret not in repr(cfg)

    t0 = 1_700_000_000.0
    first = resolve_ice_servers("sess_42", config=cfg, now_s=t0)
    assert first["has_turn"] is True
    assert first["expires_at_ms"] == (1_700_000_000 + 1800) * 1000
    assert len(first["ice_servers"]) == 2
    assert first["ice_servers"][0] == {"urls": ["stun:stun.example.test:3478"]}

    turn_entry = first["ice_servers"][1]
    expected_user = f"{1_700_000_000 + 1800}:sess_42"
    expected_cred = _expected_hmac_credential(secret, expected_user)
    assert len(expected_cred) == 28
    assert expected_cred.endswith("=")
    assert turn_entry["urls"] == list(cfg.turn_urls)
    assert turn_entry["username"] == expected_user
    assert turn_entry["credential"] == expected_cred
    assert "iceTransportPolicy" not in json.dumps(first)

    second = resolve_ice_servers("sess_42", config=cfg, now_s=t0 + 600.0)
    assert second["expires_at_ms"] == (1_700_000_600 + 1800) * 1000
    assert second["ice_servers"][1]["username"] != turn_entry["username"]
    assert second["ice_servers"][1]["credential"] != turn_entry["credential"]


def test_turn_rest_ttl_is_clamped_to_safe_bounds() -> None:
    now = 1_700_000_000.0
    low = resolve_ice_servers(
        "sess",
        config=IceConfig(
            turn_urls=("turn:t.example.test:3478",),
            turn_secret="s" * 20,
            turn_ttl_seconds=5,
        ),
        now_s=now,
    )
    assert low["expires_at_ms"] == (int(now) + MIN_TURN_TTL_SECONDS) * 1000

    high = resolve_ice_servers(
        "sess",
        config=IceConfig(
            turn_urls=("turn:t.example.test:3478",),
            turn_secret="s" * 20,
            turn_ttl_seconds=999_999,
        ),
        now_s=now,
    )
    assert high["expires_at_ms"] == (int(now) + MAX_TURN_TTL_SECONDS) * 1000


# ---- External credential-fetch provider seam ------------------------------------------------


def test_provider_seam_parses_cloudflare_and_snake_case_payloads() -> None:
    seen: list[tuple[str, int, str, str]] = []

    def fake_cloudflare(url: str, ttl: int, scope: str, token: str) -> dict[str, Any]:
        seen.append((url, ttl, scope, token))
        return {
            "iceServers": [
                {
                    "urls": [
                        "turns:turn.cloudflare.com:443?transport=tcp",
                        "http://blocked.example.test",
                    ],
                    "username": "cf-user",
                    "credential": "cf-cred-token-0123456789",
                }
            ]
        }

    cfg = IceConfig(
        stun_urls=("stun:stun.example.test:19302",),
        turn_provider_url="https://rtc.live.cloudflare.com/v1/turn/keys/k1/credentials/generate-ice-servers",
        turn_provider_token="cf-bearer-secret",
        turn_ttl_seconds=900,
    )
    assert "cf-bearer-secret" not in repr(cfg)
    now = 1_700_000_000.0
    bundle = resolve_ice_servers("room_1", config=cfg, now_s=now, fetch_provider=fake_cloudflare)
    assert seen == [(cfg.turn_provider_url, 900, "room_1", "cf-bearer-secret")]
    assert bundle["has_turn"] is True
    assert bundle["expires_at_ms"] == (int(now) + 900) * 1000
    # STUN is automatically prepended when provider returned TURN only, and http:// was stripped.
    assert bundle["ice_servers"] == [
        {"urls": ["stun:stun.example.test:19302"]},
        {
            "urls": ["turns:turn.cloudflare.com:443?transport=tcp"],
            "username": "cf-user",
            "credential": "cf-cred-token-0123456789",
        },
    ]

    def fake_snake(_url: str, _ttl: int, _scope: str, _token: str) -> dict[str, Any]:
        return {
            "ice_servers": [
                {"urls": "stun:stun.custom.test:3478"},
                {
                    "urls": "turn:turn.custom.test:3478?transport=udp",
                    "username": "u1",
                    "credential": "c1",
                },
            ],
            "expires_at_ms": 1_800_000_000_000,
        }

    snake = resolve_ice_servers("room_2", config=cfg, now_s=now, fetch_provider=fake_snake)
    assert snake["has_turn"] is True
    assert snake["expires_at_ms"] == 1_800_000_000_000
    assert snake["ice_servers"][0] == {"urls": ["stun:stun.custom.test:3478"]}


def test_provider_seam_rejects_remote_http_and_falls_back_cleanly(
    caplog: pytest.LogCaptureFixture,
) -> None:
    called = False

    def should_not_run(*_args: object) -> dict[str, Any]:
        nonlocal called
        called = True
        return {}

    cfg = IceConfig(
        turn_provider_url="http://remote-insecure.example.test/turn",
        turn_provider_token="secret-provider-token-xyz",
        turn_urls=("turn:fallback.example.test:3478",),
        turn_secret="fallback-hmac-secret",
    )
    with caplog.at_level(logging.WARNING):
        bundle = resolve_ice_servers(
            "room_3", config=cfg, now_s=1_700_000_000.0, fetch_provider=should_not_run
        )
    assert called is False
    assert bundle["has_turn"] is True
    assert bundle["ice_servers"][1]["urls"] == ["turn:fallback.example.test:3478"]
    assert "secret-provider-token-xyz" not in caplog.text
    assert "fallback-hmac-secret" not in caplog.text


def test_provider_seam_failure_logs_redacted_warning_and_falls_back_to_stun(
    caplog: pytest.LogCaptureFixture,
) -> None:
    token = "super-secret-provider-token-999"

    def broken(_url: str, _ttl: int, _scope: str, _tok: str) -> dict[str, Any]:
        raise TimeoutError(f"upstream failed with token={token}")

    cfg = IceConfig(
        turn_provider_url="https://provider.example.test/ice",
        turn_provider_token=token,
    )
    with caplog.at_level(logging.WARNING):
        bundle = resolve_ice_servers("room_4", config=cfg, fetch_provider=broken)
    assert bundle["has_turn"] is False
    assert bundle["expires_at_ms"] is None
    assert bundle["ice_servers"] == [{"urls": list(DEFAULT_ICE_STUN_URLS)}]
    assert token not in caplog.text


def test_default_provider_http_fetch_on_loopback_and_error_fallbacks() -> None:
    received: dict[str, Any] = {}
    mode = {"behavior": "ok"}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            received["auth"] = self.headers.get("Authorization")
            received["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
            if mode["behavior"] == "redirect":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1/other")
                self.end_headers()
                return
            if mode["behavior"] == "error":
                self.send_response(500)
                self.end_headers()
                return
            if mode["behavior"] == "bad_json":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b"{not-json")
                return
            payload = json.dumps(
                {
                    "iceServers": [
                        {
                            "urls": ["turns:loopback.turn.test:443?transport=tcp"],
                            "username": "u-loop",
                            "credential": "c-loop-secret-value",
                        }
                    ]
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            del format, args

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as server:
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{port}/credentials"
            cfg = IceConfig(
                turn_provider_url=url,
                turn_provider_token="loopback-bearer-123",
                turn_ttl_seconds=600,
            )
            ok = resolve_ice_servers("sess-loop", config=cfg, now_s=1_700_000_000.0)
            assert ok["has_turn"] is True
            assert received["auth"] == "Bearer loopback-bearer-123"
            assert received["body"] == {"ttl": 600, "scope": "sess-loop"}

            for bad_mode in ("redirect", "error", "bad_json"):
                mode["behavior"] = bad_mode
                fallback = resolve_ice_servers("sess-loop", config=cfg, now_s=1_700_000_000.0)
                assert fallback["has_turn"] is False
                assert fallback["expires_at_ms"] is None
        finally:
            server.shutdown()


# ---- Runtime config (relay.yaml ice: + env overrides + configured_secrets) ------------------


def test_runtime_config_loads_ice_yaml_and_env_overrides(tmp_path: Path) -> None:
    cfg_file = tmp_path / "relay.yaml"
    cfg_file.write_text(
        "ice:\n"
        "  stun_urls:\n"
        "    - stun:yaml-stun.example.test:3478\n"
        "  turn_urls: turn:yaml-turn.example.test:3478?transport=udp\n"
        "  turn_secret: yaml-turn-secret-0123456789\n"
        "  turn_ttl_seconds: 1200\n"
        "  turn_provider_url: https://provider.example.test/ice\n"
        "  turn_provider_token: yaml-provider-token-0123456789\n",
        encoding="utf-8",
    )
    loaded = load_host_runtime_config(cfg_file, environ={})
    assert loaded.ice.stun_urls == ("stun:yaml-stun.example.test:3478",)
    assert loaded.ice.turn_urls == ("turn:yaml-turn.example.test:3478?transport=udp",)
    assert loaded.ice.turn_secret == "yaml-turn-secret-0123456789"
    assert loaded.ice.turn_ttl_seconds == 1200
    assert loaded.ice.turn_provider_url == "https://provider.example.test/ice"
    assert loaded.ice.turn_provider_token == "yaml-provider-token-0123456789"

    overridden = load_ice_config(
        cfg_file,
        environ={
            "PODCAST_ICE_STUN_URLS": "stun:env-stun.example.test:3478",
            "PODCAST_TURN_URLS": "turn:env1.test:3478, turns:env2.test:443?transport=tcp",
            "PODCAST_TURN_SECRET": "env-turn-secret-9999999999",
            "PODCAST_TURN_TTL_SECONDS": "30",
            "PODCAST_TURN_PROVIDER_URL": "",
            "PODCAST_TURN_PROVIDER_TOKEN": "env-provider-token-9999999999",
        },
    )
    assert overridden.stun_urls == ("stun:env-stun.example.test:3478",)
    assert overridden.turn_urls == (
        "turn:env1.test:3478",
        "turns:env2.test:443?transport=tcp",
    )
    assert overridden.turn_secret == "env-turn-secret-9999999999"
    assert overridden.turn_ttl_seconds == MIN_TURN_TTL_SECONDS
    assert overridden.turn_provider_url == ""
    assert overridden.turn_provider_token == "env-provider-token-9999999999"

    secrets_found = set(
        configured_secrets(
            cfg_file,
            environ={
                "PODCAST_TURN_SECRET": "env-turn-secret-9999999999",
                "PODCAST_TURN_PROVIDER_TOKEN": "env-provider-token-9999999999",
            },
        )
    )
    assert {
        "yaml-turn-secret-0123456789",
        "yaml-provider-token-0123456789",
        "env-turn-secret-9999999999",
        "env-provider-token-9999999999",
    } <= secrets_found


def test_runtime_config_rejects_invalid_ice_section_and_resolve_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad_file = tmp_path / "relay.yaml"
    bad_file.write_text("ice:\n  unknown_field: 1\n", encoding="utf-8")
    with pytest.raises(RuntimeConfigError, match="unknown ice key"):
        load_ice_config(bad_file, environ={})

    bad_file.write_text("ice:\n  turn_ttl_seconds: not-a-number\n", encoding="utf-8")
    with pytest.raises(RuntimeConfigError, match="turn_ttl_seconds must be an integer"):
        load_ice_config(bad_file, environ={})

    bad_file.write_text(
        "ice:\n  turn_provider_url: http://remote.example.test/ice\n", encoding="utf-8"
    )
    with pytest.raises(RuntimeConfigError, match="must use https"):
        load_ice_config(bad_file, environ={})

    monkeypatch.setenv("PODCAST_RELAY_CONFIG", str(bad_file))
    bundle = resolve_ice_servers("sess-bad-yaml")
    assert bundle["has_turn"] is False
    assert bundle["ice_servers"] == [{"urls": list(DEFAULT_ICE_STUN_URLS)}]


# ---- Credential redaction -------------------------------------------------------------------


def test_turn_credentials_and_secrets_are_redacted_in_all_forms() -> None:
    secret = "coturn-shared-secret-value-0123456789"
    provider_tok = "cf-provider-bearer-token-abcdef0123456789"
    cred = _expected_hmac_credential(secret, "1700003600:sess_99")
    assert len(cred) == 28

    samples = [
        json.dumps(
            {
                "urls": ["turns:turn.example.test:443?transport=tcp"],
                "username": "1700003600:sess_99",
                "credential": cred,
                "turn_secret": secret,
                "turn_provider_token": provider_tok,
                "PODCAST_TURN_SECRET": secret,
                "PODCAST_TURN_PROVIDER_TOKEN": provider_tok,
            }
        ),
        f"{{'credential': '{cred}', 'turn_secret': '{secret}', 'turn_provider_token': '{provider_tok}'}}",
        f"credential={cred} turn_secret={secret} turn_provider_token={provider_tok}",
        f"credential: {cred}\nturn_secret: {secret}\nturn_provider_token: {provider_tok}",
        f"bare hmac digest {cred} in a log line",
    ]

    for raw in samples:
        sanitized = sanitize(raw)
        assert cred not in sanitized, f"credential leaked in sanitize: {sanitized}"
        assert secret not in sanitized, f"secret leaked in sanitize: {sanitized}"
        assert provider_tok not in sanitized, f"provider_tok leaked in sanitize: {sanitized}"

        redacted = redact_secrets(raw)
        assert cred not in redacted, f"credential leaked in redact_secrets: {redacted}"
        assert secret not in redacted, f"secret leaked in redact_secrets: {redacted}"
        assert provider_tok not in redacted, f"provider_tok leaked in redact_secrets: {redacted}"


# ---- Host & Guest HTTP delivery and refresh endpoints ---------------------------------------


def test_host_and_guest_ice_endpoints_and_bootstrap_delivery(
    minimal_project: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "endpoint-turn-secret-0123456789"
    monkeypatch.setenv("PODCAST_ICE_STUN_URLS", "stun:stun.example.test:19302")
    monkeypatch.setenv(
        "PODCAST_TURN_URLS",
        "turn:turn.example.test:3478?transport=udp,turns:turn.example.test:443?transport=tcp",
    )
    monkeypatch.setenv("PODCAST_TURN_SECRET", secret)
    monkeypatch.setenv("PODCAST_TURN_TTL_SECONDS", "1800")
    monkeypatch.delenv("PODCAST_SESSION_AUTHZ", raising=False)

    ws = _seed_project(minimal_project, sample_wav)
    client = TestClient(create_app())

    # Before room opens, host ICE endpoint returns 404 record_room_not_found.
    missing = client.get("/api/record/ice-servers", params={"path": str(minimal_project)})
    assert missing.status_code == 404
    assert missing.headers["X-Sharecut-Error-Code"] == "record_room_not_found"

    room = ShareService(ws).create_record_room()
    guest_token = room["guest"]["token"]
    producer_token = room["producer"]["token"]

    # Host ICE endpoint returns 200 with Cache-Control: no-store and minted TURN credential.
    host_res = client.get("/api/record/ice-servers", params={"path": str(minimal_project)})
    assert host_res.status_code == 200
    assert host_res.headers["cache-control"] == "no-store"
    host_body = host_res.json()
    assert host_body["has_turn"] is True
    assert isinstance(host_body["expires_in_ms"], int)
    assert 0 < host_body["expires_in_ms"] <= MAX_TURN_TTL_SECONDS * 1000
    assert len(host_body["ice_servers"]) == 2
    assert host_body["ice_servers"][1]["credential"] == _expected_hmac_credential(
        secret, host_body["ice_servers"][1]["username"]
    )
    assert secret not in host_res.text

    # Relayed caller is refused by the host gate.
    relayed = client.get(
        "/api/record/ice-servers",
        params={"path": str(minimal_project)},
        headers={RELAYED_REQUEST_HEADER: "1"},
    )
    assert relayed.status_code == 403

    # Guest & producer bootstrap carry ice_servers and ice_expires_in_ms with Cache-Control: no-store.
    for tok in (guest_token, producer_token):
        boot = client.get(f"/api/rec/{tok}/bootstrap")
        assert boot.status_code == 200
        assert boot.headers["cache-control"] == "no-store"
        boot_body = boot.json()
        assert boot_body["mode"] == "record"
        assert len(boot_body["ice_servers"]) == 2
        assert isinstance(boot_body["ice_expires_in_ms"], int)
        assert 0 < boot_body["ice_expires_in_ms"] <= MAX_TURN_TTL_SECONDS * 1000
        assert boot_body["ice_servers"][1]["credential"] == _expected_hmac_credential(
            secret, boot_body["ice_servers"][1]["username"]
        )

        # Guest & producer refresh endpoint.
        ref = client.get(f"/api/rec/{tok}/ice-servers")
        assert ref.status_code == 200
        assert ref.headers["cache-control"] == "no-store"
        ref_body = ref.json()
        assert ref_body["has_turn"] is True
        assert isinstance(ref_body["expires_in_ms"], int)
        assert 0 < ref_body["expires_in_ms"] <= MAX_TURN_TTL_SECONDS * 1000
        assert ref_body["ice_servers"][1]["credential"] == _expected_hmac_credential(
            secret, ref_body["ice_servers"][1]["username"]
        )

    # Review token and unknown token return 404.
    ver = ReviewService(ws).publish(label="v1")
    review_share = ShareService(ws).create(review_version_id=ver["id"])
    assert client.get(f"/api/rec/{review_share['token']}/ice-servers").status_code == 404
    assert client.get("/api/rec/no-such-token-here/ice-servers").status_code == 404

    # Verify minted credentials and secret are NEVER persisted in project, shares, or sync.db.
    minted_cred = host_body["ice_servers"][1]["credential"]
    project_text = Path(minimal_project).read_text(encoding="utf-8")
    assert secret not in project_text
    assert minted_cred not in project_text
    shares_file = ws.project.workspace_path() / "shares.json"
    if shares_file.is_file():
        shares_text = shares_file.read_text(encoding="utf-8")
        assert secret not in shares_text
        assert minted_cred not in shares_text
    sync_db = ws.project.workspace_path() / "artifacts" / "session" / "sync.db"
    if sync_db.is_file():
        with sqlite3.connect(sync_db) as conn:
            dump = "\n".join(conn.iterdump())
        assert secret not in dump
        assert minted_cred not in dump

    # Revoking the room causes /ice-servers to return 404.
    ShareService(ws).revoke_room(room["session_id"])
    assert client.get(f"/api/rec/{guest_token}/ice-servers").status_code == 404


def test_bootstrap_preserves_slash_prefixed_hmac_credential(
    minimal_project: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Base64 HMAC-SHA1 credentials can begin with '/' and must not be stripped as host paths."""
    secret = "slash-prefix-regression-secret"
    ws = _seed_project(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    now_s, expected_user, expected_cred = _find_slash_prefixed_credential(
        secret, room["session_id"]
    )
    assert expected_cred.startswith("/")

    monkeypatch.setenv("PODCAST_TURN_URLS", "turns:turn.example.test:443?transport=tcp")
    monkeypatch.setenv("PODCAST_TURN_SECRET", secret)
    monkeypatch.setenv("PODCAST_TURN_TTL_SECONDS", "3600")
    monkeypatch.setattr("podcast_mcp.services.collaboration.ice_config.time.time", lambda: now_s)

    payload = record_bootstrap(lookup_record_share(room["guest"]["token"]))
    assert payload["mode"] == "record"
    turn_entry = payload["ice_servers"][1]
    assert turn_entry["username"] == expected_user
    assert turn_entry["credential"] == expected_cred


def test_recovery_only_link_omits_ice_on_bootstrap_and_refuses_ice_endpoint(
    minimal_project: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PODCAST_TURN_URLS", "turns:turn.example.test:443?transport=tcp")
    monkeypatch.setenv("PODCAST_TURN_SECRET", "recovery-check-turn-secret")

    ws = _seed_project(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    svc.join(role="host", display_name="Host", client_id="host", connection_id="h1")
    echo, _ = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="Ava",
        connection_id="a1",
        capabilities=["join", "monitor", "comment"],
        client_seq=1,
    )
    pid = echo["participant_id"]
    svc.submit(
        RecordCommand.parse(
            command_type="Consent",
            payload={"accepted": True, "display_name": "Ava"},
            client_id="guest",
            role="guest",
            participant_id=pid,
            client_seq=next_record_client_seq(),
        ),
        capabilities=["join", "monitor", "comment"],
    )
    svc.submit(
        RecordCommand.parse(
            command_type="Start",
            payload={},
            client_id="host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=1000,
    )
    svc.submit(
        RecordCommand.parse(
            command_type="Stop",
            payload={},
            client_id="host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=2000,
    )
    ShareService(ws).revoke_room(room["session_id"])
    recovery = ShareService(ws).create_record_recovery_link(
        session_id=room["session_id"], participant_id=pid
    )
    rec_token = recovery["token"]

    client = TestClient(create_app())
    boot = client.get(f"/api/rec/{rec_token}/bootstrap")
    assert boot.status_code == 200
    assert boot.headers["cache-control"] == "no-store"
    boot_body = boot.json()
    assert boot_body["mode"] == "record_recovery"
    assert "ice_servers" not in boot_body
    assert "ice_expires_in_ms" not in boot_body

    ice_res = client.get(f"/api/rec/{rec_token}/ice-servers")
    assert ice_res.status_code == 403


def test_guest_ice_servers_endpoint_is_rate_limited(
    minimal_project: Path,
    sample_wav: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_READ_RPM", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_READ_BURST", "1")
    reset_host_limiters_for_tests()
    try:
        ws = _seed_project(minimal_project, sample_wav)
        room = ShareService(ws).create_record_room()
        tok = room["guest"]["token"]
        client = TestClient(create_app())
        first = client.get(f"/api/rec/{tok}/ice-servers")
        assert first.status_code == 200
        second = client.get(f"/api/rec/{tok}/ice-servers")
        assert second.status_code == 429
    finally:
        reset_host_limiters_for_tests()


# ---- Self-host coturn blueprint validation --------------------------------------------------


def test_coturn_deploy_blueprint_and_hardening() -> None:
    compose_path = ROOT / "deploy" / "relay" / "docker-compose.turn.yml"
    conf_path = ROOT / "deploy" / "relay" / "turnserver.conf.example"
    compose = yaml.safe_load(compose_path.read_text(encoding="utf-8"))
    coturn = compose["services"]["coturn"]
    assert coturn["image"].startswith("coturn/coturn")
    assert coturn["restart"] == "unless-stopped"
    assert "healthcheck" in coturn
    ports = [str(p) for p in coturn["ports"]]
    assert any("3478:3478/udp" in p for p in ports)
    assert any("3478:3478/tcp" in p for p in ports)
    assert any(":443/tcp" in p for p in ports)

    conf = conf_path.read_text(encoding="utf-8")
    for required in (
        "use-auth-secret",
        "static-auth-secret=REPLACE_WITH_PODCAST_TURN_SECRET",
        "listening-port=3478",
        "tls-listening-port=443",
        "no-cli",
        "no-tlsv1",
        "no-tlsv1_1",
        "denied-peer-ip=10.0.0.0-10.255.255.255",
        "denied-peer-ip=127.0.0.0-127.255.255.255",
        "denied-peer-ip=169.254.0.0-169.254.255.255",
        "denied-peer-ip=172.16.0.0-172.31.255.255",
        "denied-peer-ip=192.168.0.0-192.168.255.255",
    ):
        assert required in conf, f"missing {required!r} in turnserver.conf.example"
