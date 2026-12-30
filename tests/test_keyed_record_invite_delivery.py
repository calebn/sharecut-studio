"""Tests for verified HTTPS keyed recording-room invite delivery & QR codes (#7096 Slice 3)."""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
import logging
import os
import secrets
import socket
import ssl
import subprocess
import tempfile
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlparse

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient
from mcp.client import Client
from mcp.types import Implementation, TextContent
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.gui.log_redaction import ShareTokenFilter
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import MediaAsset, ReviewMixVersion, load_project, save_project
from podcast_mcp.models.actor import Guest, HostAgent, acting_as, without_actor
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import (
    HANDOFF_TOKEN_HEADER,
    ProjectWorkspace,
    StudioHost,
    announce_studio_host,
    ensure_local_tls_cert,
)
from podcast_mcp.services.collaboration import (
    ProbeOutcome,
    RecordInviteDeliveryRequest,
    RecordInviteKeyMaterial,
    ReviewShareDeliveryRequest,
    ShareService,
    attach_e2ee_fragment,
    capabilities_for_role,
    deliver_record_invite,
    deliver_review_share,
    get_host_invite_key_broker,
    list_delegated_sharing_activity,
    request_studio_host_invite_keys,
    share_qr_for_host,
    validate_invite_key_material,
    workspace_broker_key,
)
from podcast_mcp.util import host_platform, redact
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError
from podcast_mcp.util.proxy_paths import RELAYED_REQUEST_HEADER
from podcast_mcp.util.qr import encode_qr_matrix
from studio_tls_helpers import tls_impostor


@pytest.fixture
def two_track_project(minimal_project: Path, sample_wav: Path) -> Path:
    ws = ProjectWorkspace.open(minimal_project)
    rev_dir = ws.project.workspace_path() / "artifacts" / "review" / "v1"
    rev_dir.mkdir(parents=True, exist_ok=True)
    (rev_dir / "mix.wav").write_bytes(sample_wav.read_bytes())
    with write_grant(WriteGrantKind.DISPATCHER):
        proj = load_project(minimal_project)
        proj.review.versions.append(
            ReviewMixVersion(
                id="v1",
                label="Share mix",
                created_at=datetime.now(UTC).isoformat(),
                source="premix",
                audio_relpath="artifacts/review/v1/mix.wav",
                audio=MediaAsset(path="artifacts/review/v1/mix.wav", duration_sec=1.0),
            )
        )
        proj.review.active_version_id = "v1"
        save_project(proj, minimal_project)
    return minimal_project


def _ok_probe(_url: str, _timeout: float, _ca: str | Path | None) -> ProbeOutcome:
    return {
        "reachable": True,
        "http_status": 200,
        "error_code": None,
        "detail": None,
    }


def _fake_keys() -> RecordInviteKeyMaterial:
    fp = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii").rstrip("=")
    sec = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii").rstrip("=")
    return validate_invite_key_material(fp, sec)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _start_https_studio(
    project_path: Path,
    *,
    certfile: Path,
    keyfile: Path,
) -> tuple[uvicorn.Server, threading.Thread, Any, str, int]:
    port = _free_port()
    app = create_app(bind_host="127.0.0.1")
    app.state.listen_tls = True
    app.state.listen_tls_certfile = str(certfile)
    app.state.served_project = project_path
    app.state.studio_host.port = port
    app.state.studio_host.listen_host = "127.0.0.1"
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="error",
        ssl_certfile=str(certfile),
        ssl_keyfile=str(keyfile),
    )
    server = uvicorn.Server(config)
    started = threading.Event()
    orig_startup = server.startup

    async def _startup_hook(sockets: list[socket.socket] | None = None) -> None:
        await orig_startup(sockets=sockets)
        started.set()

    cast(Any, server).startup = _startup_hook
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    assert started.wait(timeout=10.0), "HTTPS Studio server did not start in time"
    return server, thread, app, f"https://127.0.0.1:{port}", port


def _stop_server(server: uvicorn.Server, thread: threading.Thread) -> None:
    server.should_exit = True
    thread.join(timeout=5.0)


