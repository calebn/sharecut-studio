# ruff: noqa: F811, F401
from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Callable, Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any

import click
import pytest
import typer
from fastapi.testclient import TestClient
from tests.test_storage_restore import MemStore
from tests.test_storage_restore_on_demand import (
    Freed,
    _approved_social_clip,
    _dispatcher_grant,
    _released,
    freed,
    host,
    profiles,
    store,
)
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.range_target import RangeInterval, build_range_target
from podcast_mcp.engines.room_tone_pool import ensure_room_tone_pools
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import edits
from podcast_mcp.models import Transcript, TranscriptWord, load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.document import (
    PlayService,
    SessionSuggestionService,
    queue_room_tone_pools,
)
from podcast_mcp.services.document.boundary import (
    TrimBoundaryEdit,
    TrimBoundaryTarget,
    boundary_context,
)
from podcast_mcp.services.document.edit import EditService
from podcast_mcp.services.document.review_triage import ReviewTriageService
from podcast_mcp.services.jobs import studio_job_manager
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.workspace_paths import SourceReleasedError
from polling import wait_for
from source_review_helpers import _cut
from test_record_session_preview import _insert

pytestmark = pytest.mark.agent_review_required


def _mcp_tools() -> dict[str, dict[str, Any]]:
    return {t.name: t.input_schema for t in asyncio.run(mcp_server.mcp.list_tools())}


def _cli_leaves() -> dict[str, click.Command]:
    out: dict[str, click.Command] = {}

    def walk(command: Any, words: list[str]) -> None:
        children = getattr(command, "commands", None)
        if children is None:
            out[" ".join(words)] = command
            return
        for name, child in children.items():
            walk(child, [*words, name])

    walk(typer.main.get_command(app), [])
    return out


def _routes(method: str) -> list[str]:
    found: list[str] = []

    def walk(routes: Any) -> None:
        for route in routes:
            methods = getattr(route, "methods", None)
            if methods and method in methods:
                found.append(route.path)
            inner = getattr(route, "original_router", None)
            if inner is not None:
                walk(inner.routes)

    walk(create_app().routes)
    return sorted({p for p in found if p.startswith("/api/")})


MCP_TOOLS = _mcp_tools()
CLI = _cli_leaves()
GET_ROUTES = _routes("GET")
POST_ROUTES = _routes("POST")
OPENAPI = create_app().openapi()

MCP_RENDERS = frozenset(
    {
        "export_social_clips_tool",
        "segment_save_tool",
        "speaker_attribute_tool",
        "speaker_compare_pair_tool",
        "speaker_compare_window_tool",
        "speaker_enroll_tool",
        "speaker_gate_track_tool",
        "speaker_label_tool",
        "speaker_score_tool",
        "speaker_split_tool",
        "bounce_audio_tool",
        "export_audio_tool",
        "hear_session_suggestion_tool",
        "play_ab_tool",
        "play_audio_tool",
        "play_compare_tool",
        "play_compose_tool",
        "play_pending_preview_tool",
        "play_transcript_query_tool",
        "render_final",
        "render_preview",
    }
)
MCP_MAY_RENDER = frozenset({"pipeline_run"})
MCP_NOT_RUN = frozenset({"open_gui_tool", "model_download"})
CLI_RENDERS = frozenset(
    {
        "clips export",
        "edit debleed",
        "edit set-debleed",
        "episode export-aaf",
        "episode export-audition",
        "episode export-reaper",
        "segment save",
        "speaker attribute",
        "speaker compare",
        "speaker enroll",
        "speaker gate-track",
        "speaker label",
        "speaker score",
        "track room-tone extract",
        "pipeline bounce",
        "pipeline export-audio",
        "play ab",
        "play compose",
        "play pending-preview",
        "render-preview",
    }
)
CLI_MAY_RENDER = frozenset(
    {"pipeline run", "play", "review preview-session-suggestion", "storage restore-local"}
)
CLI_NOT_RUN = frozenset({"gui", "tunnel", "bootstrap", "setup", "transcribe"})
ROUTE_NOT_RUN = frozenset(
    {"/api/pipeline/events", "/api/bootstrap/events", "/api/host-mcp/activity"}
)

