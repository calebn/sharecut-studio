"""Every guest tool, called on every role by the official MCP SDK against a real server."""

from __future__ import annotations

import base64
import socket
import threading
from types import SimpleNamespace

import pytest
import uvicorn
from jsonschema import Draft202012Validator
from mcp import Client, MCPError

from guest_helpers import seed_transcript_project
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import CommentActionItem, EditDecision, TimelineComment
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.remote_mcp.tools import TOOL_HANDLERS, list_tool_defs

ROLES = ("viewer", "commenter", "editor")
COMMENT = "0" * 31 + "1"


@pytest.fixture
def world(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    monkeypatch.setenv("PODCAST_GUEST_RENDER", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "0")
    attribution = SpeakerAttribution(
        speaker_count=2,
        duration=10.0,
        turns=(SpeakerTurn(0.0, 5.0, (0,), 0.9), SpeakerTurn(5.0, 10.0, (1,), 0.9)),
        backend="stub",
        method="cluster",
    )
    done = SimpleNamespace(last_step=None, steps=[], job_result=dict)
    monkeypatch.setattr(
        "podcast_mcp.services.media.speaker.resolve_speaker_backend",
        lambda name=None: SimpleNamespace(name=lambda: "stub"),
    )
    monkeypatch.setattr(
        "podcast_mcp.services.media.speaker.attribute_speakers", lambda *_a, **_k: attribution
    )
    for name in ("run", "export_audio"):
        monkeypatch.setattr(
            f"podcast_mcp.services.pipeline.PipelineService.{name}", lambda *_a, **_k: done
        )
    for name in ("ensure_whisper_cached_for_run", "ensure_word_aligner_for_run"):
        monkeypatch.setattr(
            f"podcast_mcp.services.collaboration.guest_project_ops.{name}", lambda *_a, **_k: None
        )
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = seed_transcript_project(minimal_project, sample_wav, with_take=False)
        ws.project.edit_decisions = [
            EditDecision(id="pending", track_id="host", start=0.5, end=0.9, applied=False)
        ]
        ws.project.comments = [
            TimelineComment(
                id=COMMENT,
                body="Seeded",
                author="Host",
                created_at="2026-01-01T00:00:00Z",
                timeline_start=0.5,
                action_items=[CommentActionItem(id="act", text="Trim")],
            )
        ]
        ws.save()
        version = ReviewService(ws).publish(label="Every tool")["id"]
    share = ShareService(ws)
    tokens = {
        role: share.create(
            review_version_id=version,
            capabilities=capabilities_for_role(role, with_mcp=True),
            follow_latest=True,
        )["token"]
        for role in ROLES
    }
    app = create_app()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    startup_complete = threading.Event()

    class _ReadyServer(uvicorn.Server):
        async def startup(self, sockets: list[socket.socket] | None = None) -> None:
            await super().startup(sockets=sockets)
            startup_complete.set()

    server = _ReadyServer(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        assert startup_complete.wait(timeout=30) and server.started
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        yield SimpleNamespace(
            urls={role: f"{base}/mcp/{tokens[role]}/mcp" for role in ROLES},
            audio=base64.b64encode(sample_wav.read_bytes()).decode(),
        )
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()


async def _ignore(*_progress: object) -> None:
    return None


def _calls(audio: str) -> list[tuple[str, dict]]:
    """Every guest tool, in an order where later calls find earlier results."""
    word = {"track_id": "host", "source_id": None, "word_index": 0}
    return [
        ("guest_add_comment", {"body": "Tighten", "author": "Ana", "timeline_start": 0.5}),
        ("guest_add_reply", {"comment_id": COMMENT, "body": "Yes", "author": "Ben"}),
        ("guest_set_action_done", {"comment_id": COMMENT, "action_id": "act"}),
        ("guest_list_comments", {}),
        ("guest_get_review_summary", {}),
        ("guest_get_project", {}),
        ("guest_get_session_presence", {}),
        ("guest_list_clips", {}),
        ("guest_list_pending_edits", {}),
        ("guest_list_applied_edits", {}),
        ("guest_search_transcript", {"query": "hello"}),
        ("guest_render_status", {}),
        ("guest_audio_info", {}),
        ("guest_pending_preview", {"edit_id": "pending"}),
        ("guest_audition_context", {"start": 0.0, "end": 1.0, "visual": False}),
        (
            "guest_submit_document_command",
            {"type": "SplitAtTime", "payload": {"at_time": 2.0}, "client_id": "sdk"},
        ),
        ("guest_upload_media", {"filename": "a.wav", "data_base64": audio}),
        ("guest_render_preview", {}),
        ("guest_render_preview_job", {"job_id": "none"}),
        ("guest_pipeline_run", {}),
        ("guest_pipeline_status", {}),
        ("guest_pipeline_job", {"job_id": "none"}),
        ("guest_pipeline_job_cancel", {"job_id": "none"}),
        ("guest_export_start", {"formats": ["mp3"]}),
        ("guest_export_status", {}),
        ("guest_export_job", {"job_id": "none"}),
        ("guest_export_job_cancel", {"job_id": "none"}),
        ("guest_speaker_split", {"track_id": "host", "speaker_count": 2}),
        ("guest_speaker_status", {}),
        ("guest_speaker_job", {"job_id": "none"}),
        ("guest_speaker_job_cancel", {"job_id": "none"}),
        (
            "guest_speaker_move_lane_span",
            {"from_lane": "host", "to_lane": "none", "timeline_start": 0.0, "timeline_end": 1.0},
        ),
        ("guest_transcript_vocabulary_get", {}),
        (
            "guest_transcript_vocabulary_put",
            {"terms": [], "guest_names": [], "base_revision": None},
        ),
        ("guest_transcript_refine_status", {}),
        ("guest_transcript_refine_done", {}),
        ("guest_transcript_refine_waive", {"reason": "checked"}),
        ("guest_transcript_replacement_preview", {"search": "there", "replacement": "their"}),
        (
            "guest_transcript_word_timing_context",
            {"target": word, "expected_word": {"text": "Hello", "start": 0.0, "end": 0.4}},
        ),
        ("guest_transcript_export", {"formats": ["txt"], "dry_run": True}),
        ("guest_deliver_status", {}),
        ("guest_edit_impact", {}),
        ("guest_social_clips", {}),
        ("guest_get_review_approval", {}),
        ("guest_approve_review", {"reviewer_name": "Ana"}),
        ("guest_clear_review_approval", {}),
    ]


def test_the_calls_cover_every_tool() -> None:
    assert {name for name, _ in _calls("")} == set(TOOL_HANDLERS)


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ROLES)
async def test_the_sdk_accepts_every_tool_result(world, role) -> None:
    offered = {t["name"] for t in list_tool_defs(capabilities_for_role(role, with_mcp=True))}
    outcomes: dict[str, str] = {}
    async with Client(world.urls[role], read_timeout_seconds=60) as client:
        listing = (await client.list_tools()).tools
        assert {t.name for t in listing} == offered
        for tool in listing:
            assert tool.input_schema["type"] == "object", tool.name
            assert not {"oneOf", "anyOf", "allOf"} & set(tool.input_schema), tool.name
            Draft202012Validator.check_schema(tool.input_schema)
        for name, arguments in _calls(world.audio):
            try:
                result = await client.call_tool(name, arguments)
            except MCPError as exc:
                outcomes[name] = f"protocol {exc.error.code} {exc.error.message}"
                continue
            assert isinstance(result.structured_content, dict), name
            outcomes[name] = (
                f"refused {result.structured_content.get('error_code')}"
                if result.is_error
                else "ok"
            )
        listed = await client.call_tool("guest_list_comments", {})
        streamed = await client.call_tool("guest_list_comments", {}, progress_callback=_ignore)

    assert streamed.structured_content == listed.structured_content
    for name in offered:
        assert not outcomes[name].startswith("protocol"), (name, outcomes[name])
    bodies = [c["body"] for c in listed.structured_content["result"]]
    assert bodies == (["Seeded"] if role == "viewer" else ["Seeded", "Tighten"])
    for name in set(TOOL_HANDLERS) - offered:
        assert outcomes[name].startswith("protocol -32003"), (name, outcomes[name])
