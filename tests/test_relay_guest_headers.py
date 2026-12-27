"""Security headers on relay responses: the CSP policy, its switch, and nosniff."""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import re
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from tests.relay_enroll import enable_enrollment
from tests.relay_live import live_relay
from websockets.sync.client import ClientConnection
from websockets.sync.client import connect as ws_connect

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


STORE = "https://store.example.com"
CDN = "https://cdn.example.com:8443"


def _register(tunnel: ClientConnection, host_id: str, token: str, **fields: object) -> None:
    rows = attach_share_claims(
        [{"token": token, "capabilities": ["view"]}], host_id=host_id, secret="secret"
    )
    tunnel.send(json.dumps({"type": "register", "shares": rows, **fields}))
    assert json.loads(tunnel.recv(timeout=5))["ok"] is True


@contextlib.contextmanager
def _host(base: str, host_id: str, token: str, **fields: object) -> Iterator[ClientConnection]:
    with ws_connect(f"{base}/tunnel") as tunnel:
        tunnel.send(json.dumps({"type": "hello", "host_token": "secret", "host_id": host_id}))
        assert json.loads(tunnel.recv(timeout=5))["ok"] is True
        _register(tunnel, host_id, token, **fields)
        yield tunnel


def _page_headers(base: str, tunnel: ClientConnection, token: str) -> httpx.Headers:
    with ThreadPoolExecutor(max_workers=1) as pool:
        page = pool.submit(
            httpx.get,
            f"{base.replace('ws://', 'http://')}/r/{token}/",
            timeout=5,
            trust_env=False,
        )
        request = json.loads(tunnel.recv(timeout=5))
        tunnel.send(
            json.dumps(
                {
                    "type": "http_response",
                    "id": request["id"],
                    "status": 200,
                    "headers": {"content-type": "text/html"},
                    "body_b64": "",
                }
            )
        )
        return page.result(timeout=6).headers


def _connect_src(headers: httpx.Headers, base: str) -> list[str]:
    policy = (
        headers.get("content-security-policy") or headers["content-security-policy-report-only"]
    )
    directives = dict(d.split(" ", 1) for d in policy.split("; "))
    own = ["'self'", base]
    sources = directives["connect-src"].split(" ")
    assert sources[:2] == own
    return sources[2:]


@pytest.fixture
def open_relay_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "0")
    monkeypatch.setenv("PODCAST_RELAY_CSP_ENFORCE", "1")
    return monkeypatch


@pytest.mark.parametrize("enforce", ["0", "1"])
def test_a_host_s_store_origins_reach_its_own_pages_and_no_other_host_s(
    open_relay_env: pytest.MonkeyPatch, enforce: str
) -> None:
    open_relay_env.setenv("PODCAST_RELAY_CSP_ENFORCE", enforce)
    with live_relay(open_relay_env) as base:
        with (
            _host(base, "a", "share-a", store_origins=[STORE, CDN]) as a,
            _host(base, "b", "share-b") as b,
        ):
            declaring = _page_headers(base, a, "share-a")
            other = _page_headers(base, b, "share-b")

    header = "content-security-policy" if enforce == "1" else "content-security-policy-report-only"
    assert _connect_src(declaring, base) == [STORE, CDN]
    assert other[header] == POLICY.replace("wss://share.example.com", base).removesuffix(
        "; report-to csp"
    )


def test_a_register_without_store_origins_drops_the_ones_before_it(
    open_relay_env: pytest.MonkeyPatch,
) -> None:
    with live_relay(open_relay_env) as base:
        with _host(base, "a", "share-a", store_origins=[STORE]) as tunnel:
            assert _connect_src(_page_headers(base, tunnel, "share-a"), base) == [STORE]

            _register(tunnel, "a", "share-a")

            assert _connect_src(_page_headers(base, tunnel, "share-a"), base) == []


def test_the_offline_record_page_keeps_the_strict_policy_after_the_host_leaves(
    open_relay_env: pytest.MonkeyPatch,
) -> None:
    with live_relay(open_relay_env) as base:
        with _host(base, "a", "share-a", store_origins=[STORE]):
            pass
        offline = httpx.get(
            f"{base.replace('ws://', 'http://')}/rec/share-a", timeout=5, trust_env=False
        )

    assert offline.status_code == 503
    assert _connect_src(offline.headers, base) == []