ROUTE_MAY_RENDER = frozenset(
    {
        "/api/audio",
        "/api/pending-preview",
        "/api/session-suggestion/hear",
        "/api/session-suggestion/hear-wav",
        "/api/review/{token}/daw/pending-preview",
        "/api/review/{token}/daw/pending-preview-image",
    }
)

POST_RENDERS = frozenset(
    {
        "/api/export/daw",
        "/api/segments",
        "/api/boundary/audition",
        "/api/export/bounce",
        "/api/export/deliverables",
        "/api/pipeline/render-preview",
        "/api/range-audio",
        "/api/review/{token}/daw/export",
        "/api/review/{token}/daw/range-audio",
        "/api/review/{token}/daw/render-preview",
    }
)
POST_MAY_RENDER = frozenset(
    {
        "/api/pipeline/run",
        "/api/review/{token}/daw/pipeline/run",
    }
)
# The person asked for every original back (the Storage sheet's "Get originals back").
POST_FETCHES = frozenset({"/api/project/storage/fetch"})
POST_NOT_RUN = frozenset(
    {
        "/api/bootstrap/run",
        "/api/diagnostics/bundle",
        "/api/diagnostics/submit",
        "/api/handoff/run",
        "/api/project/pick",
        "/api/project/pick-folder",
        "/api/project/reveal",
        "/api/projects/recent/reveal",
        "/api/export/files/reveal",
    }
)

MCP_ARGS: dict[str, list[dict[str, Any]]] = {
    "join_quality_tool": [
        {"track_id": "host", "cut_start": 0.3, "cut_end": 0.5, "timebase": "source"},
        {"track_id": "host", "join_sec": 1.0},
    ],
    "audition_context_tool": [
        {"start_sec": 0.0, "end_sec": 1.5},
        {"start_sec": 0.0, "end_sec": 1.5, "fresh": True},
        {"start_sec": 0.0, "end_sec": 1.5, "include_audio": True},
        {"start_sec": 0.0, "end_sec": 1.5, "compare_edit_id": "r1"},
        {"start_sec": 0.0, "end_sec": 1.5, "detail": "visual"},
    ],
    "triage_review_queue_tool": [{}, {"include_audio": True}],
    "apply_transcript_cleanup_tool": [{"corrections": {}}],
    "video_program_tool": [{"action": "show"}],
    "video_overlay_tool": [
        {"action": action} for action in ("list", "add", "move", "trim", "update", "remove")
    ],
    "video_picture_tool": [
        {"action": action} for action in ("frame_shot", "frame_camera", "captions", "outputs")
    ],
}

CLI_ARGS: dict[str, list[list[str]]] = {
    "edit join-quality": [
        ["--cut-start", "0.3", "--cut-end", "0.5", "--timebase", "source"],
        ["--join", "1.0"],
    ],
    "edit held": [[], ["--json"], ["--ids", "c1,c2"]],
    "play context": [[], ["--fresh"]],
    "edit approve": [["--ids", "c1"], ["--all"]],
    "edit move": [["--from-start", "0.2", "--from-end", "0.6", "--to", "1.5"]],
    "edit ripple-delete": [["--start", "0.2", "--end", "0.6"]],
    "edit set-clip-fade": [["--fade-in-ms", "5"]],
    "episode set-join-fade-limit": [["--ms", "20"]],
    "transcript context set": [["--show-title", "Sweep"]],
    "video clip": [["c1"], ["--all"]],
    "video outputs": [["--clear"]],
    "video camera relink": [["--use-changed", "--camera", "cam1", "--file", "cam1_m1"], ["."]],
}


CLI_OPTIONS = {
    "edit insert-gap --at": "0.5",
    "edit paste-segment --at": "0.5",
    "edit paste-segment --clipboard": "-",
    "episode set-agent-review --mode": "off",
    "episode set-room-tone-extract --mode": "off",
    "review select-session-take --take": "0",
    "speaker set-speaker-count --speakers": "1",
    "transcript cleanup-batch --corrections-json": '{"words": []}',
    "video frame --at": "0.5",
}
CLI_NUMBERS = {"--join": "1.0", "--db": "0.0", "--playhead": "0.5"}


