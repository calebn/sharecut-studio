from __future__ import annotations

import ast
import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, TypeAdapter

import test_service_result_types as guard
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services import remote_mcp as remote_mcp_facade
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.remote_mcp import (
    GuestAudioInfoResult,
    GuestCommentResult,
    GuestJobEnvelopeResult,
    JsonRpcErrorObj,
    JsonRpcErrorResponse,
    JsonRpcResponse,
    JsonRpcResultResponse,
    handle_mcp_jsonrpc,
    mcp_rate_limit_error,
)
from podcast_mcp.services.remote_mcp import limits as limits_mod
from podcast_mcp.services.remote_mcp import protocol as protocol_mod
from podcast_mcp.services.remote_mcp import results as results_mod
from podcast_mcp.services.remote_mcp import tools as tools_mod
from podcast_mcp.services.remote_mcp.context import (
    clear_remote_mcp_context,
    resolve_remote_mcp_context,
    set_remote_mcp_context,
)
from podcast_mcp.services.remote_mcp.protocol import internal_error
from podcast_mcp.util.rate_limit import RateLimitDecision


def _strict_validate(tp: Any, value: Any) -> Any:
    if hasattr(tp, "__required_keys__"):
        keys = set(value)
        assert tp.__required_keys__ <= keys <= (tp.__required_keys__ | tp.__optional_keys__)
    return TypeAdapter(tp).validate_python(value, strict=True, extra="forbid")


def test_public_result_types_exported_from_remote_mcp_facade() -> None:
    exported = (
        ("GuestAudioInfoResult", GuestAudioInfoResult),
        ("GuestCommentResult", GuestCommentResult),
        ("GuestJobEnvelopeResult", GuestJobEnvelopeResult),
        ("JsonRpcErrorObj", JsonRpcErrorObj),
        ("JsonRpcErrorResponse", JsonRpcErrorResponse),
        ("JsonRpcResponse", JsonRpcResponse),
        ("JsonRpcResultResponse", JsonRpcResultResponse),
    )
    for name, cls in exported:
        assert getattr(remote_mcp_facade, name) is cls
        assert getattr(results_mod, name) is cls


def test_typeddict_required_and_optional_keys() -> None:
    assert JsonRpcErrorObj.__required_keys__ == frozenset({"code", "message"})
    assert JsonRpcErrorObj.__optional_keys__ == frozenset({"data"})

    assert JsonRpcErrorResponse.__required_keys__ == frozenset({"jsonrpc", "id", "error"})
    assert JsonRpcErrorResponse.__optional_keys__ == frozenset()

    assert JsonRpcResultResponse.__required_keys__ == frozenset({"jsonrpc", "id", "result"})
    assert JsonRpcResultResponse.__optional_keys__ == frozenset()

    assert GuestAudioInfoResult.__required_keys__ == frozenset(
        {"review_audio_path", "daw_premix_path", "note"}
    )
    assert GuestAudioInfoResult.__optional_keys__ == frozenset()

    assert GuestCommentResult.__required_keys__ == frozenset({"comment"})
    assert GuestCommentResult.__optional_keys__ == frozenset()

    assert GuestJobEnvelopeResult.__required_keys__ == frozenset({"job"})
    assert GuestJobEnvelopeResult.__optional_keys__ == frozenset()


