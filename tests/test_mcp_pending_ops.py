"""Tests for #4463 Slice 2: DocumentSync Propose* commands, safe-by-default MCP tools, and CLI --propose."""

from __future__ import annotations

import inspect
import json
import wave
from array import array
from pathlib import Path
from typing import Any, cast

import pytest
from typer.testing import CliRunner

import host_review
from actors import guest_actor
from podcast_mcp.cli.main import app
from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.mcp.tools import document as mcp_document
from podcast_mcp.mcp.tools import edits as mcp_edits
from podcast_mcp.mcp.tools import pipeline as mcp_pipeline
from podcast_mcp.mcp.tools import timeline as mcp_timeline
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync import (
    DocumentCommand,
    DocumentCommandType,
    DocumentSyncService,
    submit_host_command_result,
)
from podcast_mcp.services.document_sync.capabilities import EDIT_COMMANDS, SUGGEST_COMMANDS
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.util.coded_error import CodedValueError

runner = CliRunner()

VIEWER = capabilities_for_role("viewer")
COMMENTER = capabilities_for_role("commenter")
EDITOR = capabilities_for_role("editor")


def _write_silence_wav(path: Path, duration_sec: float = 20.0, rate: int = 16_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(duration_sec * rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(array("h", [0] * frames).tobytes())


@pytest.fixture
def pending_project(tmp_path: Path) -> str:
    ws_dir = tmp_path / "episode"
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(ws_dir, "mcp-pending-ops")
        host_wav = ws_dir / "raw" / "host.wav"
        music_wav = ws_dir / "raw" / "music.wav"
        _write_silence_wav(host_wav, 20.0)
        _write_silence_wav(music_wav, 20.0)

        def seed(p: EpisodeProject) -> None:
            p.timeline.tracks = [
                Track(
                    id="host",
                    label="Host",
                    speaker="Host",
                    role=TrackRole.DIALOGUE,
                    media=MediaAsset(
                        path="raw/host.wav", duration_sec=20.0, sample_rate=16_000, channels=1
                    ),
                ),
                Track(
                    id="music",
                    label="Music",
                    role=TrackRole.MUSIC,
                    media=MediaAsset(
                        path="raw/music.wav", duration_sec=20.0, sample_rate=16_000, channels=1
                    ),
                ),
            ]
            p.timeline.clips = [
                Clip(
                    id="c_host",
                    track_id="host",
                    source_start=0.0,
                    source_end=20.0,
                    timeline_start=0.0,
                ),
                Clip(
                    id="c_music",
                    track_id="music",
                    source_start=0.0,
                    source_end=20.0,
                    timeline_start=0.0,
                ),
            ]
            p.timeline.duration_sec = 20.0
            p.transcripts = [
                Transcript(
                    track_id="host",
                    language="en",
                    words=[
                        TranscriptWord(text="hello", start=2.0, end=2.5, confidence=0.98),
                        TranscriptWord(text="friends", start=2.6, end=3.4, confidence=0.98),
                    ],
                    user_edited=True,
                )
            ]

        ws.mutate("before seed", "after seed", seed)
    return str(ws.path)


def test_default_mcp_tools_propose_without_mutating_and_roundtrip_approve(
    pending_project: str,
) -> None:
    chapter_reply = json.loads(
        mcp_timeline.add_chapter_tool(
            pending_project,
            4.5,
            "Interview",
            end=15.0,
            image_url="https://example.com/ch1",
        )
    )
    assert chapter_reply["pending"] is True
    assert chapter_reply["status"] == "pending_review"
    assert chapter_reply["type"] == "add_chapter"
    assert chapter_reply["operation"] == "propose_chapter"
    assert chapter_reply["chapter"]["title"] == "Interview"
    assert chapter_reply["chapter"]["time"] == 4.5
    assert chapter_reply["chapter"]["end"] == 15.0
    assert chapter_reply["chapter"]["url"] == "https://example.com/ch1"

    duck_reply = json.loads(
        mcp_pipeline.apply_ducking_tool(
            pending_project,
            track_ids=["music"],
            depth_db=-12.0,
            timing={"attack_sec": 0.2, "hold_sec": 0.3},
        )
    )
    assert duck_reply["pending"] is True
    assert duck_reply["status"] == "pending_review"
    assert duck_reply["type"] == "apply_ducking"
    assert duck_reply["operation"] == "propose_ducking"
    assert duck_reply["plan_token"]
    assert duck_reply["affected_tracks"] == ["music"]

    # Zero project mutation before approval
    mid_project = load_project(Path(pending_project))
    assert mid_project.chapters == []
    assert mid_project.mix.automation_envelopes == []

    # List pending decisions cleanly
    listed = json.loads(mcp_edits.list_edit_decisions_tool(pending_project, review_required=True))
    assert [row["id"] for row in listed] == [
        chapter_reply["decision_id"],
        duck_reply["decision_id"],
    ]
    assert [row["type"] for row in listed] == ["add_chapter", "apply_ducking"]

    # Approve both proposals
    approved = json.loads(
        host_review.approve_edits_tool(
            pending_project,
            ids=[chapter_reply["decision_id"], duck_reply["decision_id"]],
        )
    )
    assert approved["approved_count"] == 2

    after_duck = load_project(Path(pending_project))
    assert [(ch.time, ch.title, ch.image_url) for ch in after_duck.chapters] == [
        (4.5, "Interview", "https://example.com/ch1")
    ]
    duck_env = after_duck.volume_envelope_for("music")
    assert duck_env is not None and len(duck_env.points) > 0

    # Propose an envelope replacement separately without mutating until approved
    env_reply = json.loads(
        mcp_pipeline.set_envelope(
            pending_project,
            "music",
            [{"id": "p1", "time": 0.0, "value": 0.75}, {"id": "p2", "time": 10.0, "value": 0.5}],
        )
    )
    assert env_reply["pending"] is True
    assert env_reply["status"] == "pending_review"
    assert env_reply["type"] == "set_envelope"
    assert env_reply["track_id"] == "music"
    assert env_reply["count"] == 2

    # Envelope still holds ducking points, not the proposed replacement yet
    still_duck = load_project(Path(pending_project)).volume_envelope_for("music")
    assert still_duck is not None
    assert [pt.id for pt in still_duck.points] != ["p1", "p2"]

    approved_env = json.loads(
        host_review.approve_edits_tool(pending_project, ids=[env_reply["decision_id"]])
    )
    assert approved_env["approved_count"] == 1
    final_env = load_project(Path(pending_project)).volume_envelope_for("music")
    assert final_env is not None
    assert [(pt.id, pt.time, pt.value) for pt in final_env.points] == [
        ("p1", 0.0, 0.75),
        ("p2", 10.0, 0.5),
    ]


def test_default_mcp_tools_reject_cleans_pending_proposals(pending_project: str) -> None:
    ch = json.loads(mcp_timeline.add_chapter_tool(pending_project, 1.0, "Skip Me"))
    duck = json.loads(mcp_pipeline.apply_ducking_tool(pending_project, track_ids=["music"]))
    env = json.loads(
        mcp_pipeline.set_envelope(pending_project, "music", [{"time": 0.0, "value": 0.4}])
    )
    ids = [ch["decision_id"], duck["decision_id"], env["decision_id"]]
    rejected = json.loads(mcp_edits.reject_edits_tool(pending_project, ids=ids))
    assert rejected["rejected_count"] == 3

    project = load_project(Path(pending_project))
    assert project.edit_decisions == []
    assert project.chapters == []
    assert project.mix.automation_envelopes == []


def test_dry_run_and_timing_validation_and_tools_never_apply_directly(
    pending_project: str,
) -> None:
    dry = json.loads(
        mcp_pipeline.apply_ducking_tool(
            pending_project,
            track_ids=["music"],
            timing={"attack_sec": 0.15, "release_sec": 0.5},
            dry_run=True,
        )
    )
    assert dry["dry_run"] is True
    assert dry["applied"] is False
    assert dry["plan_token"]
    assert load_project(Path(pending_project)).edit_decisions == []

    proposed = json.loads(
        mcp_pipeline.apply_ducking_tool(
            pending_project,
            track_ids=["music"],
            expected_plan_token=dry["plan_token"],
            timing={"attack_sec": 0.15, "release_sec": 0.5},
        )
    )
    assert proposed["pending"] is True
    assert load_project(Path(pending_project)).volume_envelope_for("music") is None

    for tool, args in (
        (mcp_timeline.add_chapter_tool, (pending_project, 2.0, "Direct")),
        (mcp_pipeline.set_envelope, (pending_project, "music", [{"time": 0.0, "value": 0.9}])),
    ):
        assert json.loads(tool(*args))["pending"] is True
    after = load_project(Path(pending_project))
    assert after.chapters == []
    assert len(after.edit_decisions) == 3

    for tool in (
        mcp_timeline.add_chapter_tool,
        mcp_pipeline.set_envelope,
        mcp_pipeline.apply_ducking_tool,
    ):
        assert "review_required" not in inspect.signature(tool).parameters

    # Unknown timing key raises CodedValueError
    with pytest.raises(CodedValueError) as bad_key:
        mcp_pipeline.apply_ducking_tool(pending_project, timing={"bogus_sec": 1.0})
    assert bad_key.value.code == "ducking_bad_param"

    with pytest.raises(CodedValueError) as bad_type:
        mcp_pipeline.apply_ducking_tool(pending_project, timing=cast(Any, "not-a-dict"))
    assert bad_type.value.code == "ducking_bad_param"

    with pytest.raises(CodedValueError) as bad_bool:
        mcp_pipeline.apply_ducking_tool(pending_project, timing={"attack_sec": True})
    assert bad_bool.value.code == "ducking_bad_param"


def test_propose_commands_conflict_on_stale_baseline_or_missing_track(
    pending_project: str,
) -> None:
    submit_host_command_result(
        pending_project,
        "SetEnvelope",
        {
            "track_id": "music",
            "points": [{"id": "orig", "time": 0.0, "value": 0.8}],
            "expected_points": [],
        },
    )
    with pytest.raises(DocumentConflictError):
        mcp_pipeline.set_envelope(
            pending_project,
            "music",
            [{"id": "new", "time": 0.0, "value": 0.5}],
            expected_points=[{"id": "stale", "time": 0.0, "value": 0.8}],
        )
    with pytest.raises(DocumentConflictError):
        mcp_pipeline.set_envelope(
            pending_project,
            "missing-track",
            [{"id": "new", "time": 0.0, "value": 0.5}],
            expected_points=[],
        )
    with pytest.raises(DocumentConflictError):
        mcp_pipeline.apply_ducking_tool(
            pending_project,
            track_ids=["music"],
            expected_plan_token="stale-token",
        )


def test_guest_rbac_and_author_attribution_for_propose_commands(pending_project: str) -> None:
    for cmd_type in ("ProposeChapter", "ProposeDucking", "ProposeEnvelope"):
        assert cmd_type in SUGGEST_COMMANDS
        assert cmd_type not in EDIT_COMMANDS

    svc = DocumentSyncService.open(pending_project)

    cases: list[tuple[DocumentCommandType, dict[str, object]]] = [
        ("ProposeChapter", {"time": 3.0, "title": "Guest Chapter"}),
        ("ProposeDucking", {"track_ids": ["music"], "depth_db": -14.0}),
        ("ProposeEnvelope", {"track_id": "music", "points": [{"time": 0.0, "value": 0.6}]}),
    ]

    for cmd_type, payload in cases:
        with pytest.raises(PermissionError) as denied:
            svc.submit(
                DocumentCommand(
                    type=cmd_type,
                    payload=dict(payload),
                    client_id="viewer-1",
                    client_seq=None,
                    role="guest",
                ),
                actor=guest_actor(VIEWER, "viewer:bob"),
            )
        assert getattr(denied.value, "code", None) == "share_capability_required"

    for i, (cmd_type, payload) in enumerate(cases, start=1):
        reply = svc.submit(
            DocumentCommand(
                type=cmd_type,
                payload=dict(payload),
                client_id="commenter-1",
                client_seq=None,
                role="guest",
            ),
            actor=guest_actor(COMMENTER, f"guest:alice-{i}"),
        )
        assert reply["ok"] is True

    for i, (cmd_type, payload) in enumerate(cases, start=1):
        reply = svc.submit(
            DocumentCommand(
                type=cmd_type,
                payload=dict(payload),
                client_id="editor-1",
                client_seq=None,
                role="guest",
            ),
            actor=guest_actor(EDITOR, f"editor:carol-{i}"),
        )
        assert reply["ok"] is True

    project = load_project(Path(pending_project))
    assert project.chapters == []
    assert project.mix.automation_envelopes == []
    assert [d.author for d in project.edit_decisions] == [
        "share:guest:alice-1",
        "share:guest:alice-2",
        "share:guest:alice-3",
        "share:editor:carol-1",
        "share:editor:carol-2",
        "share:editor:carol-3",
    ]


def test_cli_propose_flags_and_generic_doc_submit(pending_project: str) -> None:
    # CLI direct chapter remains default
    direct_ch = runner.invoke(
        app,
        [
            "edit",
            "add-chapter",
            "--project",
            pending_project,
            "--at-time",
            "1.0",
            "--title",
            "CLI Direct",
        ],
    )
    assert direct_ch.exit_code == 0, direct_ch.output
    assert json.loads(direct_ch.output)["title"] == "CLI Direct"

    # CLI --propose chapter
    prop_ch = runner.invoke(
        app,
        [
            "edit",
            "add-chapter",
            "--project",
            pending_project,
            "--at-time",
            "6.0",
            "--title",
            "CLI Proposed",
            "--propose",
        ],
    )
    assert prop_ch.exit_code == 0, prop_ch.output
    ch_out = json.loads(prop_ch.output)
    assert ch_out["pending"] is True
    assert ch_out["type"] == "add_chapter"

    # CLI --propose duck with --timing
    prop_duck = runner.invoke(
        app,
        [
            "edit",
            "duck",
            "--project",
            pending_project,
            "--track",
            "music",
            "--timing",
            '{"attack_sec": 0.2}',
            "--propose",
        ],
    )
    assert prop_duck.exit_code == 0, prop_duck.output
    duck_out = json.loads(prop_duck.output)
    assert duck_out["pending"] is True
    assert duck_out["type"] == "apply_ducking"

    # --dry-run and --propose together refused cleanly
    both = runner.invoke(
        app,
        ["edit", "duck", "--project", pending_project, "--dry-run", "--propose"],
    )
    assert both.exit_code != 0

    # Generic CLI podcast doc submit ProposeChapter / ProposeDucking / ProposeEnvelope
    for cmd_type, body in (
        ("ProposeChapter", {"time": 8.0, "title": "Doc Submit"}),
        ("ProposeDucking", {"track_ids": ["music"], "depth_db": -10.0}),
        ("ProposeEnvelope", {"track_id": "music", "points": [{"time": 0.0, "value": 0.5}]}),
    ):
        res = runner.invoke(
            app,
            [
                "doc",
                "submit",
                cmd_type,
                "--project",
                pending_project,
                "--payload",
                json.dumps(body),
            ],
        )
        assert res.exit_code == 0, res.output
        parsed = json.loads(res.output)
        assert parsed["ok"] is True
        assert parsed["type"] == cmd_type
        assert parsed["result"]["pending"] is True

    # Ensure mcp_server re-exports still match
    assert mcp_server.add_chapter_tool is mcp_timeline.add_chapter_tool
    assert mcp_server.apply_ducking_tool is mcp_pipeline.apply_ducking_tool
    assert mcp_server.set_envelope is mcp_pipeline.set_envelope
    assert (
        json.loads(mcp_document.document_command_schema_tool("ProposeChapter"))["type"]
        == "ProposeChapter"
    )