def _values(path: Path) -> dict[str, Any]:
    clip = load_project(path).clips[0].id
    values: dict[str, Any] = {
        "project_path": str(path),
        "workspace_dir": str(path.parent),
        "clip_id": clip,
        "clip_ids": [clip],
        "left_clip_id": clip,
        "right_clip_id": clip,
        "edit_id": "r1",
        "ids": ["r1"],
        "record_ids": ["r1"],
        "item_id": "edit:r1",
        "action": "corroborate",
        "track_ids": ["host"],
        "clips": [],
        "edits": [],
        "entries": [],
        "points": [],
        "recommendations": [],
        "terms": [],
        "guest_names": [],
        "corrections": [],
        "target": {},
        "clipboard": {},
        "payload": {},
        "expected": {},
        "base_revision": None,
        "at": "end",
        "ms": 20,
        "mode": "local",
        "field": "title",
        "edge": "in",
        "component": "none",
        "version": 1,
        "index": 0,
        "effect_index": 0,
        "take_index": 0,
        "before_index": 0,
        "after_index": 1,
        "utterance_index": 0,
        "word_index": 0,
        "start_word_index": 0,
        "end_word_index": 0,
        "expected_speaker_count": 1,
        "start": 0.5,
        "end": 1.0,
        "start_sec": 0.0,
        "end_sec": 1.5,
        "source_start": 0.2,
        "source_end": 0.6,
        "insert_at": 1.5,
        "at_time": 1.0,
        "at_sec": 0.5,
        "keep_left_end": 0.4,
        "keep_right_start": 1.2,
        "join_sec": 1.0,
        "timeline_start": 0.5,
        "playhead_sec": 0.5,
        "source_sec": 0.1,
        "delta_sec": 0.1,
        "fader_db": 0.0,
        "gain_db": 0.0,
        "fade_in_ms": 1,
        "fade_out_ms": 1,
        "start_a": 0.0,
        "start_b": 0.0,
        "end_a": 1.0,
        "end_b": 1.0,
        "playing": False,
        "muted": False,
        "enabled": True,
        "bypass": False,
        "suppressed": False,
        "ignored": False,
        "auto_reduction": True,
        "verdict": "pass",
    }
    for name in ("track_id", "track", "track_a", "track_b", "from_lane", "to_lane"):
        values[name] = "host"
    return values


def _value(values: dict[str, Any], name: str) -> Any:
    spoken = {"query", "search", "source_query", "destination_query"}
    return values.get(name, "um" if name in spoken else "sweep")


@pytest.fixture
def swept(freed: Freed, monkeypatch: pytest.MonkeyPatch) -> Freed:
    path = freed[0]
    _approved_social_clip(path)
    monkeypatch.setenv("SDL_AUDIODRIVER", "dummy")
    monkeypatch.setenv("PULSE_RUNTIME_PATH", str(path.parent / "pulse"))
    project = load_project(path)
    words = [TranscriptWord(text="um", start=0.1 + i, end=0.3 + i) for i in range(2)]
    project.transcripts = [Transcript(track_id="host", source_id="orig", words=words)]
    project.edit_decisions = [_cut("c1", 0.3, 0.5), _cut("c2", 1.0, 1.3)]
    save_project(project)
    edits.propose_range_cut_tool(str(path), 0.5, 1.0, "r1")
    return freed


def _settle() -> None:
    """Wait out the jobs and background downloads a call started."""
    jobs = studio_job_manager()
    assert wait_for(
        lambda: jobs is None or not jobs.status()["running"],
        timeout=60,
    )


def _untouched(freed_project: Freed, bucket: MemStore) -> None:
    path, original, _ = freed_project
    _settle()
    assert bucket.downloads == [] and not original.exists() and _released(path)


def _call_mcp(tool: str, args: dict[str, Any]) -> str:
    try:
        return str(asyncio.run(mcp_server.mcp.call_tool(tool, args)))
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"