def test_remote_mcp_has_no_bare_dict_returns() -> None:
    remote_mcp_dir = Path(results_mod.__file__).resolve().parent
    bare_dicts: list[str] = []
    for path in sorted(remote_mcp_dir.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and guard._is_dict(
                node.returns
            ):
                bare_dicts.append(f"{path.name}:{node.lineno}:{node.name}")
    assert bare_dicts == []


def test_remote_mcp_runtime_type_hints() -> None:
    assert typing.get_type_hints(limits_mod.mcp_rate_limit_error)["return"] is JsonRpcErrorResponse
    assert typing.get_type_hints(mcp_rate_limit_error)["return"] is JsonRpcErrorResponse

    assert typing.get_type_hints(protocol_mod.internal_error)["return"] is JsonRpcErrorResponse
    assert typing.get_type_hints(protocol_mod._result)["return"] is JsonRpcResultResponse
    assert typing.get_type_hints(protocol_mod._error)["return"] is JsonRpcErrorResponse
    assert typing.get_type_hints(protocol_mod._tool_result)["return"] is JsonRpcResultResponse
    assert (
        typing.get_type_hints(protocol_mod.handle_mcp_jsonrpc)["return"] == JsonRpcResponse | None
    )
    assert typing.get_type_hints(handle_mcp_jsonrpc)["return"] == JsonRpcResponse | None
    assert typing.get_type_hints(protocol_mod._dispatch)["return"] == JsonRpcResponse
    assert typing.get_type_hints(protocol_mod._tool_failure)["return"] == JsonRpcResponse

    assert typing.get_type_hints(tools_mod.guest_audio_info)["return"] is GuestAudioInfoResult
    assert typing.get_type_hints(tools_mod.guest_add_comment)["return"] is GuestCommentResult
    assert typing.get_type_hints(tools_mod.guest_render_preview)["return"] is GuestJobEnvelopeResult
    assert (
        typing.get_type_hints(tools_mod.guest_render_preview_job)["return"]
        is GuestJobEnvelopeResult
    )
    assert typing.get_type_hints(tools_mod.guest_get_project)["return"] == Mapping[str, Any]
    assert typing.get_type_hints(tools_mod.guest_pipeline_status)["return"] == Mapping[str, Any]
    assert typing.get_type_hints(tools_mod.tool_input_schema)["return"] == Mapping[str, Any]
    assert (
        typing.get_type_hints(tools_mod._request_models)["return"] == Mapping[str, type[BaseModel]]
    )
    assert typing.get_type_hints(tools_mod._validated_arguments)["return"] == Mapping[str, Any]


def test_jsonrpc_error_and_rate_limit_wire_parity() -> None:
    decision = RateLimitDecision(allowed=False, bucket="host_mutate", retry_after_sec=1.5)
    rate_err = mcp_rate_limit_error("req-1", decision)
    assert type(rate_err) is dict
    assert list(rate_err) == ["jsonrpc", "id", "error"]
    assert rate_err == {
        "jsonrpc": "2.0",
        "id": "req-1",
        "error": {
            "code": -32029,
            "message": "rate limit exceeded (mutate); retry after 2s",
            "data": {
                "detail": "rate limit exceeded",
                "bucket": "mutate",
                "retry_after_sec": 1.5,
            },
        },
    }
    _strict_validate(JsonRpcErrorResponse, rate_err)
    _strict_validate(JsonRpcResponse, rate_err)

    int_err = internal_error(7)
    assert type(int_err) is dict
    assert list(int_err) == ["jsonrpc", "id", "error"]
    assert int_err == {
        "jsonrpc": "2.0",
        "id": 7,
        "error": {"code": -32603, "message": "internal error"},
    }
    assert "data" not in int_err["error"]
    _strict_validate(JsonRpcErrorResponse, int_err)
    _strict_validate(JsonRpcResponse, int_err)


def _seed_premix(minimal_project: Path, sample_wav: Path) -> ProjectWorkspace:
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def test_handle_mcp_jsonrpc_wire_parity(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path
) -> None:
    del tmp_workspace
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="wire")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        public_base_url="https://share.example",
        capabilities=capabilities_for_role("editor", with_mcp=True),
    )
    token = share["token"]

    assert (
        handle_mcp_jsonrpc(
            token,
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        is None
    )

    ping_res = handle_mcp_jsonrpc(token, {"jsonrpc": "2.0", "id": 1, "method": "ping"})
    assert ping_res is not None
    assert type(ping_res) is dict
    assert list(ping_res) == ["jsonrpc", "id", "result"]
    assert ping_res == {"jsonrpc": "2.0", "id": 1, "result": {}}
    _strict_validate(JsonRpcResultResponse, ping_res)
    _strict_validate(JsonRpcResponse, ping_res)

    unknown_method = handle_mcp_jsonrpc(
        token, {"jsonrpc": "2.0", "id": 2, "method": "nonexistent/method"}
    )
    assert unknown_method is not None
    assert type(unknown_method) is dict
    assert list(unknown_method) == ["jsonrpc", "id", "error"]
    assert unknown_method["error"]["code"] == -32601
    _strict_validate(JsonRpcErrorResponse, unknown_method)
    _strict_validate(JsonRpcResponse, unknown_method)

    invalid_args = handle_mcp_jsonrpc(
        token,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "guest_add_comment", "arguments": {}},
        },
    )
    assert invalid_args is not None
    assert invalid_args["error"]["code"] == -32602
    assert "data" in invalid_args["error"]
    _strict_validate(JsonRpcErrorResponse, invalid_args)
    _strict_validate(JsonRpcResponse, invalid_args)

    missing_share = handle_mcp_jsonrpc(
        "nonexistent-share-token", {"jsonrpc": "2.0", "id": 4, "method": "ping"}
    )
    assert missing_share is not None
    assert missing_share["error"]["code"] == -32004
    _strict_validate(JsonRpcErrorResponse, missing_share)
    _strict_validate(JsonRpcResponse, missing_share)


