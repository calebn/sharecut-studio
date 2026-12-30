"""Security headers on relay responses: the CSP policy, its switch, and nosniff."""

from __future__ import annotations

import base64
import re
from pathlib import Path
from urllib.parse import urljoin

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from tests.relay_enroll import enable_enrollment

from podcast_mcp.util.relay_protocol.share_claims import attach_share_claims
from podcast_relay.app import create_relay_app
from podcast_relay.guest_headers import (
    filter_tunnel_connect_origins,
    guest_csp,
    is_html,
    proxied_security_headers,
)
from podcast_relay.routes.tunnel import _ingest_http_response
from podcast_relay.state import TunnelSession

ORIGIN = "https://share.example.com"
POLICY = (
    "form-action 'none'; connect-src 'self' wss://share.example.com; "
    "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; "
    "report-uri /api/relay/csp-report; report-to csp"
)
ENDPOINTS = 'csp="https://share.example.com/api/relay/csp-report"'


def test_the_policy_blocks_forms_plugins_and_framing_and_names_its_socket_origin() -> None:
    assert guest_csp(ORIGIN) == POLICY
    assert guest_csp("http://127.0.0.1:8081") == POLICY.replace(
        "wss://share.example.com", "ws://127.0.0.1:8081"
    )


@pytest.mark.parametrize("gui_rendered", [True, False])
def test_the_policy_allows_the_base_tag_a_share_page_reaches_the_guest_with(
    gui_rendered: bool,
) -> None:
    from podcast_mcp.services.collaboration.share_page import inject_share_document_head
    from podcast_mcp.services.collaboration.tunnel import _rewrite_share_html

    page = '<html><head><title>x</title></head><body><script src="/assets/index.js"></script>'
    if gui_rendered:
        page = inject_share_document_head(page, "<title>Episode</title>")
    served = _rewrite_share_html(page.encode(), "tok").decode()
    bases = re.findall(r'<base href="([^"]*)"', served)
    directives = dict(d.split(" ", 1) for d in guest_csp(ORIGIN).split("; "))

    assert bases == (["/"] if gui_rendered else ["/r/tok/"])
    assert urljoin(f"{ORIGIN}/r/tok", bases[0]).startswith(f"{ORIGIN}/")
    assert directives["base-uri"] == "'self'"


@pytest.mark.parametrize(
    ("content_type", "html"),
    [
        ("text/html", True),
        ("text/html; charset=utf-8", True),
        ("TEXT/HTML", True),
        ("application/xhtml+xml", False),
        ("application/json", False),
        (None, False),
    ],
)
def test_only_text_html_counts_as_a_page_for_the_first_visit_notice(
    content_type: str | None, html: bool
) -> None:
    assert is_html(content_type) is html


def test_the_policy_is_report_only_until_the_switch_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PODCAST_RELAY_CSP_ENFORCE", raising=False)

    assert proxied_security_headers(ORIGIN) == {
        "Content-Security-Policy-Report-Only": POLICY,
        "Reporting-Endpoints": ENDPOINTS,
    }


def test_the_switch_enforces_the_same_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_RELAY_CSP_ENFORCE", "1")

    assert proxied_security_headers(ORIGIN) == {
        "Content-Security-Policy": POLICY,
        "Reporting-Endpoints": ENDPOINTS,
    }


_HOSTILE_PAGE_HEADERS = {
    "Content-Type": "text/html",
    "Content-Security-Policy": "default-src *",
    "X-Content-Type-Options": "sniff",
}


async def _proxied_page(
    app, host_headers: dict[str, str] = _HOSTILE_PAGE_HEADERS
) -> httpx.Response:
    class Host:
        async def send_json(self, data):
            await _ingest_http_response(
                session.pending[data["id"]],
                {
                    "status": 200,
                    "headers": host_headers,
                    "body_b64": base64.b64encode(b"<p>hi</p>").decode(),
                },
            )

    meter = app.state.relay.meter
    session = TunnelSession(
        host_id="h1",
        websocket=Host(),  # type: ignore[arg-type]
        host_token="secret",
        meter=meter.session(install_id="", host_token="secret") if meter else None,
    )
    await app.state.relay.register_tunnel(session)
    rows = attach_share_claims(
        [{"token": "tok", "capabilities": ["view"]}], host_id="h1", secret="secret"
    )
    await app.state.relay.update_shares(
        app.state.relay.route_key(session), rows, expected_session=session
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://share.example.com"
    ) as http:
        return await http.get("/r/tok/")


@pytest.mark.asyncio
async def test_a_proxied_page_carries_the_policy_and_drops_the_host_s_own(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "0")
    monkeypatch.delenv("PODCAST_RELAY_CSP_ENFORCE", raising=False)
    enable_enrollment(monkeypatch, tmp_path, PODCAST_RELAY_HOST_TOKENS="secret")

    res = await _proxied_page(create_relay_app())

    assert res.headers["content-security-policy-report-only"] == POLICY
    assert res.headers["reporting-endpoints"] == ENDPOINTS
    assert "content-security-policy" not in res.headers
    assert res.headers["x-content-type-options"] == "nosniff"