@pytest.mark.parametrize("tool", sorted(set(MCP_TOOLS) - MCP_NOT_RUN))
def test_no_mcp_tool_but_a_render_fetches_a_freed_original(
    tool: str, swept: Freed, store: MemStore
) -> None:
    path = swept[0]
    schema = MCP_TOOLS[tool]
    values = _values(path)
    for variant in MCP_ARGS.get(tool, [{}]):
        args = {name: _value(values, name) for name in schema.get("required", [])}
        if "project_path" in schema.get("properties", {}):
            args["project_path"] = str(path)
        out = _call_mcp(tool, {**args, **variant})
        assert "validation error" not in out, out
    if tool in MCP_RENDERS:
        assert len(store.downloads) == 1
    elif tool not in MCP_MAY_RENDER:
        _untouched(swept, store)


def _cli_argv(command: str, path: Path) -> list[str]:
    values = {**_values(path), "project": str(path)}
    argv = command.split()
    for param in CLI[command].params:
        option = None if param.param_type_name == "argument" else param.opts[0]
        if not param.required and option != "--track":
            continue
        value = _value(values, str(param.name))
        value = value[0] if isinstance(value, list) and value else value
        value = CLI_OPTIONS.get(f"{command} {option}", CLI_NUMBERS.get(str(option), value))
        if option is None:
            argv += [str(value)]
        elif getattr(param, "is_flag", False):
            argv += [option]
        else:
            argv += [option, str(value)]
    return argv


