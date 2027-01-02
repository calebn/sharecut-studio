"""Tests for #7096 Slice 2: HTTPS editor link + QR delivery, reachability, relay capacity, and HTTPS LAN launch."""

from __future__ import annotations

import json
import os
import stat
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from unittest.mock import patch

import pytest
from cryptography import x509
from fastapi.testclient import TestClient
from mcp.client import Client
from mcp.types import Implementation, TextContent
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.gui.bind import build_gui_server
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    ReviewMixVersion,
    SourceRecording,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import (
    AgentSlug,
    Guest,
    HostAgent,
    HostPerson,
    acting_as,
    without_actor,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import (
    GuiLaunchResult,
    ProjectWorkspace,
    ensure_local_tls_cert,
    exclusive_listen_socket,
    is_viewer_up,
    viewer_url,
)
from podcast_mcp.services.collaboration import (
    ProbeOutcome,
    ReviewShareDeliveryRequest,
    ShareService,
    TunnelStatusRecord,
    assess_share_delivery,
    capabilities_for_role,
    deliver_review_share,
    grant_delegated_sharing_approval,
    launch_scope_key,
    relay_capacity_report,
    share_qr_for_host,
)
from podcast_mcp.services.collaboration.share_present import online_sharing_warnings
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError
from podcast_mcp.util.qr import (
    _VERSION_SPECS,
    _build_base_grid,
    _format_info_bits,
    _version_info_bits,
    encode_qr_matrix,
    render_qr_svg,
    render_qr_terminal,
)

CLI_RUNNER = CliRunner()
CLAUDE_CLIENT = Implementation(name="claude-code", version="1")
LAN_HOST = "192.168.1.50"
LAN_PORT = 8765


def _make_two_track_project(tmp_path: Path, sample_wav: Path) -> Path:
    ws_dir = tmp_path / "two-track-ep"
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(ws_dir, name="Two Track Episode")
        raw_dir = ws.project.workspace_path() / "raw"
        raw_dir.mkdir(parents=True, exist_ok=True)
        host_wav = raw_dir / "host.wav"
        guest_wav = raw_dir / "guest.wav"
        wav_bytes = sample_wav.read_bytes()
        host_wav.write_bytes(wav_bytes)
        guest_wav.write_bytes(wav_bytes)
        rev_dir = ws.project.workspace_path() / "artifacts" / "review" / "v1"
        rev_dir.mkdir(parents=True, exist_ok=True)
        (rev_dir / "mix.wav").write_bytes(wav_bytes)

        def _seed(proj: EpisodeProject) -> None:
            proj.sources.extend(
                [
                    SourceRecording(id="src-host", path="raw/host.wav", duration_sec=5.0),
                    SourceRecording(id="src-guest", path="raw/guest.wav", duration_sec=5.0),
                ]
            )
            proj.timeline.tracks.extend(
                [
                    Track(
                        id="host",
                        label="Host",
                        role=TrackRole.DIALOGUE,
                        media=MediaAsset(path="raw/host.wav", duration_sec=5.0),
                    ),
                    Track(
                        id="guest",
                        label="Guest",
                        role=TrackRole.DIALOGUE,
                        media=MediaAsset(path="raw/guest.wav", duration_sec=5.0),
                    ),
                ]
            )
            proj.timeline.clips.extend(
                [
                    Clip(
                        id="c-host",
                        track_id="host",
                        source_id="src-host",
                        source_start=0.0,
                        source_end=5.0,
                        timeline_start=0.0,
                    ),
                    Clip(
                        id="c-guest",
                        track_id="guest",
                        source_id="src-guest",
                        source_start=0.0,
                        source_end=5.0,
                        timeline_start=0.0,
                    ),
                ]
            )
            proj.timeline.duration_sec = 5.0
            proj.review.versions.append(
                ReviewMixVersion(
                    id="v1",
                    label="Cut 1",
                    created_at="2026-12-29T00:00:00Z",
                    audio_relpath="artifacts/review/v1/mix.wav",
                )
            )
            proj.review.active_version_id = "v1"

        ws.mutate("seed", "seeded two-track episode", _seed)
    return ws.path


def _set_review(project_path: Path, mode: Literal["off", "required"]) -> None:
    proj = load_project(project_path)
    proj.meta.agent_review = mode
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(proj)


def _limited_tunnel_status(
    public_base_url: str = "https://share.example.com",
) -> TunnelStatusRecord:
    return {
        "schema": 1,
        "phase": "connected",
        "state": "limited",
        "relay_host": "relay.example.com",
        "public_base_url": public_base_url,
        "share_count": 1,
        "reason": None,
        "reason_kind": None,
        "limit": "shares",
        "video_budget": None,
        "retry_at": None,
        "since": 1.0,
        "updated_at": 1.0,
    }


def _online_tunnel_status(public_base_url: str = "https://share.example.com") -> TunnelStatusRecord:
    return {
        "schema": 1,
        "phase": "connected",
        "state": "online",
        "relay_host": "relay.example.com",
        "public_base_url": public_base_url,
        "share_count": 2,
        "reason": None,
        "reason_kind": None,
        "limit": None,
        "video_budget": None,
        "retry_at": None,
        "since": 1.0,
        "updated_at": 1.0,
    }


@pytest.fixture
def two_track_project(tmp_path: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PODCAST_SHARE_REGISTRY", str(tmp_path / "share_registry.sqlite"))
    monkeypatch.setenv("PODCAST_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("PODCAST_RELAY_URL", raising=False)
    monkeypatch.delenv("PODCAST_RELAY_HOST_TOKEN", raising=False)
    monkeypatch.delenv("PODCAST_RELAY_PUBLIC_BASE_URL", raising=False)
    return _make_two_track_project(tmp_path, sample_wav)


def test_qr_encoder_iso_18004_structure_svg_and_terminal() -> None:
    # ISO/IEC 18004 Table C.1 & Annex D known format/version BCH bitstrings.
    assert _format_info_bits(0) == 0x5412
    assert _version_info_bits(7) == 0x07C94
    assert _version_info_bits(8) == 0x085BC
    assert _version_info_bits(9) == 0x09A99
    assert _version_info_bits(10) == 0x0A4D3

    short_url = "https://share.sharecut.studio/r/happy-otter-42"
    matrix = encode_qr_matrix(short_url)
    size = len(matrix)
    assert size in {21, 25, 29, 33, 37, 41, 45, 49, 53, 57}
    assert all(len(row) == size for row in matrix)
    # Top-left, top-right, bottom-left 7x7 finder outer borders are dark.
    for top, left in ((0, 0), (0, size - 7), (size - 7, 0)):
        assert all(matrix[top][left + c] for c in range(7))
        assert all(matrix[top + 6][left + c] for c in range(7))
        assert matrix[top + 3][left + 3] is True
    # Fixed dark module at (4*version + 9, 8).
    version = (size - 17) // 4
    assert matrix[4 * version + 9][8] is True

    svg = render_qr_svg(short_url)
    assert svg.startswith('<svg xmlns="http://www.w3.org/2000/svg"')
    assert f'viewBox="0 0 {size + 8} {size + 8}"' in svg
    assert "<path d=" in svg

    term = render_qr_terminal(short_url)
    lines = term.splitlines()
    assert len(lines) == (size + 4 + 1) // 2
    assert all(len(line) == size + 4 for line in lines)

    # ISO/IEC 18004 Table 1: exact free-module count (total_codewords * 8 + remainder_bits)
    # and intact row-6/col-6 alignment patterns across ALL versions 1..10 (incl. V7-V10).
    expected_remainder = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0}
    for spec in _VERSION_SPECS:
        grid, is_fn = _build_base_grid(spec)
        free_modules = sum(1 for row in is_fn for cell in row if not cell)
        total_codewords = sum(
            count * (data_len + spec.ec_per_block) for count, data_len in spec.blocks
        )
        assert free_modules == total_codewords * 8 + expected_remainder[spec.version], (
            f"V{spec.version} free module mismatch: {free_modules}"
        )
        # Verify row-6/col-6 alignment centers on V7-V10 are drawn (5x5 outer dark ring + dark center).
        if spec.version >= 7:
            mid = spec.alignment[1]
            for center_r, center_c in ((6, mid), (mid, 6), (mid, mid)):
                assert grid[center_r][center_c] is True
                assert grid[center_r - 1][center_c - 1] is False
                assert grid[center_r - 2][center_c - 2] is True
                assert grid[center_r + 2][center_c + 2] is True

    # Long keyed URL (Slice 3 shape, ~170 bytes) fits within V9/V10 cleanly.
    long_url = f"https://share.sharecut.studio/rec/happy-otter-42#k={'a' * 110}"
    long_matrix = encode_qr_matrix(long_url)
    assert len(long_matrix) >= 45

    with pytest.raises(CodedValueError) as empty_exc:
        encode_qr_matrix("")
    assert empty_exc.value.code == "qr_payload_empty"

    with pytest.raises(CodedValueError) as long_exc:
        encode_qr_matrix("x" * 300)
    assert long_exc.value.code == "qr_payload_too_long"


def test_local_tls_cert_generation_reuse_and_renewal(tmp_path: Path) -> None:
    cert_dir = tmp_path / "tls"
    t0 = datetime(2026, 12, 29, 12, 0, tzinfo=UTC)
    cert1 = ensure_local_tls_cert(LAN_HOST, cert_dir=cert_dir, now=t0)
    assert cert1.certfile.is_file()
    assert cert1.keyfile.is_file()
    assert stat.S_IMODE(os.stat(cert1.keyfile).st_mode) == 0o600
    assert LAN_HOST in cert1.hosts
    assert "127.0.0.1" in cert1.hosts

    loaded = x509.load_pem_x509_certificate(cert1.certfile.read_bytes())
    san = loaded.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    ips = {str(ip) for ip in san.get_values_for_type(x509.IPAddress)}
    assert LAN_HOST in ips
    assert "127.0.0.1" in ips

    # Reused within validity window.
    cert2 = ensure_local_tls_cert(LAN_HOST, cert_dir=cert_dir, now=t0 + timedelta(days=5))
    assert cert2.fingerprint_sha256 == cert1.fingerprint_sha256

    # Renewed automatically when within 3 days of expiry.
    cert3 = ensure_local_tls_cert(LAN_HOST, cert_dir=cert_dir, now=t0 + timedelta(days=29))
    assert cert3.fingerprint_sha256 != cert1.fingerprint_sha256

    with pytest.raises(CodedValueError) as bad_host:
        ensure_local_tls_cert("bad host/path", cert_dir=cert_dir)
    assert bad_host.value.code == "tls_host_invalid"


def test_live_https_server_serves_editor_share_and_verifies_reachability(
    two_track_project: Path, tmp_path: Path
) -> None:
    """Real HTTPS uvicorn server: /api/health, /r/{token}, /api/review/{token}/daw/meta, CSP wss://."""
    tls_cert = ensure_local_tls_cert("127.0.0.1", cert_dir=tmp_path / "tls")
    sock = exclusive_listen_socket("127.0.0.1", 0)
    port = int(sock.getsockname()[1])
    app = create_app(served_project=two_track_project, bind_host="127.0.0.1")
    started_evt = threading.Event()
    server = build_gui_server(
        app,
        sock,
        log_level="warning",
        access_log=False,
        graceful_shutdown_sec=1,
        ssl_certfile=tls_cert.certfile,
        ssl_keyfile=tls_cert.keyfile,
    )
    orig_startup = server.startup

    async def _signal_started(sockets: list[object] | None = None) -> None:
        await orig_startup(sockets=sockets)
        started_evt.set()

    server.startup = _signal_started
    assert app.state.listen_tls is True
    assert app.state.listen_tls_certfile == str(tls_cert.certfile)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        assert started_evt.wait(timeout=8.0), "HTTPS uvicorn server did not start in time"
        assert is_viewer_up("127.0.0.1", port, tls=True, cafile=tls_cert.certfile) is True
        assert viewer_url("127.0.0.1", port, two_track_project, tls=True).startswith(
            f"https://127.0.0.1:{port}/?"
        )
        assert viewer_url("::1", port, two_track_project, tls=True).startswith(
            f"https://[::1]:{port}/?"
        )

        ws = ProjectWorkspace.open(two_track_project)
        origin = f"https://127.0.0.1:{port}"

        def _live_probe(url: str, timeout: float, _ca: str | Path | None) -> ProbeOutcome:
            ready = assess_share_delivery(
                url,
                probe=True,
                verify_cafile=tls_cert.certfile,
                timeout_sec=timeout,
                tunnel_status=_online_tunnel_status(),
            )["delivery_ready"]
            if ready:
                return {
                    "reachable": True,
                    "http_status": 200,
                    "error_code": None,
                    "detail": None,
                }
            return {
                "reachable": False,
                "http_status": None,
                "error_code": "share_unreachable",
                "detail": "unreachable",
            }

        res = deliver_review_share(
            ws,
            ReviewShareDeliveryRequest(
                role="editor",
                public_base_url=origin,
                probe=True,
                tunnel_status=_online_tunnel_status(),
            ),
            probe_fn=_live_probe,
        )
        assert res["ok"] is True
        assert res["delivery_ready"] is True
        assert res["role"] == "editor"
        assert res["url"] and res["url"].startswith(f"{origin}/r/")
        assert res["delivery"]["http_status"] == 200
        assert res.get("qr_svg", "").startswith("<svg ")
        assert res.get("qr_text")

        # Direct real TLS probe against the running uvicorn server (no mock probe_fn).
        direct = assess_share_delivery(
            res["url"],
            probe=True,
            verify_cafile=tls_cert.certfile,
            tunnel_status=_online_tunnel_status(),
        )
        assert direct["ok"] is True
        assert direct["delivery_ready"] is True
        assert direct["http_status"] == 200
        assert direct["is_https"] is True

        # Verify SecurityHeadersMiddleware emits wss://127.0.0.1:<port> on HTTPS requests.
        import http.client
        import ssl

        ctx = ssl.create_default_context(cafile=str(tls_cert.certfile))
        conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=3.0, context=ctx)
        try:
            conn.request("GET", "/api/health")
            resp = conn.getresponse()
            resp.read()
            assert resp.status == 200
            csp = resp.getheader("content-security-policy") or ""
            assert f"wss://127.0.0.1:{port}" in csp
        finally:
            conn.close()
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        sock.close()


def test_truthful_relay_capacity_503_and_insecure_http_lan_never_succeed(
    two_track_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = ProjectWorkspace.open(two_track_project)
    limited = _limited_tunnel_status("https://share.example.com")

    # Relay capacity report accurately reports the occupied slot.
    cap = relay_capacity_report(limited)
    assert cap["state"] == "limited"
    assert cap["limit"] == "shares"
    assert cap["share_count"] == 1
    assert cap["at_capacity"] is True
    assert "503" in cap["summary"]

    # 503 on relay editor link NEVER counts as success and omits QR claiming readiness.
    failed_503 = deliver_review_share(
        ws,
        ReviewShareDeliveryRequest(
            role="editor",
            public_base_url="https://share.example.com",
            tunnel_status=limited,
        ),
        probe_fn=lambda _url, _timeout, _ca: {
            "reachable": False,
            "http_status": 503,
            "error_code": "http_503",
            "detail": "HTTP 503",
        },
    )
    assert failed_503["ok"] is False
    assert failed_503["delivery_ready"] is False
    assert failed_503["code"] == "relay_capacity_503"
    assert failed_503["delivery"]["http_status"] == 503
    assert failed_503["relay_capacity"]["at_capacity"] is True
    assert "qr_text" not in failed_503
    assert "qr_svg" not in failed_503

    # Plain HTTP on a LAN address NEVER counts as success and does not mint a dead token.
    before_tokens = {row["token"] for row in ShareService(ws).list()}
    insecure = deliver_review_share(
        ws,
        ReviewShareDeliveryRequest(
            role="editor",
            public_base_url=f"http://{LAN_HOST}:{LAN_PORT}",
            tunnel_status=limited,
        ),
    )
    assert insecure["ok"] is False
    assert insecure["delivery_ready"] is False
    assert insecure["code"] == "insecure_http_lan"
    assert "https" in (insecure.get("error") or "").lower()
    assert {row["token"] for row in ShareService(ws).list()} == before_tokens

    # Plain HTTP loopback NEVER counts as phone-ready.
    loopback = deliver_review_share(
        ws,
        ReviewShareDeliveryRequest(
            role="editor",
            public_base_url="http://127.0.0.1:8765",
            tunnel_status=limited,
        ),
    )
    assert loopback["ok"] is False
    assert loopback["code"] == "loopback_only"

    # online_sharing_warnings surfaces relay_at_capacity when relay is configured and limited.
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_present.ready_relay_config",
        lambda: object(),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_delivery.read_tunnel_status",
        lambda **_kw: limited,
    )
    warnings = online_sharing_warnings()
    assert [w["code"] for w in warnings] == ["relay_at_capacity"]


@pytest.mark.asyncio
async def test_equal_https_editor_delivery_and_qr_across_gui_cli_and_mcp(
    two_track_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GUI, CLI, and MCP deliver the same verified HTTPS editor link + QR on the same episode."""
    online = _online_tunnel_status("https://share.example.com")
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_delivery.read_tunnel_status",
        lambda **_kw: online,
    )
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_delivery._default_probe_share_url",
        lambda _url, _timeout, _ca: {
            "reachable": True,
            "http_status": 200,
            "error_code": None,
            "detail": None,
        },
    )

    # 1) MCP deliver_review_share_tool
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE_CLIENT) as client:
            reply = await client.call_tool(
                "deliver_review_share_tool",
                {
                    "project_path": str(two_track_project),
                    "role": "editor",
                    "public_base_url": "https://share.example.com",
                },
            )
    assert not reply.is_error, reply.content
    first_content = reply.content[0]
    assert isinstance(first_content, TextContent)
    mcp_res = json.loads(first_content.text)
    assert mcp_res["ok"] is True
    assert mcp_res["delivery_ready"] is True
    assert mcp_res["role"] == "editor"
    assert mcp_res["url"].startswith("https://share.example.com/r/")
    assert mcp_res["qr_svg"].startswith("<svg ")
    assert mcp_res["qr_text"]

    # 2) CLI podcast review deliver
    cli_res = CLI_RUNNER.invoke(
        cli_app,
        [
            "review",
            "deliver",
            "--project",
            str(two_track_project),
            "--role",
            "editor",
            "--base-url",
            "https://share.example.com",
        ],
    )
    assert cli_res.exit_code == 0, cli_res.output
    cli_payload = json.loads(cli_res.stdout)
    assert cli_payload["ok"] is True
    assert cli_payload["delivery_ready"] is True
    assert cli_payload["role"] == "editor"
    assert cli_payload["url"].startswith("https://share.example.com/r/")
    assert cli_payload["qr_svg"].startswith("<svg ")
    assert cli_payload["qr_text"]

    # 3) GUI POST /api/shares/deliver + GET /api/shares/{token}/qr
    http_client = TestClient(create_app())
    gui_deliver = http_client.post(
        "/api/shares/deliver",
        json={
            "path": str(two_track_project),
            "role": "editor",
            "public_base_url": "https://share.example.com",
        },
    )
    assert gui_deliver.status_code == 200, gui_deliver.text
    gui_payload = gui_deliver.json()
    assert gui_payload["ok"] is True
    assert gui_payload["delivery_ready"] is True
    assert gui_payload["role"] == "editor"
    assert gui_payload["qr_svg"].startswith("<svg ")

    token = gui_payload["share"]["token"]
    monkeypatch.setattr(
        "podcast_mcp.gui.routes.shares._origin",
        lambda _req: "https://share.example.com",
    )
    gui_qr = http_client.get(
        f"/api/shares/{token}/qr",
        params={"path": str(two_track_project)},
    )
    assert gui_qr.status_code == 200, gui_qr.text
    qr_payload = gui_qr.json()
    assert qr_payload["delivery"]["delivery_ready"] is True
    assert qr_payload["svg"].startswith("<svg ")

    # 4) Verify CLI exits non-zero when relay returns 503.
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_delivery.read_tunnel_status",
        lambda **_kw: _limited_tunnel_status("https://share.example.com"),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_delivery._default_probe_share_url",
        lambda _url, _timeout, _ca: {
            "reachable": False,
            "http_status": 503,
            "error_code": "http_503",
            "detail": "HTTP 503",
        },
    )
    cli_fail = CLI_RUNNER.invoke(
        cli_app,
        [
            "review",
            "deliver",
            "--project",
            str(two_track_project),
            "--role",
            "editor",
            "--base-url",
            "https://share.example.com",
        ],
    )
    assert cli_fail.exit_code == 1
    cli_fail_payload = json.loads(cli_fail.stdout)
    assert cli_fail_payload["ok"] is False
    assert cli_fail_payload["code"] == "relay_capacity_503"


@pytest.mark.asyncio
async def test_explicit_host_authorized_https_lan_launch_holds_approves_and_runs(
    two_track_project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Explicit HTTPS LAN launch obeys Slice 1's shared approval policy across GUI, CLI, and MCP."""
    _set_review(two_track_project, "required")
    tls_cert = ensure_local_tls_cert(LAN_HOST, cert_dir=tmp_path / "tls")
    launched_calls: list[dict[str, Any]] = []

    def _fake_ensure_viewer(
        project_path: str | Path,
        *,
        host: str = "127.0.0.1",
        port: int = 8765,
        open_browser: bool = True,
        wait_sec: float = 8.0,
        tls: bool = False,
    ) -> GuiLaunchResult:
        launched_calls.append({"host": host, "port": port, "tls": tls})
        return GuiLaunchResult(
            ok=True,
            url=(
                f"{'https' if tls else 'http'}://{host}:{port}/"
                f"?project={project_path}&session_token=secret-owner-bearer"
            ),
            host=host,
            port=port,
            project_path=str(project_path),
            already_running=False,
            opened_browser=False,
            tls=tls,
            tls_certfile=str(tls_cert.certfile) if tls else None,
            tls_fingerprint_sha256=tls_cert.fingerprint_sha256 if tls else None,
        )

    monkeypatch.setattr(
        "podcast_mcp.services.collaboration.share_delivery._default_probe_share_url",
        lambda _url, _timeout, _ca: {
            "reachable": True,
            "http_status": 200,
            "error_code": None,
            "detail": None,
        },
    )

    with (
        patch(
            "podcast_mcp.services.collaboration.delegated_sharing.ensure_viewer",
            side_effect=_fake_ensure_viewer,
        ),
        patch(
            "podcast_mcp.services.app.ensure_viewer",
            side_effect=_fake_ensure_viewer,
        ),
    ):
        # 1) Assistant at required holds OpenNetworkViewer(tls=True) via GUI /api/shares/deliver.
        http_client = TestClient(create_app())
        held_resp = http_client.post(
            "/api/shares/deliver",
            headers={"X-Sharecut-Agent": "claude-code"},
            json={
                "path": str(two_track_project),
                "role": "editor",
                "lan_host": LAN_HOST,
                "lan_port": LAN_PORT,
                "tls": True,
            },
        )
        assert held_resp.status_code == 202, held_resp.text
        held_body = held_resp.json()
        assert held_body["status"] == "pending_host_approval"
        assert len(launched_calls) == 0

        # 2) Host approves held OpenNetworkViewer(tls=True) in Studio -> resumes immediately with tls=True!
        with acting_as(HostPerson("studio", "gui:host")):
            approved = submit_host_command_result(
                two_track_project,
                "ApproveEdits",
                {"ids": held_body["proposal_ids"]},
                client_id="gui:host",
            )
        assert approved["approved_ids"] == held_body["proposal_ids"]
        assert launched_calls == [{"host": LAN_HOST, "port": LAN_PORT, "tls": True}]

        # 3) Now active scoped host approval matches -> assistant delivers HTTPS LAN link + QR directly via MCP!
        with without_actor():
            async with Client(mcp_server.mcp, client_info=CLAUDE_CLIENT) as client:
                mcp_reply = await client.call_tool(
                    "deliver_review_share_tool",
                    {
                        "project_path": str(two_track_project),
                        "role": "editor",
                        "lan_host": LAN_HOST,
                        "lan_port": LAN_PORT,
                        "tls": True,
                    },
                )
        assert not mcp_reply.is_error, mcp_reply.content
        first_mcp = mcp_reply.content[0]
        assert isinstance(first_mcp, TextContent)
        delivered = json.loads(first_mcp.text)
        assert delivered["ok"] is True
        assert delivered["delivery_ready"] is True
        assert delivered["url"].startswith(f"https://{LAN_HOST}:{LAN_PORT}/r/")
        assert delivered["lan_launch"]["tls"] is True
        assert delivered["lan_launch"]["url"] == f"https://{LAN_HOST}:{LAN_PORT}"
        assert "session_token" not in json.dumps(delivered)
        assert "secret-owner-bearer" not in json.dumps(delivered)
        assert delivered["lan_launch"]["tls_fingerprint_sha256"] == tls_cert.fingerprint_sha256
        assert delivered["qr_svg"].startswith("<svg ")
        assert delivered["qr_text"]

        # Verify sync.db journal never persisted the owner session_token.
        from podcast_mcp.services.document_sync import DocumentSyncService

        journal_rows = DocumentSyncService.open(two_track_project).store.commands_after(0)
        assert "secret-owner-bearer" not in json.dumps(journal_rows)
        assert "session_token" not in json.dumps(
            [r for r in journal_rows if r.get("type") == "OpenNetworkViewer"]
        )

        # Unkeyed recording-room tokens without an active hosting browser must never
        # be marked delivery_ready with a scannable QR, even when HTTPS reachability is 200.
        ws_rec = ProjectWorkspace.open(two_track_project)
        room = ShareService(ws_rec).create_record_room()
        rec_qr = share_qr_for_host(
            ws_rec,
            room["guest"]["token"],
            public_base_url="https://share.example.com",
            probe=True,
            probe_fn=lambda _u, _t, _c: {
                "reachable": True,
                "http_status": 200,
                "error_code": None,
                "detail": None,
            },
        )
        assert rec_qr["svg"] is None
        assert rec_qr["delivery"]["delivery_ready"] is False
        assert rec_qr["delivery"]["code"] == "host_browser_keys_unavailable"

        # 4) Guest is always refused across delivery and QR helpers.
        ws = ProjectWorkspace.open(two_track_project)
        guest = Guest(
            "sh_guest",
            "guest:editor",
            frozenset(capabilities_for_role("editor")),
            "Guest",
        )
        with acting_as(guest):
            with pytest.raises(CodedPermissionError) as guest_del:
                deliver_review_share(
                    ws,
                    ReviewShareDeliveryRequest(
                        role="editor",
                        public_base_url="https://share.example.com",
                    ),
                )
            assert guest_del.value.code == "actor_not_permitted"
            with pytest.raises(CodedPermissionError) as guest_qr:
                share_qr_for_host(ws, delivered["share"]["token"])
            assert guest_qr.value.code == "actor_not_permitted"

        # 5) Explicit scoped approval for another actor does not authorize a different agent slug.
        with acting_as(HostAgent(slug=AgentSlug("other-agent"), client_id="mcp:other")):
            other_resp = http_client.post(
                "/api/shares/deliver",
                headers={"X-Sharecut-Agent": "other-agent"},
                json={
                    "path": str(two_track_project),
                    "role": "editor",
                    "lan_host": LAN_HOST,
                    "lan_port": LAN_PORT,
                    "tls": True,
                },
            )
            assert other_resp.status_code == 202

        # 6) Direct host grant also lets other-agent proceed.
        with without_actor():
            grant_delegated_sharing_approval(
                two_track_project,
                action="launch_network_viewer",
                scope_key=launch_scope_key(LAN_HOST, LAN_PORT),
                actor_slug="other-agent",
            )
        ok_other = http_client.post(
            "/api/shares/deliver",
            headers={"X-Sharecut-Agent": "other-agent"},
            json={
                "path": str(two_track_project),
                "role": "editor",
                "lan_host": LAN_HOST,
                "lan_port": LAN_PORT,
                "tls": True,
            },
        )
        assert ok_other.status_code == 200, ok_other.text
        assert ok_other.json()["ok"] is True