@pytest.mark.parametrize(
    ("enforce", "header", "absent"),
    [
        ("0", "content-security-policy-report-only", "content-security-policy"),
        ("1", "content-security-policy", "content-security-policy-report-only"),
    ],
)
@pytest.mark.asyncio
async def test_a_relay_with_no_signing_key_sends_the_policy_without_a_reporting_group(
    monkeypatch: pytest.MonkeyPatch, enforce: str, header: str, absent: str
) -> None:
    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKENS", "secret")
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "0")
    monkeypatch.setenv("PODCAST_RELAY_CSP_ENFORCE", enforce)

    res = await _proxied_page(create_relay_app())

    assert res.status_code == 200
    assert res.headers[header] == POLICY.removesuffix("; report-to csp")
    assert res.headers.get_list("x-content-type-options") == ["nosniff"]
    assert {absent, "reporting-endpoints"}.isdisjoint(res.headers)


@pytest.mark.parametrize(
    "host_headers",
    [
        {"Content-Type": "application/json", "content-type": "text/html"},
        {"content-type": "application/json, text/html"},
        {"content-type": "application/xhtml+xml"},
        {"content-type": "image/svg+xml"},
        {"content-type": "application/xml"},
        {"content-type": "audio/mpeg"},
        {},
    ],
    ids=["two-types", "joined-types", "xhtml", "svg", "xml", "audio", "untyped"],
)
@pytest.mark.asyncio
async def test_a_proxied_response_carries_the_policy_whatever_type_the_host_names(
    monkeypatch: pytest.MonkeyPatch, host_headers: dict[str, str]
) -> None:
    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKENS", "secret")
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "0")
    monkeypatch.setenv("PODCAST_RELAY_CSP_ENFORCE", "1")

    res = await _proxied_page(create_relay_app(), host_headers)

    assert res.headers["content-security-policy"] == POLICY.removesuffix("; report-to csp")
    assert res.headers.get_list("content-type") == list(host_headers.values())[:1]


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/r/nobody/", 503),
        ("GET", "/api/review/nobody/daw/bootstrap", 503),
        ("GET", "/r/nobody/%2e%2e/x", 400),
        ("GET", "/healthz", 200),
        ("GET", "/llms.txt", 200),
        ("POST", "/api/relay/csp-report", 415),
        ("GET", "/no-such-route", 404),
        ("PUT", "/healthz", 405),
        ("GET", "/boom", 500),
    ],
)
@pytest.mark.asyncio
async def test_a_response_the_relay_writes_itself_carries_nosniff(
    monkeypatch: pytest.MonkeyPatch, method: str, path: str, status: int
) -> None:
    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKENS", "secret")
    app = create_relay_app()

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("boom")

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url=ORIGIN) as http:
        res = await http.request(method, path)

    assert res.status_code == status
    assert res.headers.get_list("x-content-type-options") == ["nosniff"]


def test_guest_csp_admits_validated_connect_origins_and_operator_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "PODCAST_RELAY_CSP_CONNECT_SRC",
        "https://cdn.example.test/ignored-path http://127.0.0.1:18333, https://bucket.example.test ; evil.invalid",
    )
    policy = guest_csp(
        ORIGIN,
        connect_origins=(
            ORIGIN,
            "https://bucket.example.test:443",
            "https://media.example.test",
            "https://bad.example.test; script-src 'unsafe-inline'",
        ),
    )
    directives = dict(d.split(" ", 1) for d in policy.split("; "))
    assert (
        directives["connect-src"]
        == "'self' wss://share.example.com https://bucket.example.test https://media.example.test http://127.0.0.1:18333"
    )


def test_filter_tunnel_connect_origins_rejects_unsafe_inputs_and_caps_at_two() -> None:
    candidates = [
        "http://s3.example.test",
        "http://127.0.0.1:18333",
        "https://127.0.0.1:8443",
        "https://127.1:8443",
        "https://0177.0.0.1:8443",
        "https://0x7f.0.0.1:8443",
        "https://169.254.169.254",
        "https://169.254.43518",
        "https://0xa9.0xfe.0xa9.0xfe",
        "https://192.168.1",
        "https://[::1]:8443",
        "https://[::1%eth0]:8443",
        "https://bucket.example.test:0",
        "https://localhost:8443",
        "https://store.local",
        "https://metadata.google.internal",
        "https://bucket.example.test/subpath",
        "https://bucket.example.test?x=1",
        "https://user:pass@bucket.example.test",
        "https://evil.example.test;script-src *",
        "*",
        "https://media-one.example.test:443",
        "https://media-one.example.test",
        "https://media-two.example.test:8443",
        "https://media-three.example.test",
    ]
    # Verify every disallowed form individually so the 16-item scan cap doesn't hide any case.
    assert filter_tunnel_connect_origins(candidates[:16], allow_http_loopback=False) == ()
    assert filter_tunnel_connect_origins(candidates[16:21], allow_http_loopback=False) == ()
    assert filter_tunnel_connect_origins(
        [
            "https://media-one.example.test:443",
            "https://media-one.example.test",
            "https://media-two.example.test:8443",
            "https://media-three.example.test",
        ],
        allow_http_loopback=False,
    ) == (
        "https://media-one.example.test",
        "https://media-two.example.test:8443",
    )
    assert (
        filter_tunnel_connect_origins(
            [*["https://127.1"] * 16, "https://after-cap.example.test"],
            allow_http_loopback=False,
        )
        == ()
    )
    assert filter_tunnel_connect_origins(
        ["http://127.0.0.1:18333", "https://media-one.example.test"],
        allow_http_loopback=True,
    ) == ("http://127.0.0.1:18333", "https://media-one.example.test")
    assert filter_tunnel_connect_origins("https://media-one.example.test") == ()