@pytest.mark.parametrize("command", sorted(set(CLI) - CLI_NOT_RUN))
def test_no_cli_command_but_a_render_fetches_a_freed_original(
    command: str, swept: Freed, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = swept[0]
    monkeypatch.chdir(path.parent)
    argv = _cli_argv(command, path)
    for extra in CLI_ARGS.get(command, [[]]):
        result = CliRunner().invoke(app, [*argv, *extra])
        assert "Usage: " not in result.output or "was freed" in result.output, result.output
        assert "No such option" not in result.output, result.output
        assert "Missing option" not in result.output, result.output
    if command in CLI_RENDERS:
        assert len(store.downloads) == 1
    elif command not in CLI_MAY_RENDER:
        _untouched(swept, store)


@pytest.fixture
def api(swept: Freed, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("PODCAST_SESSION_AUTHZ", "strict")
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", "t")
    monkeypatch.setenv("PODCAST_GUEST_RENDER", "1")
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    with TestClient(create_app(served_project=swept[0]), headers={"X-Podcast-Token": "t"}) as c:
        yield c


def _route_queries(path: Path) -> list[dict[str, str]]:
    base = {
        "path": str(path),
        "project": str(path),
        "edit_id": "r1",
        "track_id": "host",
        "track": "host",
        "start": "0.0",
        "end": "1.5",
        "start_sec": "0.0",
        "end_sec": "1.5",
        "t": "0.5",
        "before": "0",
        "after": "1",
        "index": "0",
        "suggestion_id": "s1",
        "take_index": "0",
    }
    return [base, *[{**base, "kind": k, "mode": "current"} for k in ("raw", "processed")]]


def _route_url(route: str, path: Path, token: str) -> str:
    clip = load_project(path).clips[0].id
    for name, value in {"token": token, "clip_id": clip, "track_id": "host"}.items():
        route = route.replace("{" + name + "}", value)
    return route


def _share_token(path: Path, sample: Path) -> str:
    ws = ProjectWorkspace.open(path)
    premix = ws.project.artifacts_dir() / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(sample, premix)
    version = ReviewService(ws).publish(label="sweep")
    share = ShareService(ws).create(
        review_version_id=version["id"],
        capabilities=["play", "view", "comment", "reply", "action", "suggest", "edit"],
        follow_latest=True,
    )
    return str(share["token"])


@pytest.mark.parametrize("route", [r for r in GET_ROUTES if r not in ROUTE_NOT_RUN])
def test_no_get_route_fetches_a_freed_original(
    route: str, api: TestClient, swept: Freed, store: MemStore, sample_wav: Path
) -> None:
    path = swept[0]
    token = _share_token(path, sample_wav) if "{token}" in route else "none"
    for query in _route_queries(path):
        assert api.get(_route_url(route, path, token), params=query).status_code != 500
    if route not in ROUTE_MAY_RENDER:
        _untouched(swept, store)


def _schema(schema: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        schema = OPENAPI["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]]
    return schema


def _example(schema: dict[str, Any], values: dict[str, Any], name: str = "") -> Any:
    schema = _schema(schema)
    for one_of in ("anyOf", "oneOf"):
        if one_of in schema:
            return _example(schema[one_of][0], values, name)
    if "const" in schema or "enum" in schema:
        return schema.get("const", schema.get("enum", [None])[0])
    kind = schema.get("type")
    if kind == "object":
        fields = schema.get("properties", {})
        return {n: _example(fields[n], values, n) for n in schema.get("required", [])}
    if kind == "array":
        return [_example(schema["items"], values, name)] if schema.get("minItems") else []
    known = values.get(name)
    expected = {"string": str, "integer": int, "number": (int, float), "boolean": bool}[str(kind)]
    if isinstance(known, expected):
        return known
    if schema.get("format") == "uuid":
        return "00000000-0000-4000-8000-000000000000"
    return {"string": "sweep", "integer": 1, "number": 0.5, "boolean": True}[str(kind)]


def _trim(path: Path) -> dict[str, Any]:
    clip = load_project(path).clips[0]
    return {"clip_id": clip.id, "edge": "out"}


def _boundary_body(path: Path) -> dict[str, Any]:
    project = load_project(path)
    target = TrimBoundaryTarget(**_trim(path))
    geometry = boundary_context(project, target, defaults=load_defaults()).geometry
    return {
        "path": str(path),
        "target": target.model_dump(),
        "expected_geometry": [g.model_dump() for g in geometry],
    }


def _audition_body(path: Path) -> dict[str, Any]:
    target = TrimBoundaryTarget(**_trim(path))
    project = load_project(path)
    return {
        "path": str(path),
        "target": target.model_dump(),
        "edit": TrimBoundaryEdit(
            **_trim(path), source_sec=project.clips[0].source_end - 0.2
        ).model_dump(),
        "expected_token": boundary_context(project, target, defaults=load_defaults()).token,
    }


def _range_body(path: Path) -> dict[str, Any]:
    target = build_range_target(load_project(path), [RangeInterval(start=0.0, end=1.0)], ["host"])
    return {"target": target.model_dump(mode="json")}


def _command_body(path: Path) -> dict[str, Any]:
    return {
        "type": "ApproveEdits",
        "payload": {"ids": ["c1"]},
        "client_id": "sweep",
        "client_seq": 1,
        "command_id": "sweep-1",
    }


POST_BODIES: dict[str, Callable[[Path], dict[str, Any]]] = {
    "/api/boundary/audition": _audition_body,
    "/api/boundary/context": _boundary_body,
    "/api/document/command": _command_body,
    "/api/range-audio": _range_body,
    "/api/review/{token}/daw/boundary/context": lambda path: {
        k: v for k, v in _boundary_body(path).items() if k != "path"
    },
    "/api/review/{token}/daw/document/command": _command_body,
    "/api/review/{token}/daw/range-audio": _range_body,
    "/api/segments": lambda path: {
        "path": str(path),
        "name": "sweep",
        "clip_ids": [load_project(path).clips[0].id],
    },
}


def _post_body(route: str, path: Path) -> dict[str, Any] | None:
    if route in POST_BODIES:
        return POST_BODIES[route](path)
    content = OPENAPI["paths"][route]["post"].get("requestBody", {}).get("content", {})
    if "application/json" not in content:
        return None
    body = _example(
        content["application/json"]["schema"], {**_values(path), "path": str(path), "format": "wav"}
    )
    assert isinstance(body, dict)
    return body


@pytest.mark.parametrize("route", [r for r in POST_ROUTES if r not in POST_NOT_RUN])
def test_no_post_route_but_a_render_fetches_a_freed_original(
    route: str, api: TestClient, swept: Freed, store: MemStore, sample_wav: Path
) -> None:
    path = swept[0]
    token = _share_token(path, sample_wav) if "{token}" in route else "none"
    if route in POST_RENDERS:
        (load_project(path).artifacts_dir() / "premix.wav").unlink(missing_ok=True)
    body = _post_body(route, path)
    for query in _route_queries(path):
        reply = api.post(_route_url(route, path, token), params=query, json=body)
        assert reply.status_code != 500, reply.text
        assert reply.status_code != 503 or route in POST_RENDERS, reply.text
        _settle()
    if route in POST_RENDERS:
        assert len(store.downloads) == 1
    elif route in POST_FETCHES:
        assert store.downloads
    elif route not in POST_MAY_RENDER:
        _untouched(swept, store)


def _await_review(path: Path) -> None:
    project = load_project(path)
    for edit in project.edit_decisions:
        edit.review_required = True
    save_project(project)


@pytest.mark.parametrize("query", [{"background": "true"}, {"edit_id": "c1"}])
def test_studio_warming_a_pending_edit_leaves_a_freed_original_freed(
    query: dict[str, str], api: TestClient, swept: Freed, store: MemStore
) -> None:
    path = swept[0]
    _await_review(path)

    reply = api.post("/api/pending-preview/warm", params={"path": str(path), **query})

    assert reply.status_code in (200, 404)
    assert reply.headers["X-Sharecut-Error-Code"] == "source_released"
    _untouched(swept, store)


def test_studio_warming_a_staged_session_leaves_a_freed_original_freed(
    api: TestClient, swept: Freed, store: MemStore
) -> None:
    path = swept[0]
    suggestion = _insert(ProjectWorkspace.open(path), 0.2, [1.0])

    reply = api.post(
        "/api/session-suggestion/warm", params={"path": str(path), "suggestion_id": suggestion}
    )

    assert reply.status_code in (200, 404)
    assert reply.headers["X-Sharecut-Error-Code"] == "source_released"
    _untouched(swept, store)


def test_a_warm_with_a_measured_mix_skips_a_freed_side_without_a_warning(
    swept: Freed,
    store: MemStore,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = swept[0]
    monkeypatch.setattr(PlayService, "mix_trim_db", lambda _self, **_kw: 0.0)
    ws = ProjectWorkspace.open(path)
    suggestion = _insert(ws, 0.2, [1.0])

    pending = PlayService(ws).warm_pending_preview("c1")
    session = SessionSuggestionService(ws).warm(suggestion)

    assert set(pending.sides.values()) == {"unavailable"}
    assert set(session.sides.values()) == {"unavailable"}
    assert [r for r in caplog.records if r.levelno >= logging.WARNING and r.exc_info] == []
    _untouched(swept, store)


def test_serving_and_room_tone_warming_never_fetch(swept: Freed, store: MemStore) -> None:
    path = swept[0]
    _await_review(path)

    queue_room_tone_pools(path)
    ensure_room_tone_pools(load_project(path), ["host"])
    with suppress(SourceReleasedError):
        EditService(ProjectWorkspace.open(path)).warm_approval_checks()
    PlayService(ProjectWorkspace.open(path)).audition_context_batch(edit_ids=["r1"])

    _untouched(swept, store)


def test_the_approval_check_refuses_on_a_freed_source(swept: Freed, store: MemStore) -> None:
    service = EditService(ProjectWorkspace.open(swept[0]))

    with pytest.raises(SourceReleasedError):
        service.held_by_checks(["c1", "c2"])

    assert service.check_proposed(["c1", "c2"]) == ({}, False)
    _untouched(swept, store)


@pytest.mark.parametrize("action", ["corroborate", "clear_unsure"])
def test_triage_cannot_pre_clear_an_edit_whose_audio_it_cannot_read(
    action: str, swept: Freed, store: MemStore
) -> None:
    service = ReviewTriageService(ProjectWorkspace.open(swept[0]))

    with pytest.raises(CodedError) as raised:
        service.resolve_item("edit:c1", action, "checked")

    assert raised.value.code == "source_released"
    _untouched(swept, store)
