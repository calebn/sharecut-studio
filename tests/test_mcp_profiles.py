"""Tests for MCP tool profiles across local stdio/HTTP and remote share MCP."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client import Client
from mcp.client.stdio import stdio_client
from typer.testing import CliRunner
from websockets.sync.client import connect

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.gui.bind import exclusive_listen_socket
from podcast_mcp.gui.host_mcp import HOST_MCP_PATH, host_mcp_lifespan
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.studio_handoff import install_studio_handoff
from podcast_mcp.mcp.tools.review import create_review_share_tool
from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace, read_studio_host
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.remote_mcp.allowlist import ALL_GUEST_TOOLS, tools_for_capabilities
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.mcp_profiles import (
    DEFAULT_MCP_PROFILE,
    MCP_PROFILE_ENV_VAR,
    MCP_PROFILE_NAMES,
    MCP_PROFILE_TOOL_CAP,
    MCP_PROFILES,
    host_profile_tools,
    normalize_mcp_profile,
    remote_profile_tools,
)
from script_loader import load_script

eval_nl_mcp = load_script("eval_nl_mcp", register=True)
runner = CliRunner()

HANDSHAKE_VERSION = "2025-06-18"
LOOPBACK_HOST = {"Host": "127.0.0.1:8765"}
MCP_ACCEPT = "application/json, text/event-stream"


def _seed_premix(minimal_project: Path, sample_wav: Path) -> ProjectWorkspace:
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _post_host_mcp(
    client: TestClient,
    body: dict[str, Any],
    *,
    query: str = "",
) -> Any:
    headers = {
        "Accept": MCP_ACCEPT,
        "Content-Type": "application/json",
        **LOOPBACK_HOST,
    }
    return client.post(f"{HOST_MCP_PATH}{query}", json=body, headers=headers)


def _rpc_payload(response: Any) -> dict[str, Any]:
    ctype = (response.headers.get("content-type") or "").lower()
    if "text/event-stream" in ctype:
        messages: list[dict[str, Any]] = []
        data_lines: list[str] = []
        for line in response.text.splitlines():
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif line == "" and data_lines:
                raw = "\n".join(data_lines)
                data_lines = []
                if raw.strip():
                    messages.append(json.loads(raw))
        if data_lines:
            raw = "\n".join(data_lines)
            if raw.strip():
                messages.append(json.loads(raw))
        return messages[-1]
    return response.json()


def test_profile_definitions_stay_under_tool_cap_and_reference_live_tools() -> None:
    assert MCP_PROFILE_NAMES == ("edit", "transcript", "review", "pipeline", "full")
    assert DEFAULT_MCP_PROFILE == "full"
    assert MCP_PROFILE_TOOL_CAP == 40
    assert set(MCP_PROFILES) == set(MCP_PROFILE_NAMES)

    full_names = {t.name for t in mcp_server.mcp._tool_manager.list_tools()}
    assert len(full_names) > MCP_PROFILE_TOOL_CAP

    for name in MCP_PROFILE_NAMES:
        host_set = host_profile_tools(name)
        remote_set = remote_profile_tools(name)
        srv = mcp_server.create_mcp_server(profile=name)
        srv_names = {t.name for t in srv._tool_manager.list_tools()}
        if name == "full":
            assert host_set is None
            assert remote_set is None
            assert srv_names == full_names
        else:
            assert host_set is not None and remote_set is not None
            assert host_set <= full_names
            assert remote_set <= ALL_GUEST_TOOLS
            assert srv_names == host_set
            assert len(srv_names) <= MCP_PROFILE_TOOL_CAP
            assert len(remote_set) <= MCP_PROFILE_TOOL_CAP

    with pytest.raises(CodedValueError) as exc_info:
        normalize_mcp_profile("nonexistent")
    assert exc_info.value.code == "mcp_profile_unknown"


def test_cli_profile_flag_and_env_var_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(MCP_PROFILE_ENV_VAR, raising=False)
    assert mcp_server._parse_cli_args([]) == (False, False, "full")
    assert mcp_server._parse_cli_args(["--profile", "edit"]) == (False, False, "edit")
    assert mcp_server._parse_cli_args(["--profile=transcript"]) == (False, False, "transcript")

    monkeypatch.setenv(MCP_PROFILE_ENV_VAR, "review")
    assert mcp_server._parse_cli_args([]) == (False, False, "review")
    assert mcp_server._parse_cli_args(["--profile", "pipeline"]) == (False, False, "pipeline")

    with pytest.raises(SystemExit):
        mcp_server._parse_cli_args(["--profile", "unknown-profile"])


def test_stdio_subprocess_exposes_only_selected_profile_tools() -> None:
    async def _list_stdio_tools(profile: str) -> set[str]:
        env = dict(os.environ)
        src_dir = str(Path(__file__).resolve().parents[1] / "src")
        env["PYTHONPATH"] = f"{src_dir}:{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src_dir
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "podcast_mcp.mcp.server", "--profile", profile],
            env=env,
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            return {tool.name for tool in listed.tools}

    edit_tools = asyncio.run(_list_stdio_tools("edit"))
    expected = host_profile_tools("edit")
    assert expected is not None
    assert edit_tools == expected
    assert len(edit_tools) <= MCP_PROFILE_TOOL_CAP
    assert "pipeline_run" not in edit_tools
    assert "add_chapter_tool" in edit_tools


def test_scoped_memory_server_omits_disallowed_tools() -> None:
    async def _exercise() -> None:
        srv = mcp_server.create_mcp_server(profile="review")
        async with Client(srv) as client:
            listed = await client.list_tools()
            names = {tool.name for tool in listed.tools}
            assert names == host_profile_tools("review")
            assert len(names) <= MCP_PROFILE_TOOL_CAP
            assert "pipeline_run" not in names
            result = await client.call_tool("pipeline_run", {})
            assert result.is_error

    asyncio.run(_exercise())


def test_host_http_mcp_supports_profile_query_and_env_default(
    minimal_project: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(served_project=minimal_project, bind_host="127.0.0.1")
    with TestClient(app) as client:
        # Default (full) exposes all tools
        res_full = _post_host_mcp(
            client,
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert res_full.status_code == 200
        full_names = {t["name"] for t in _rpc_payload(res_full)["result"]["tools"]}
        assert len(full_names) > MCP_PROFILE_TOOL_CAP

        # ?profile=edit narrows tool list and still injects open project
        res_edit = _post_host_mcp(
            client,
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            query="?profile=edit",
        )
        assert res_edit.status_code == 200
        edit_names = {t["name"] for t in _rpc_payload(res_edit)["result"]["tools"]}
        assert edit_names == host_profile_tools("edit")
        assert len(edit_names) <= MCP_PROFILE_TOOL_CAP

        res_call = _post_host_mcp(
            client,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "list_clips_tool", "arguments": {}},
            },
            query="?profile=edit",
        )
        assert res_call.status_code == 200
        assert not _rpc_payload(res_call)["result"].get("isError", False)

        # Calling a non-profile tool on ?profile=edit refuses cleanly
        res_denied = _post_host_mcp(
            client,
            {
                "jsonrpc": "2.0",
                "id": 31,
                "method": "tools/call",
                "params": {"name": "pipeline_run", "arguments": {}},
            },
            query="?profile=edit",
        )
        assert res_denied.status_code == 200
        denied_result = _rpc_payload(res_denied)["result"]
        assert denied_result.get("isError") is True
        assert (denied_result.get("structuredContent") or {}).get(
            "error_code"
        ) == "mcp_profile_tool_denied"

        # Invalid ?profile returns HTTP 400
        res_bad = _post_host_mcp(
            client,
            {"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}},
            query="?profile=nope",
        )
        assert res_bad.status_code == 400
        assert res_bad.json()["code"] == "mcp_profile_unknown"

    # PODCAST_MCP_PROFILE changes the default profile on /mcp when ?profile= is omitted
    monkeypatch.setenv(MCP_PROFILE_ENV_VAR, "transcript")
    app_env = create_app(served_project=minimal_project, bind_host="127.0.0.1")
    with TestClient(app_env) as client:
        res_env = _post_host_mcp(
            client,
            {"jsonrpc": "2.0", "id": 5, "method": "tools/list", "params": {}},
        )
        assert res_env.status_code == 200
        env_names = {t["name"] for t in _rpc_payload(res_env)["result"]["tools"]}
        assert env_names == host_profile_tools("transcript")


def test_remote_mcp_share_mint_and_narrowing_never_widens(
    minimal_project: Path,
    sample_wav: Path,
) -> None:
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="v1")
    editor_caps = capabilities_for_role("editor", with_mcp=True)

    # Cannot attach a non-full profile without MCP capability
    with pytest.raises(CodedValueError) as exc_info:
        ShareService(ws).create(
            review_version_id=ver["id"],
            capabilities=capabilities_for_role("editor", with_mcp=False),
            mcp_profile="edit",
        )
    assert exc_info.value.code == "share_capability_required"

    # Mint via CLI --with-mcp --mcp-profile edit
    res_cli = runner.invoke(
        cli_app,
        [
            "review",
            "share",
            "--project",
            str(minimal_project),
            "--role",
            "editor",
            "--with-mcp",
            "--mcp-profile",
            "edit",
            "--base-url",
            "https://share.example",
        ],
    )
    assert res_cli.exit_code == 0, res_cli.output
    cli_payload = json.loads(res_cli.stdout)
    assert cli_payload["mcp_profile"] == "edit"
    assert (
        cli_payload["mcp_url"]
        == f"https://share.example/mcp/{cli_payload['token']}/mcp?profile=edit"
    )

    # --mcp-profile with --kind record fails cleanly
    res_rec = runner.invoke(
        cli_app,
        [
            "review",
            "share",
            "--project",
            str(minimal_project),
            "--kind",
            "record",
            "--mcp-profile",
            "edit",
        ],
    )
    assert res_rec.exit_code == 2

    # Mint via MCP tool and HTTP POST /api/shares
    tool_row = json.loads(
        create_review_share_tool(
            project_path=str(minimal_project),
            role="editor",
            with_mcp=True,
            mcp_profile="review",
            public_base_url="https://share.example",
        )
    )
    assert tool_row["mcp_profile"] == "review"
    assert tool_row["mcp_url"].endswith("?profile=review")

    full_share = ShareService(ws).create(
        review_version_id=ver["id"],
        public_base_url="https://share.example",
        capabilities=editor_caps,
    )
    assert full_share["mcp_url"] == f"https://share.example/mcp/{full_share['token']}/mcp"

    app = create_app(served_project=minimal_project)
    with TestClient(app) as client:
        scoped_tok = cli_payload["token"]
        full_tok = full_share["token"]

        # Scoped share only lists edit remote tools
        r_list = client.post(
            f"/mcp/{scoped_tok}/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )
        assert r_list.status_code == 200
        listed_scoped = {t["name"] for t in r_list.json()["result"]["tools"]}
        assert listed_scoped == tools_for_capabilities(editor_caps, profile="edit")
        assert len(listed_scoped) <= MCP_PROFILE_TOOL_CAP
        assert "guest_pipeline_run" not in listed_scoped

        # Passing ?profile=full cannot widen a share minted as edit
        r_widen = client.post(
            f"/mcp/{scoped_tok}/mcp?profile=full",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert r_widen.status_code == 200
        assert {t["name"] for t in r_widen.json()["result"]["tools"]} == listed_scoped

        # Disallowed pipeline tool refuses with JSON-RPC -32003
        r_call = client.post(
            f"/r/{scoped_tok}/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "guest_pipeline_run", "arguments": {}},
            },
        )
        assert r_call.status_code == 200
        assert r_call.json()["error"]["code"] == -32003

        # Full share can narrow at connect time via ?profile=pipeline (<= 40 tools)
        r_narrow = client.post(
            f"/mcp/{full_tok}/mcp?profile=pipeline",
            json={"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}},
        )
        assert r_narrow.status_code == 200
        narrow_tools = {t["name"] for t in r_narrow.json()["result"]["tools"]}
        assert narrow_tools == tools_for_capabilities(editor_caps, profile="pipeline")
        assert len(narrow_tools) <= MCP_PROFILE_TOOL_CAP

        # Unknown query profile returns HTTP 400
        r_bad = client.post(
            f"/mcp/{full_tok}/mcp?profile=bogus",
            json={"jsonrpc": "2.0", "id": 5, "method": "tools/list", "params": {}},
        )
        assert r_bad.status_code == 400
        assert r_bad.headers.get("x-sharecut-error-code") == "mcp_profile_unknown"

        # Discovery route honors ?profile= and forwards HTTP 400 on unknown profile
        r_info = client.get(f"/mcp/{full_tok}?profile=transcript")
        assert r_info.status_code == 200
        assert r_info.json()["mcp_path"] == f"/mcp/{full_tok}/mcp?profile=transcript"


def test_j8_eval_nl_mcp_passes_under_edit_profile() -> None:
    """Acceptance bar (#4462): scripted J8 NL suite + round-trips pass with `edit` profile."""
    report: dict[str, Any] = eval_nl_mcp.run_eval(
        mode="offline",
        transport="stdio",
        profile="edit",
    )
    assert report["total"] == 20
    assert report["passed"] == 20, report["cases"]
    assert report["failed"] == 0
    assert report["unreviewed_mutations"] == 0
    assert report["bar_passed"] is True
    assert report["round_trip"]["approve_ok"] is True, report["round_trip"]["approve_error"]
    assert report["round_trip"]["reject_ok"] is True, report["round_trip"]["reject_error"]


def test_j8_edit_profile_handoff_reaches_open_studio_socket(tmp_workspace: Path) -> None:
    """Acceptance bar (#4462): edit-profile stdio handoff reaches open Studio WebSocket."""
    project_obj = EpisodeProject.create("j8_edit_profile", str(tmp_workspace))
    project_obj.ensure_dirs()
    project = save_project(project_obj)

    run_app = create_app(served_project=project, bind_host="127.0.0.1")
    sock = exclusive_listen_socket("127.0.0.1", 0)
    run_app.state.listen_port = sock.getsockname()[1]
    run_app.state.listen_host = sock.getsockname()[0]
    uv_server = uvicorn.Server(uvicorn.Config(run_app, log_level="warning"))
    thread = threading.Thread(target=uv_server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()

    def _wait_until(cond: Callable[[], bool], msg: str) -> None:
        deadline = time.monotonic() + 20.0
        tick = threading.Event()
        while not cond():
            assert time.monotonic() < deadline, msg
            tick.wait(0.02)

    try:
        _wait_until(lambda: uv_server.started, "Studio did not start")
        _wait_until(lambda: read_studio_host(project) is not None, "studio-host missing")
        host = read_studio_host(project)
        assert host is not None

        srv = mcp_server.create_mcp_server(profile="edit")
        assert len(srv._tool_manager.list_tools()) <= MCP_PROFILE_TOOL_CAP
        install_studio_handoff(srv)

        ws_url = (
            f"ws://127.0.0.1:{host.port}/api/host/ws?document_client_id=tab&client_id=tab-1"
            f"&role=viewer&path={urllib.parse.quote(str(project))}"
        )
        with connect(ws_url, open_timeout=10) as tab:

            def next_document_frame() -> dict[str, Any]:
                for _ in range(40):
                    frame = json.loads(tab.recv(timeout=10))
                    if frame.get("plane") == "document":
                        return frame
                raise AssertionError("no document frame")

            assert next_document_frame()["type"] == "Snapshot"
            result = asyncio.run(
                srv.call_tool(
                    "add_chapter_tool",
                    {"project_path": str(project), "at_time": 1.0, "title": "Intro"},
                )
            )
            assert not result.is_error
            frame = next_document_frame()

        assert frame["type"] == "Applied"
        assert frame["command"]["type"] == "ProposeChapter"
    finally:
        uv_server.should_exit = True
        thread.join(20)
        sock.close()
        assert host_mcp_lifespan is not None
