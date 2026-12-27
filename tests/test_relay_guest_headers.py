"""Security headers on proxied guest responses: the CSP policy, its switch, and nosniff."""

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
from podcast_relay.guest_headers import guest_csp, is_html, proxied_security_headers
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
        ("audio/mpeg", False),
        ("application/json", False),
        (None, False),
    ],
)
def test_only_html_gets_the_policy_and_every_response_gets_nosniff(
    monkeypatch: pytest.MonkeyPatch, content_type: str | None, html: bool
) -> None:
    monkeypatch.delenv("PODCAST_RELAY_CSP_ENFORCE", raising=False)

    headers = proxied_security_headers(content_type, ORIGIN)

    assert is_html(content_type) is html
    expected = {"X-Content-Type-Options": "nosniff"}
    if html:
        expected["Content-Security-Policy-Report-Only"] = POLICY
        expected["Reporting-Endpoints"] = ENDPOINTS
    assert headers == expected


def test_the_switch_enforces_the_same_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_RELAY_CSP_ENFORCE", "1")

    assert proxied_security_headers("text/html", ORIGIN) == {
        "X-Content-Type-Options": "nosniff",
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
    await app.state.relay.update_shares("h1", rows, expected_session=session)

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