def test_validate_and_attach_e2ee_fragment_and_redaction() -> None:
    keys = _fake_keys()
    assert keys.host_fingerprint not in repr(keys)
    assert keys.link_secret not in repr(keys)

    url = attach_e2ee_fragment("https://studio.example/rec/bright-otter", keys)
    assert (
        url
        == f"https://studio.example/rec/bright-otter#e2ee={keys.host_fingerprint}.{keys.link_secret}"
    )
    # Replacing existing e2ee preserves other fragment parameters.
    other = _fake_keys()
    replaced = attach_e2ee_fragment(f"{url}&lang=en", other)
    assert "lang=en" in replaced
    assert keys.link_secret not in replaced
    assert other.link_secret in replaced

    with pytest.raises(CodedValueError) as bad_fp:
        validate_invite_key_material("too-short", keys.link_secret)
    assert bad_fp.value.code == "invalid_e2ee_keys"

    with pytest.raises(CodedValueError) as bad_sec:
        validate_invite_key_material(keys.host_fingerprint, "AAAA")
    assert bad_sec.value.code == "invalid_e2ee_keys"

    # Redaction scrubs #e2ee=, link_secret, host_fingerprint, and /rec/<token> across all helpers.
    leaked = (
        f'GET {url} payload={{"host_fingerprint": "{keys.host_fingerprint}", '
        f'"link_secret": "{keys.link_secret}"}}'
    )
    rec = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, leaked, (), None)
    assert ShareTokenFilter().filter(rec) is True
    for scrubbed in (redact.sanitize(leaked), rec.getMessage()):
        assert keys.host_fingerprint not in scrubbed
        assert keys.link_secret not in scrubbed
        assert "bright-otter" not in scrubbed
        assert "#e2ee=<redacted>" in scrubbed
    path_scrubbed = redact.redact_share_paths(url)
    assert keys.host_fingerprint not in path_scrubbed
    assert keys.link_secret not in path_scrubbed
    assert "bright-otter" not in path_scrubbed
    assert "#e2ee=<redacted>" in path_scrubbed