@pytest.mark.parametrize(
    "origin",
    [
        "https://store.example.com",
        "https://nyc3.digitaloceanspaces.com",
        "https://store.example.com:8443",
        "https://store.example.com:65535",
        "https://xn--bcher-kva.example",
        "https://store.xn--p1ai",
        "https://8.8.8.8",
        "https://8.8.8.8:9000",
    ],
)
def test_a_plain_https_origin_is_listed(open_relay_env: pytest.MonkeyPatch, origin: str) -> None:
    with live_relay(open_relay_env) as base:
        with _host(base, "a", "share-a", store_origins=[origin]) as tunnel:
            headers = _page_headers(base, tunnel, "share-a")

    assert _connect_src(headers, base) == [origin]


REFUSED = [
    "http://store.example.com",
    "wss://store.example.com",
    "https:",
    "https://",
    "store.example.com",
    "*",
    "'unsafe-inline'",
    "data:",
    "https://*",
    "https://*.example.com",
    "https://store.example.com:*",
    "https://store.example.com/",
    "https://store.example.com/bucket",
    "https://store.example.com?x=1",
    "https://store.example.com#x",
    "https://user@store.example.com",
    "https://user:secret@store.example.com",
    "https://store.example.com https://evil.example.com",
    "https://store.example.com; script-src *",
    "https://store.example.com;script-src",
    "https://store.example.com,https://evil.example.com",
    'https://store.example.com"',
    "https://store.example.com'",
    "https://store.example.com\n",
    "https://store.example.com\r\nSet-Cookie: a=1",
    "https://store.example.com\t",
    "https://store.example.com\x00",
    "https://store.example.com\x7f",
    " https://store.example.com",
    "https://STORE.example.com",
    "HTTPS://store.example.com",
    "https://b\u00fccher.example",
    "https://store\u3002example.com",
    "https://\uff53tore.example.com",
    "https://store.example.com.",
    "https://store..example.com",
    "https://-store.example.com",
    "https://store-.example.com",
    "https://st_ore.example.com",
    "https://%73tore.example.com",
    "https://store",
    "https://localhost",
    "https://localhost:9000",
    "https://store.localhost",
    "https://store.local",
    "https://store.example.com:0",
    "https://store.example.com:65536",
    "https://store.example.com:-1",
    "https://store.example.com:\u0664\u0664\u0663",
    "https://0.0.0.0",
    "https://10.0.0.1",
    "https://127.0.0.1",
    "https://127.1",
    "https://172.16.0.1",
    "https://192.168.1.1",
    "https://169.254.169.254",
    "https://100.64.0.1",
    "https://224.0.0.1",
    "https://240.0.0.1",
    "https://255.255.255.255",
    "https://2130706433",
    "https://0x7f.0.0.1",
    "https://127.0.0.0x1",
    "https://[::1]",
    "https://[2001:4860:4860::8888]",
    "https://" + "a" * 64 + ".example.com",
    "https://" + ".".join(["a" * 60] * 5) + ".com",
    "",
    None,
    443,
    True,
    ["https://store.example.com"],
    {"origin": "https://store.example.com"},
]


@pytest.mark.parametrize("entry", REFUSED, ids=[ascii(entry)[:60] for entry in REFUSED])
def test_anything_but_a_plain_public_https_origin_leaves_the_policy_untouched(
    open_relay_env: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, entry: object
) -> None:
    with live_relay(open_relay_env) as base:
        with _host(base, "a", "share-a", store_origins=[entry, STORE]) as tunnel:
            headers = _page_headers(base, tunnel, "share-a")
            caplog.clear()
            with caplog.at_level(logging.WARNING, logger="podcast_relay"):
                _register(tunnel, "a", "share-a", store_origins=[entry])
            after = _page_headers(base, tunnel, "share-a")

    assert _connect_src(headers, base) == [STORE]
    assert _connect_src(after, base) == []
    assert [r.getMessage() for r in caplog.records if "store origin" in r.getMessage()] == [
        "dropped 1 store origin(s) a host declared"
    ]


@pytest.mark.parametrize("value", ["https://store.example.com", 7, {"a": "b"}, True])
def test_store_origins_that_are_not_a_list_are_ignored(
    open_relay_env: pytest.MonkeyPatch, value: object
) -> None:
    with live_relay(open_relay_env) as base:
        with _host(base, "a", "share-a", store_origins=value) as tunnel:
            headers = _page_headers(base, tunnel, "share-a")

    assert _connect_src(headers, base) == []


def test_only_two_distinct_store_origins_are_listed(
    open_relay_env: pytest.MonkeyPatch,
) -> None:
    declared = [STORE, STORE, CDN, "https://third.example.com"] + [STORE] * 500
    with live_relay(open_relay_env) as base:
        with _host(base, "a", "share-a", store_origins=declared) as tunnel:
            headers = _page_headers(base, tunnel, "share-a")

    assert _connect_src(headers, base) == [STORE, CDN]