@pytest.mark.parametrize("with_signing_key", [False, True])
def test_tunnel_hello_admits_object_store_origin_under_enforced_csp_per_host(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, with_signing_key: bool
) -> None:
    from fastapi.testclient import TestClient

    monkeypatch.setenv("PODCAST_RELAY_HOST_TOKENS", "secret")
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "0")
    monkeypatch.setenv("PODCAST_RELAY_CSP_ENFORCE", "1")
    monkeypatch.delenv("PODCAST_RELAY_CSP_CONNECT_SRC", raising=False)
    if with_signing_key:
        enable_enrollment(monkeypatch, tmp_path, PODCAST_RELAY_HOST_TOKENS="secret")

    app = create_relay_app()
    claims_one = attach_share_claims(
        [{"token": "tok-store", "capabilities": ["play", "view"]}],
        host_id="host-one",
        secret="secret",
    )
    claims_two = attach_share_claims(
        [{"token": "tok-plain", "capabilities": ["play", "view"]}],
        host_id="host-two",
        secret="secret",
    )

    with TestClient(app, base_url=ORIGIN) as client:
        with client.websocket_connect("/tunnel") as ws_one:
            ws_one.send_json(
                {
                    "type": "hello",
                    "host_id": "host-one",
                    "host_token": "secret",
                    "object_store_origins": [
                        "https://review-media.s3.example.test",
                        "http://127.0.0.1:18333",
                    ],
                }
            )
            assert ws_one.receive_json()["ok"] is True
            ws_one.send_json({"type": "register", "shares": claims_one})
            assert ws_one.receive_json()["ok"] is True

            with client.websocket_connect("/tunnel") as ws_two:
                ws_two.send_json({"type": "hello", "host_id": "host-two", "host_token": "secret"})
                assert ws_two.receive_json()["ok"] is True
                ws_two.send_json({"type": "register", "shares": claims_two})
                assert ws_two.receive_json()["ok"] is True

                session_one = app.state.relay.tunnel_for_token("tok-store")
                session_two = app.state.relay.tunnel_for_token("tok-plain")
                assert session_one.object_store_origins == ("https://review-media.s3.example.test",)
                assert session_two.object_store_origins == ()

                import threading

                def _serve_one(ws, payload_html: bytes) -> None:
                    req = ws.receive_json()
                    assert req["type"] == "http"
                    ws.send_json(
                        {
                            "type": "http_response",
                            "id": req["id"],
                            "status": 200,
                            "headers": {"Content-Type": "text/html"},
                            "body_b64": base64.b64encode(payload_html).decode(),
                            "eof": True,
                        }
                    )

                t_one = threading.Thread(target=_serve_one, args=(ws_one, b"<p>one</p>"))
                t_two = threading.Thread(target=_serve_one, args=(ws_two, b"<p>two</p>"))
                t_one.start()
                t_two.start()
                try:
                    # Non-page fetch avoids first-visit HTML notice when signing key is set.
                    res_one = client.get(
                        "/r/tok-store/assets/chunk.json", headers={"Sec-Fetch-Dest": "empty"}
                    )
                    res_two = client.get(
                        "/r/tok-plain/assets/chunk.json", headers={"Sec-Fetch-Dest": "empty"}
                    )
                finally:
                    t_one.join(timeout=5)
                    t_two.join(timeout=5)

                csp_one = res_one.headers["content-security-policy"]
                csp_two = res_two.headers["content-security-policy"]
                d_one = dict(d.split(" ", 1) for d in csp_one.split("; "))
                d_two = dict(d.split(" ", 1) for d in csp_two.split("; "))
                assert (
                    d_one["connect-src"]
                    == "'self' wss://share.example.com https://review-media.s3.example.test"
                )
                assert d_two["connect-src"] == "'self' wss://share.example.com"


def test_ipv6_literals_never_reach_the_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_RELAY_CSP_CONNECT_SRC", "http://[::1]:9000 https://[2001:db8::1]")

    declared = filter_tunnel_connect_origins(
        ["http://[::1]:9000", "http://127.0.0.1:9000"], allow_http_loopback=True
    )

    assert declared == ("http://127.0.0.1:9000",)
    directives = dict(d.split(" ", 1) for d in guest_csp(ORIGIN).split("; "))
    assert directives["connect-src"] == "'self' wss://share.example.com"


def test_names_that_point_at_private_addresses_are_accepted() -> None:
    names = ["https://router.lan", "https://10.0.0.1.nip.io"]

    assert filter_tunnel_connect_origins(names) == tuple(names)