def test_fixed_shape_guest_tools_wire_parity(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del tmp_workspace
    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="tools")
    share = ShareService(ws).create(
        review_version_id=ver["id"],
        public_base_url="https://share.example",
        capabilities=capabilities_for_role("editor", with_mcp=True),
    )
    token = share["token"]
    ctx = resolve_remote_mcp_context(token)

    class FakeJob:
        id = "render-wire-1"
        kind = "render_preview"
        project_path = str(ws.path)
        status = "ok"
        error = None

        def snapshot(self) -> dict[str, Any]:
            return {
                "id": "render-wire-1",
                "kind": "render_preview",
                "status": "ok",
                "current": 1,
                "total": 1,
            }

    class FakeJobs:
        def start_render_preview(self, _path: Path, *, share_id: str | None = None) -> FakeJob:
            del share_id
            return FakeJob()

        def get_job(self, _job_id: str) -> FakeJob:
            return FakeJob()

    monkeypatch.setenv("PODCAST_GUEST_RENDER", "1")
    monkeypatch.setattr("podcast_mcp.services.jobs.shared_job_manager", lambda: FakeJobs())

    set_remote_mcp_context(ctx)
    try:
        audio_info = tools_mod.guest_audio_info()
        assert type(audio_info) is dict
        assert list(audio_info) == ["review_audio_path", "daw_premix_path", "note"]
        assert audio_info["review_audio_path"] == f"/api/review/{token}/audio"
        assert audio_info["daw_premix_path"] == f"/api/review/{token}/daw/audio?kind=premix"
        _strict_validate(GuestAudioInfoResult, audio_info)

        comment_out = tools_mod.guest_add_comment(
            body="Nice intro",
            author="Guest",
            timeline_start=1.5,
        )
        assert type(comment_out) is dict
        assert list(comment_out) == ["comment"]
        _strict_validate(GuestCommentResult, comment_out)

        started = tools_mod.guest_render_preview()
        assert type(started) is dict
        assert list(started) == ["job"]
        _strict_validate(GuestJobEnvelopeResult, started)

        polled = tools_mod.guest_render_preview_job("render-wire-1")
        assert type(polled) is dict
        assert list(polled) == ["job"]
        assert polled == started
        _strict_validate(GuestJobEnvelopeResult, polled)
    finally:
        clear_remote_mcp_context()