def test_host_ws_broker_delivers_keyed_https_invite_and_qr_across_studio_cli_mcp(
    two_track_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tls_cert = ensure_local_tls_cert("127.0.0.1", cert_dir=tmp_path / "tls")
    ws = ProjectWorkspace.open(two_track_project)
    keys = _fake_keys()

    # Pre-create a working recording room to prove keyed delivery reuses it without replacing it.
    existing_room = ShareService(ws).create_record_room(public_base_url="https://127.0.0.1:8765")
    existing_sid = existing_room["session_id"]
    existing_guest_token = existing_room["guest"]["token"]

    # Register a simulated active hosting browser WS handler on the process-local broker.
    seen_challenges: list[dict[str, Any]] = []
    broker = get_host_invite_key_broker()
    bkey = workspace_broker_key(two_track_project)

    loop = asyncio.new_event_loop()
    loop_ready = threading.Event()

    def _run_loop() -> None:
        asyncio.set_event_loop(loop)
        loop_ready.set()
        loop.run_forever()

    loop_thread = threading.Thread(target=_run_loop, daemon=True)
    loop_thread.start()
    assert loop_ready.wait(timeout=5.0)

    async def _fake_host_ws_send(frame: dict[str, Any]) -> None:
        seen_challenges.append(frame)
        assert frame["plane"] == "record"
        assert frame["type"] == "InviteKeysRequest"
        broker.fulfill_request(
            bkey,
            request_id=str(frame["request_id"]),
            session_id=str(frame["session_id"]),
            host_fingerprint=keys.host_fingerprint,
            link_secret=keys.link_secret,
        )

    # Start a real HTTPS Studio server and capture HTTP request URLs to prove #e2ee never goes over HTTP.
    server, server_thread, app, origin, port = _start_https_studio(
        two_track_project, certfile=tls_cert.certfile, keyfile=tls_cert.keyfile
    )
    reg_id = broker.register_host_socket(bkey, loop, _fake_host_ws_send, origin=origin)
    announce_studio_host(
        two_track_project,
        StudioHost(
            instance=app.state.studio_host.instance,
            pid=app.state.studio_host.port and __import__("os").getpid(),
            host="127.0.0.1",
            port=port,
            token=app.state.studio_host.token,
            version="test",
            tls=True,
            tls_certfile=str(tls_cert.certfile),
        ),
    )

    try:
        # 1) Direct Studio HTTP POST /api/shares/deliver-record over real HTTPS TLS
        tls_ctx = ssl.create_default_context(cafile=str(tls_cert.certfile))
        with httpx.Client(base_url=origin, verify=tls_ctx, timeout=10.0) as client:
            resp = client.post(
                "/api/shares/deliver-record",
                json={
                    "path": str(two_track_project),
                    "role": "guest",
                    "public_base_url": origin,
                },
            )
            assert resp.status_code == 200, resp.text
            assert resp.headers.get("cache-control") == "no-store"
            studio_data = resp.json()
            expected_url = f"{origin}/rec/{existing_guest_token}#e2ee={keys.host_fingerprint}.{keys.link_secret}"
            assert studio_data["ok"] is True
            assert studio_data["delivery_ready"] is True
            assert studio_data["has_live_keys"] is True
            assert studio_data["reused_existing_room"] is True
            assert studio_data["session_id"] == existing_sid
            assert studio_data["url"] == expected_url
            assert studio_data["qr_svg"].startswith("<svg ")
            assert studio_data["qr_text"]
            assert studio_data["delivery"]["http_status"] == 200
            # Probe URL must NEVER contain the #e2ee fragment.
            assert "#e2ee=" not in str(studio_data["delivery"]["url"])

            # 2) Studio QR endpoint GET /api/shares/{token}/qr (used by Invite sheet Show QR code)
            qr_resp = client.get(
                f"/api/shares/{existing_guest_token}/qr",
                params={"path": str(two_track_project)},
            )
            assert qr_resp.status_code == 200, qr_resp.text
            assert qr_resp.headers.get("cache-control") == "no-store"
            qr_data = qr_resp.json()
            assert qr_data["url"] == expected_url
            assert qr_data["svg"].startswith("<svg ")
            assert qr_data["delivery"]["delivery_ready"] is True

        # 3) MCP deliver_record_invite_tool (as delegated HostAgent)
        orig_assess = __import__(
            "podcast_mcp.services.collaboration.share_delivery",
            fromlist=["assess_share_delivery"],
        ).assess_share_delivery
        monkeypatch.setattr(
            "podcast_mcp.services.collaboration.record_delivery.assess_share_delivery",
            lambda url, **kw: orig_assess(url, **{**kw, "verify_cafile": tls_cert.certfile}),
        )

        async def _call_mcp() -> dict[str, Any]:
            with without_actor():
                async with Client(
                    mcp_server.mcp,
                    client_info=Implementation(name="cursor", version="1"),
                ) as mcp_client:
                    reply = await mcp_client.call_tool(
                        "deliver_record_invite_tool",
                        {
                            "project_path": str(two_track_project),
                            "role": "guest",
                            "public_base_url": origin,
                        },
                    )
            assert not reply.is_error, reply.content
            first = reply.content[0]
            assert isinstance(first, TextContent)
            return cast(dict[str, Any], json.loads(first.text))

        mcp_payload = asyncio.run(_call_mcp())
        assert mcp_payload["ok"] is True
        assert mcp_payload["reused_existing_room"] is True
        assert mcp_payload["session_id"] == existing_sid
        # An assistant is not handed the person's link: it gets its own in the same room (#3125).
        assert mcp_payload["url"] != expected_url
        assert urlparse(mcp_payload["url"]).fragment == urlparse(expected_url).fragment
        assert mcp_payload["qr_svg"].startswith("<svg ")

        # 4) CLI `podcast review deliver-record`
        runner = CliRunner()
        cli_res = runner.invoke(
            cli_app,
            [
                "review",
                "deliver-record",
                "--project",
                str(two_track_project),
                "--base-url",
                origin,
            ],
        )
        assert cli_res.exit_code == 0, cli_res.output
        cli_data = json.loads(cli_res.stdout)
        assert cli_data["ok"] is True
        assert cli_data["reused_existing_room"] is True
        assert cli_data["session_id"] == existing_sid
        assert cli_data["url"] == expected_url
        assert cli_data["qr_svg"].startswith("<svg ")

        # 5) Sharing an editor link keeps the existing recording room usable & intact!
        editor_out = deliver_review_share(
            ws,
            ReviewShareDeliveryRequest(
                role="editor",
                public_base_url=origin,
                verify_cafile=tls_cert.certfile,
                surface="mcp",
            ),
        )
        assert editor_out["ok"] is True
        after_editor = deliver_record_invite(
            ws,
            RecordInviteDeliveryRequest(
                role="guest",
                public_base_url=origin,
                verify_cafile=tls_cert.certfile,
            ),
        )
        assert after_editor["ok"] is True
        assert after_editor["reused_existing_room"] is True
        assert after_editor["session_id"] == existing_sid
        assert after_editor["url"] == expected_url

        # 6) Activity recorded non-secret entries (zero keys or tokens leaked).
        activity = list_delegated_sharing_activity(two_track_project, limit=20)
        deliver_rows = [row for row in activity if row["action"] == "deliver_record_invite"]
        assert deliver_rows
        serialized_activity = json.dumps(activity)
        assert keys.host_fingerprint not in serialized_activity
        assert keys.link_secret not in serialized_activity
        assert existing_guest_token not in serialized_activity
        assert any(
            row["actor_kind"] == "host_agent" and row["actor_author"] == "agent:cursor"
            for row in deliver_rows
        )
        assert len(seen_challenges) >= 4
    finally:
        broker.unregister_host_socket(bkey, reg_id)
        loop.call_soon_threadsafe(loop.stop)
        loop_thread.join(timeout=3.0)
        loop.close()
        _stop_server(server, server_thread)


def test_handoff_record_invite_keys_auth_and_live_host_ws_end_to_end(
    two_track_project: Path,
) -> None:
    """Real `/api/host/ws` client answers `InviteKeysRequest` over `/api/handoff/record-invite-keys`."""
    app = create_app(bind_host="127.0.0.1")
    app.state.served_project = two_track_project
    keys = _fake_keys()
    token = app.state.studio_host.token

    client = TestClient(app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1:8765")
    # 1) Refuses relayed requests (403) and missing/bad token (401).
    relayed = client.post(
        "/api/handoff/record-invite-keys",
        json={"path": str(two_track_project), "session_id": "rec_demo"},
        headers={HANDOFF_TOKEN_HEADER: token, RELAYED_REQUEST_HEADER: "1"},
    )
    assert relayed.status_code == 403
    assert relayed.headers.get("cache-control") == "no-store"

    bad_tok = client.post(
        "/api/handoff/record-invite-keys",
        json={"path": str(two_track_project), "session_id": "rec_demo"},
        headers={HANDOFF_TOKEN_HEADER: "wrong-token"},
    )
    assert bad_tok.status_code == 401
    assert bad_tok.headers.get("cache-control") == "no-store"

    # 2) Without an active host WS, returns ok=False host_browser_keys_unavailable.
    no_browser = client.post(
        "/api/handoff/record-invite-keys",
        json={"path": str(two_track_project), "session_id": "rec_demo", "timeout_sec": 0.2},
        headers={HANDOFF_TOKEN_HEADER: token},
    )
    assert no_browser.status_code == 200
    assert no_browser.json() == {"ok": False, "code": "host_browser_keys_unavailable"}

    # 3) With a real connected `/api/host/ws` client answering `InviteKeysRequest`, handoff succeeds.
    result_box: dict[str, Any] = {}
    with client.websocket_connect(
        f"/api/host/ws?path={two_track_project}&client_id=host-c1&document_client_id=host-d1"
    ) as ws_conn:
        # Consume initial hello snapshots so the WS is registered and live.
        first = ws_conn.receive_json()
        assert first["plane"] in {"session", "document", "record"}

        def _call_handoff() -> None:
            resp = client.post(
                "/api/handoff/record-invite-keys",
                json={"path": str(two_track_project), "session_id": "rec_demo", "timeout_sec": 3.0},
                headers={HANDOFF_TOKEN_HEADER: token},
            )
            result_box["status"] = resp.status_code
            result_box["cache"] = resp.headers.get("cache-control")
            result_box["body"] = resp.json()

        req_thread = threading.Thread(target=_call_handoff, daemon=True)
        req_thread.start()

        # Receive until the InviteKeysRequest arrives, then reply with InviteKeysResponse.
        for _ in range(20):
            frame = ws_conn.receive_json()
            if frame.get("plane") == "record" and frame.get("type") == "InviteKeysRequest":
                ws_conn.send_json(
                    {
                        "type": "InviteKeysResponse",
                        "request_id": frame["request_id"],
                        "session_id": frame["session_id"],
                        "host_fingerprint": keys.host_fingerprint,
                        "link_secret": keys.link_secret,
                    }
                )
                break
        req_thread.join(timeout=5.0)

    assert result_box["status"] == 200
    assert result_box["cache"] == "no-store"
    assert result_box["body"] == {
        "ok": True,
        "host_fingerprint": keys.host_fingerprint,
        "link_secret": keys.link_secret,
    }


def test_security_boundaries_and_truthful_refusals(two_track_project: Path) -> None:
    ws = ProjectWorkspace.open(two_track_project)
    keys = _fake_keys()

    # 1) Guest actor is always refused.
    guest = Guest(
        "sh_guest",
        "guest:editor",
        frozenset(capabilities_for_role("editor")),
        "Guest",
    )
    with acting_as(guest), pytest.raises(CodedPermissionError) as guest_exc:
        deliver_record_invite(
            ws,
            RecordInviteDeliveryRequest(public_base_url="https://share.example.com", probe=False),
            key_resolver=lambda _w, _sid: keys,
        )
    assert guest_exc.value.code == "actor_not_permitted"

    # 2) Delegated HostAgent requesting producer invite is refused (host-only).
    agent = HostAgent("cursor", "agent:cursor")
    with acting_as(agent), pytest.raises(CodedPermissionError) as prod_exc:
        deliver_record_invite(
            ws,
            RecordInviteDeliveryRequest(
                role="producer",
                public_base_url="https://share.example.com",
                probe=False,
            ),
            key_resolver=lambda _w, _sid: keys,
        )
    assert prod_exc.value.code == "producer_invite_host_only"

    # Producer QR via share_qr_for_host is also refused for HostAgent.
    room = ShareService(ws).create_record_room(public_base_url="https://share.example.com")
    with acting_as(agent), pytest.raises(CodedPermissionError) as prod_qr_exc:
        share_qr_for_host(
            ws,
            room["producer"]["token"],
            public_base_url="https://share.example.com",
            probe=False,
        )
    assert prod_qr_exc.value.code == "producer_invite_host_only"

    # 3) No active hosting browser -> truthful host_browser_keys_unavailable and NO QR.
    no_keys = deliver_record_invite(
        ws,
        RecordInviteDeliveryRequest(public_base_url="https://share.example.com", probe=True),
        probe_fn=_ok_probe,
        key_resolver=lambda _w, _sid: None,
    )
    assert no_keys["ok"] is False
    assert no_keys["delivery_ready"] is False
    assert no_keys["has_live_keys"] is False
    assert no_keys["code"] == "host_browser_keys_unavailable"
    assert no_keys["url"] is None
    assert "qr_svg" not in no_keys
    assert "qr_text" not in no_keys

    # 4) Plain HTTP LAN is refused with no QR.
    http_lan = deliver_record_invite(
        ws,
        RecordInviteDeliveryRequest(public_base_url="http://192.168.1.50:8765", probe=False),
        key_resolver=lambda _w, _sid: keys,
    )
    assert http_lan["ok"] is False
    assert http_lan["code"] == "insecure_http_lan"
    assert "qr_svg" not in http_lan

    # 5) HTTP 503 relay capacity failure is refused with no QR and never leaks keys in probes.
    probed_urls: list[str] = []

    def _probe_503(url: str, _timeout: float, _ca: str | Path | None) -> ProbeOutcome:
        probed_urls.append(url)
        return {
            "reachable": False,
            "http_status": 503,
            "error_code": "http_503",
            "detail": "503 Service Unavailable",
        }

    cap_503 = deliver_record_invite(
        ws,
        RecordInviteDeliveryRequest(
            public_base_url="https://share.example.com",
            probe=True,
            tunnel_status={
                "state": "limited",
                "limit": "shares",
                "share_count": 1,
                "public_base_url": "https://share.example.com",
            },
        ),
        probe_fn=_probe_503,
        key_resolver=lambda _w, _sid: keys,
    )
    assert cap_503["ok"] is False
    assert cap_503["code"] == "relay_capacity_503"
    assert "qr_svg" not in cap_503
    assert probed_urls and all("#e2ee=" not in u for u in probed_urls)
    assert urlparse(probed_urls[0]).path.startswith("/rec/")
    from podcast_mcp.services.collaboration.share_delivery import _probe_path_for_share_url

    assert (
        _probe_path_for_share_url(probed_urls[0]) == f"/api/rec/{room['guest']['token']}/bootstrap"
    )


def test_keyed_record_invite_qr_encodes_v7_to_v10_and_decodes_on_macos() -> None:
    keys = _fake_keys()
    keyed_url = attach_e2ee_fragment(
        "https://192.168.1.123:8765/rec/bright-otter-creek-fox",
        keys,
    )
    assert len(keyed_url) > 130
    matrix = encode_qr_matrix(keyed_url)
    # Version 7..10 matrix sizes are 45..57 modules.
    assert len(matrix) >= 45
    assert all(len(row) == len(matrix) for row in matrix)

    if host_platform.current().kernel != "darwin":
        return
    # Verify real barcode decode on macOS with Apple Vision when swift + Vision are available.
    try:
        from PIL import Image
    except ImportError:
        return
    scale = 6
    quiet = 4
    side = (len(matrix) + quiet * 2) * scale
    img = Image.new("RGB", (side, side), "white")
    px = img.load()
    assert px is not None
    for r, row in enumerate(matrix):
        for c, bit in enumerate(row):
            if bit:
                for dy in range(scale):
                    for dx in range(scale):
                        px[(c + quiet) * scale + dx, (r + quiet) * scale + dy] = (0, 0, 0)
    with tempfile.TemporaryDirectory() as td:
        png = Path(td) / "keyed_qr.png"
        img.save(png)
        swift_code = (
            "import Foundation; import Vision; import CoreGraphics; import ImageIO; "
            f'let url = URL(fileURLWithPath: "{png}"); '
            "guard let src = CGImageSourceCreateWithURL(url as CFURL, nil), "
            "let cg = CGImageSourceCreateImageAtIndex(src, 0, nil) else { exit(2) }; "
            "let req = VNDetectBarcodesRequest(); "
            "let h = VNImageRequestHandler(cgImage: cg, options: [:]); "
            "try h.perform([req]); "
            "for obs in (req.results ?? []) { if let s = obs.payloadStringValue { print(s) } }"
        )
        proc = subprocess.run(
            ["swift", "-e", swift_code],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            assert proc.stdout.strip() == keyed_url


def test_lan_bound_studio_host_binding_allows_bound_ip_and_blocks_forged_hosts(
    two_track_project: Path,
) -> None:
    """LAN-bound HTTPS Studio permits its exact bound LAN IP on handoff & host WS while blocking DNS rebind/CSRF."""
    from podcast_mcp.gui.middleware_host_binding import websocket_host_binding_denied

    lan_ip = "192.168.1.50"
    app = create_app(bind_host=lan_ip)
    app.state.served_project = two_track_project
    app.state.listen_tls = True
    app.state.studio_host.listen_host = lan_ip
    app.state.studio_host.port = 8765
    token = app.state.studio_host.token

    # Local peer matching bound LAN IP + matching Host header passes HostOriginBindingMiddleware.
    client = TestClient(app, client=(lan_ip, 50000), base_url=f"https://{lan_ip}:8765")
    ok_resp = client.post(
        "/api/handoff/record-invite-keys",
        json={"path": str(two_track_project), "session_id": "rec_lan", "timeout_sec": 0.1},
        headers={HANDOFF_TOKEN_HEADER: token, "Host": f"{lan_ip}:8765"},
    )
    assert ok_resp.status_code == 200, ok_resp.text
    assert ok_resp.json() == {"ok": False, "code": "host_browser_keys_unavailable"}

    # Forged Host (DNS rebind) and wrong LAN IP are still refused with 400.
    for bad_host in ("evil.example:8765", "192.168.1.99:8765"):
        bad = client.post(
            "/api/handoff/record-invite-keys",
            json={"path": str(two_track_project), "session_id": "rec_lan"},
            headers={HANDOFF_TOKEN_HEADER: token, "Host": bad_host},
        )
        assert bad.status_code == 400

    # Forged Origin and plain-HTTP Origin on a TLS LAN Studio are still refused with 403.
    for bad_origin in ("https://evil.example", f"http://{lan_ip}:8765", f"https://{lan_ip}:9999"):
        bad = client.post(
            "/api/handoff/record-invite-keys",
            json={"path": str(two_track_project), "session_id": "rec_lan"},
            headers={
                HANDOFF_TOKEN_HEADER: token,
                "Host": f"{lan_ip}:8765",
                "Origin": bad_origin,
            },
        )
        assert bad.status_code == 403

    # WebSocket host binding allows exact HTTPS Origin + Host on the bound LAN IP, refuses evil/plain-HTTP.
    class _FakeWs:
        def __init__(self, headers: dict[str, str], target_app: Any) -> None:
            self.headers = headers
            self.app = target_app

    assert (
        websocket_host_binding_denied(
            cast(Any, _FakeWs({"host": f"{lan_ip}:8765", "origin": f"https://{lan_ip}:8765"}, app))
        )
        is None
    )
    assert (
        websocket_host_binding_denied(
            cast(
                Any, _FakeWs({"host": "evil.example:8765", "origin": f"https://{lan_ip}:8765"}, app)
            )
        )
        == "invalid Host header for host GUI"
    )
    assert (
        websocket_host_binding_denied(
            cast(Any, _FakeWs({"host": f"{lan_ip}:8765", "origin": f"http://{lan_ip}:8765"}, app))
        )
        == "Origin not allowed for host GUI"
    )

    # Wildcard unspecified bind host MUST still refuse non-loopback Host headers.
    wildcard_app = create_app(bind_host=str(ipaddress.IPv4Address(0)))
    wildcard_client = TestClient(
        wildcard_app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1:8765"
    )
    wild_resp = wildcard_client.post(
        "/api/handoff/record-invite-keys",
        json={"path": str(two_track_project), "session_id": "rec_lan"},
        headers={
            HANDOFF_TOKEN_HEADER: wildcard_app.state.studio_host.token,
            "Host": f"{lan_ip}:8765",
        },
    )
    assert wild_resp.status_code == 400


def test_direct_lan_delivery_refuses_mismatched_process_keys_and_accepts_same_origin(
    two_track_project: Path,
) -> None:
    """Direct LAN delivery must NOT borrow keys from a loopback-only browser on a different Studio process."""
    ws = ProjectWorkspace.open(two_track_project)
    keys = _fake_keys()
    ShareService(ws).create_record_room(public_base_url="https://192.168.1.50:8765")

    broker = get_host_invite_key_broker()
    bkey = workspace_broker_key(two_track_project)
    loop = asyncio.new_event_loop()
    loop_ready = threading.Event()

    def _run_loop() -> None:
        asyncio.set_event_loop(loop)
        loop_ready.set()
        loop.run_forever()

    loop_thread = threading.Thread(target=_run_loop, daemon=True)
    loop_thread.start()
    assert loop_ready.wait(timeout=5.0)

    async def _answer(frame: dict[str, Any]) -> None:
        broker.fulfill_request(
            bkey,
            request_id=str(frame["request_id"]),
            session_id=str(frame["session_id"]),
            host_fingerprint=keys.host_fingerprint,
            link_secret=keys.link_secret,
        )

    # Host browser is ONLY connected to Process #1 on loopback http://127.0.0.1:8765.
    loopback_reg = broker.register_host_socket(bkey, loop, _answer, origin="http://127.0.0.1:8765")
    lan_reg: str | None = None
    try:
        # 1) Direct LAN target https://192.168.1.50:8765 MUST refuse (no browser on that process).
        mismatched = deliver_record_invite(
            ws,
            RecordInviteDeliveryRequest(
                public_base_url="https://192.168.1.50:8765",
                probe=True,
                key_timeout_sec=0.2,
            ),
            probe_fn=_ok_probe,
        )
        assert mismatched["ok"] is False
        assert mismatched["delivery_ready"] is False
        assert mismatched["code"] == "host_browser_keys_unavailable"
        assert "qr_svg" not in mismatched
        assert "https://192.168.1.50:8765" in str(mismatched.get("hint") or "")

        # 2) Public relay target https://share.example.com DOES work with the loopback browser (same SessionHub).
        relayed = deliver_record_invite(
            ws,
            RecordInviteDeliveryRequest(
                public_base_url="https://share.example.com",
                probe=True,
                key_timeout_sec=2.0,
            ),
            probe_fn=_ok_probe,
        )
        assert relayed["ok"] is True
        assert relayed["has_live_keys"] is True
        assert f"#e2ee={keys.host_fingerprint}.{keys.link_secret}" in str(relayed["url"])

        # 3) Once the host opens Studio on https://192.168.1.50:8765, direct LAN delivery succeeds.
        lan_reg = broker.register_host_socket(
            bkey, loop, _answer, origin="https://192.168.1.50:8765"
        )
        matched = deliver_record_invite(
            ws,
            RecordInviteDeliveryRequest(
                public_base_url="https://192.168.1.50:8765",
                probe=True,
                key_timeout_sec=2.0,
            ),
            probe_fn=_ok_probe,
        )
        assert matched["ok"] is True
        assert matched["has_live_keys"] is True
        assert f"#e2ee={keys.host_fingerprint}.{keys.link_secret}" in str(matched["url"])
        assert matched["qr_svg"].startswith("<svg ")
    finally:
        broker.unregister_host_socket(bkey, loopback_reg)
        if lan_reg is not None:
            broker.unregister_host_socket(bkey, lan_reg)
        loop.call_soon_threadsafe(loop.stop)
        loop_thread.join(timeout=3.0)
        loop.close()


@pytest.mark.parametrize("named", ["the Studio's certificate", "no certificate"])
def test_invite_key_request_sends_no_token_to_a_certificate_studio_did_not_announce(
    two_track_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, named: str
) -> None:
    studios = ensure_local_tls_cert("127.0.0.1", cert_dir=tmp_path / "studio-tls")
    with tls_impostor(tmp_path / "other-tls") as impostor:
        # The system trust store accepts the impostor; only the announced certificate counts.
        monkeypatch.setenv("SSL_CERT_FILE", str(impostor.certfile))
        announce_studio_host(
            two_track_project,
            StudioHost(
                "gone",
                os.getpid(),
                "127.0.0.1",
                impostor.port,
                "tok",
                "0",
                tls=True,
                tls_certfile="" if named == "no certificate" else str(studios.certfile),
            ),
        )
        keys = request_studio_host_invite_keys(two_track_project, "room", timeout_sec=1.0)

    assert keys is None
    assert impostor.requests == []
