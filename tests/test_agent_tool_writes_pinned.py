from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any

import pytest
from mcp.client import Client
from mcp.types import Implementation

from podcast_mcp.mcp import server as mcp_server
from podcast_mcp.models import (
    Clip,
    CombinedTranscript,
    CombinedUtterance,
    MediaAsset,
    Track,
    Transcript,
    TranscriptWord,
    load_project,
)
from podcast_mcp.models.actor import without_actor
from podcast_mcp.models.agent_policy import Verdict
from podcast_mcp.models.storage import ProjectStorage
from podcast_mcp.project.store import ProjectStore, WriteGrantKind, write_grant
from podcast_mcp.services.document_sync.actor_policy import verdict

CLAUDE = Implementation(name="claude-code", version="1")
JOURNALED_PREFIXES = ("history/", "artifacts/session", "artifacts/studio-")
GATE_JOURNAL = "artifacts/session"
PROJECT_FILE_KEY = "episode.sharecut:"
GATED_APPLY_OUTPUTS = (
    PROJECT_FILE_KEY,
    "transcripts/",
    "artifacts/peaks/",
    "artifacts/premix",
    "artifacts/tracks/",
    "artifacts/track_outputs.json",
    # The level profile of each re-rendered stem, recorded when the apply's reconcile reads it.
    "artifacts/level_profiles/stems/",
)
POLICY_OWNED_KEYS = frozenset({"edit_decisions", "document_sync", "editorial", "history", "review"})
SWEEP_SKIPPED_PREFIXES = ("open_gui", "set_session_", "seek_session", "stop_session")
TOOL_ARGS = {"storage_set_mode_tool": {"mode": "local"}}

AGENT_REFUSED_TOOLS = (
    "resolve_triage_item_tool",
    "track_add",
    "track_set_media_tool",
    "decide_grounded_copy_tool",
    "feed_set",
    "feed_unset",
    "kit_apply_tool",
    "join_label_tool",
    "storage_set_mode_tool",
    "storage_release_tool",
    "storage_collect_tool",
)

AGENT_REFUSED_AT_REQUIRED_TOOLS = (
    "cancel_export_tool",
    "record_discard_take_tool",
    "update_listen_link_tool",
)

AGENT_ONE_WAY_TOOLS = (
    "record_guests_see_notes_tool",
    "publish_review_version_tool",
)

AGENT_HELD_TOOLS = (
    "precorrect_transcript_tool",
    "transcript_refine_done_tool",
    "transcript_refine_waive_tool",
    "align_done_tool",
    "align_waive_tool",
    "set_transcript_vocabulary_tool",
    "add_glossary_entry_tool",
    "remove_glossary_entry_tool",
    "speaker_set_count_tool",
    "debleed_tracks_tool",
    "set_track_debleed_tool",
    "speaker_gate_track_tool",
    "speaker_attribute_tool",
    "speaker_move_lane_span_tool",
    "speaker_split_tool",
    "set_active_review_version_tool",
    "clear_review_approval_tool",
    "record_assign_track_tool",
    "pipeline_run",
)

AGENT_UNGATED_TOOLS = {
    **dict.fromkeys(
        (
            "render_final",
            "render_preview",
            "export_audio_tool",
            "export_transcript",
            "audio_diagnostics_tool",
            "ingest_verify_alignment_tool",
            "bounce_audio_tool",
            "transcribe_track",
            "ingest_import_folder_tool",
            "episode_create",
            "model_download",
            "pipeline_set_config_tool",
            "feed_write",
            "export_social_clips_tool",
            "export_video_tool",
            "kit_save_tool",
            "segment_save_tool",
            "record_target_tool",
            "record_land_tool",
            "storage_sync_tool",
            "storage_restore_tool",
        ),
        9,
    ),
    **dict.fromkeys(
        (
            "play_audio_tool",
            "play_transcript_query_tool",
            "play_compose_tool",
            "play_ab_tool",
            "play_pending_preview_tool",
            "play_compare_tool",
            "hear_session_suggestion_tool",
            "ingest_suggest_alignment_tool",
            "audition_context_tool",
            "play_ab_wavs_tool",
            "pipeline_analyze_tool",
            "triage_review_queue_tool",
            "speaker_enroll_tool",
        ),
        "derived",
    ),
    **dict.fromkeys(("propose_grounded_copy_tool",), "proposal"),
    **dict.fromkeys(
        (
            "create_review_share_tool",
            "create_record_room_tool",
            "revoke_record_room_tool",
            "set_review_share_paused_tool",
            "record_start_tool",
            "record_resume_tool",
            "record_room_tone_tool",
            "record_pause_tool",
            "record_stop_tool",
            "record_pre_roll_tool",
            "record_marker_tool",
        ),
        "allowed",
    ),
}

PINNED_LISTS: tuple[tuple[str, ...], ...] = (
    AGENT_REFUSED_TOOLS,
    AGENT_REFUSED_AT_REQUIRED_TOOLS,
    AGENT_ONE_WAY_TOOLS,
    AGENT_HELD_TOOLS,
    tuple(AGENT_UNGATED_TOOLS),
)
PINNED = {name for group in PINNED_LISTS for name in group}

DOCS = Path(__file__).resolve().parents[1] / "docs" / "share-tokens.md"


def _decision_text() -> str:
    text = DOCS.read_text(encoding="utf-8")
    start = text.index("### Decision: Host agent edits wait for the host")
    return text[start : text.index("### Login policy", start)]


def test_the_pinned_lists_do_not_overlap() -> None:
    assert sum(len(group) for group in PINNED_LISTS) == len(PINNED)


@pytest.mark.asyncio
async def test_every_pinned_tool_is_registered_and_named_in_the_decision() -> None:
    server = mcp_server.create_mcp_server(profile="full")
    registered = {t.name for t in server._tool_manager.list_tools()}
    assert registered >= PINNED, sorted(PINNED - registered)
    decision = _decision_text()
    missing = [name for name in sorted(PINNED) if f"`{name}`" not in decision]
    assert missing == []


def _fill(schema: dict[str, Any]) -> Any:
    if "enum" in schema:
        return schema["enum"][0]
    for key in ("anyOf", "oneOf"):
        for option in schema.get(key, ()):
            if option.get("type") != "null":
                return _fill(option)
    return {
        "string": "x",
        "integer": 1,
        "number": 1.0,
        "boolean": False,
        "array": [],
        "object": {},
    }.get(schema.get("type"), "x")


SEEDED = {"track_id": "host", "clip_id": "c1", "speaker": "Host", "left_clip_id": "c1"}


def _arg(name: str, schema: dict[str, Any]) -> Any:
    if name in SEEDED:
        return SEEDED[name]
    value = _fill(schema)
    if isinstance(value, float | int) and not isinstance(value, bool):
        return 3.0 if "end" in name else 1.0
    return value


def _flag_variants(props: dict[str, Any], base: dict[str, Any]) -> list[dict[str, Any]]:
    flags = {
        k: v
        for k, v in props.items()
        if v.get("type") == "boolean" or any(o.get("type") == "boolean" for o in v.get("anyOf", ()))
    }
    if not flags:
        return [base]
    flipped = {k: not v.get("default", False) for k, v in flags.items()}
    return [base, {**base, **flipped}, {**base, **dict.fromkeys(flags, True)}]


def _project_state(path: Path) -> dict[str, Any]:
    state = load_project(path).model_dump(mode="json")
    return {k: v for k, v in state.items() if k not in POLICY_OWNED_KEYS}


def _tree(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and ".lock" not in p.name and p.name != "episode.sharecut"
    }


def unexpected_writes(
    changed: list[str], review: str, *, allow_conditional: bool = False
) -> list[str]:
    gated = (review == "off" or allow_conditional) and any(
        c.startswith(GATE_JOURNAL) for c in changed
    )
    excused = (*JOURNALED_PREFIXES, *(GATED_APPLY_OUTPUTS if gated else ()))
    # A packed transcript object is inert until the project file references it, and a reference
    # shows up as an ``episode.sharecut:`` section change, which this same filter judges.
    return [c for c in changed if not c.startswith((*excused, "objects/"))]


CONDITIONAL_APPLY_TOOLS = frozenset({"propose_edits", "propose_social_clips_tool"})


def test_a_journaled_apply_at_off_excuses_only_what_the_apply_itself_writes() -> None:
    changed = [
        "artifacts/session/sync.db",
        "history/index.json",
        "episode.sharecut:mix",
        "transcripts/host.json",
        "artifacts/peaks/stem-host.wfpk",
        "artifacts/leak.txt",
        "raw/new.wav",
    ]
    assert unexpected_writes(changed, "off") == ["artifacts/leak.txt", "raw/new.wav"]
    assert unexpected_writes(changed, "required") == [
        "episode.sharecut:mix",
        "transcripts/host.json",
        "artifacts/peaks/stem-host.wfpk",
        "artifacts/leak.txt",
        "raw/new.wav",
    ]
    assert unexpected_writes(["episode.sharecut:mix", "artifacts/leak.txt"], "off") == [
        "episode.sharecut:mix",
        "artifacts/leak.txt",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("review", ["required", "off"])
async def test_no_unlisted_tool_writes_for_an_agent(minimal_project: Path, review: str) -> None:
    project = load_project(minimal_project)
    project.meta.agent_review = review  # type: ignore[assignment]
    project.tracks = [
        Track(id=t, label=t, media=MediaAsset(path="raw/host.wav")) for t in ("host", "guest")
    ]
    project.clips = [
        Clip(id=f"c{i}", track_id=t, source_start=0, source_end=5, timeline_start=0)
        for i, t in enumerate(("host", "guest"), 1)
    ]
    words = ["welcome", "to", "the", "show", "um", "today", "we", "talk"]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=w, start=0.5 * i, end=0.5 * i + 0.4, confidence=0.9)
                for i, w in enumerate(words)
            ],
        )
    ]
    project.storage = ProjectStorage(mode="hybrid", target="byo", byo_profile="studio")
    project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(track_id="host", speaker="Host", start=0, end=4, text=" ".join(words))
        ]
    )
    with write_grant(WriteGrantKind.DISPATCHER):
        ProjectStore(minimal_project).commit(project)
    root = minimal_project.parent
    writers: dict[str, list[str]] = {}
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            for tool in sorted((await client.list_tools()).tools, key=lambda t: t.name):
                if tool.name in PINNED or tool.name.startswith(SWEEP_SKIPPED_PREFIXES):
                    continue
                props = tool.input_schema.get("properties", {})
                names = {*tool.input_schema.get("required", []), *SEEDED.keys() & props.keys()}
                args = {k: _arg(k, props[k]) for k in names}
                args.update(TOOL_ARGS.get(tool.name, {}))
                args["project_path"] = str(minimal_project)
                for variant in _flag_variants(props, args):
                    before = _tree(root)
                    state = _project_state(minimal_project)
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(client.call_tool(tool.name, variant), 60)
                    after = _tree(root)
                    changed = sorted(
                        k for k in before.keys() | after.keys() if before.get(k) != after.get(k)
                    )
                    after_state = _project_state(minimal_project)
                    changed += [
                        f"episode.sharecut:{k}"
                        for k in state.keys() | after_state.keys()
                        if state.get(k) != after_state.get(k)
                    ]
                    writers.setdefault(tool.name, []).extend(
                        unexpected_writes(
                            changed,
                            review,
                            allow_conditional=tool.name in CONDITIONAL_APPLY_TOOLS,
                        )
                    )
    assert {k: sorted(set(v)) for k, v in writers.items() if v} == {}


RESTORED_AFTER_PLACEHOLDER_SWEEP = (
    "add_glossary_entry_tool",
    "remove_glossary_entry_tool",
    "storage_restore_tool",
)


def test_the_tools_the_placeholder_sweep_cannot_reach_are_pinned_and_in_the_decision() -> None:
    server = mcp_server.create_mcp_server(profile="full")
    registered = {t.name for t in server._tool_manager.list_tools()}
    decision = _decision_text()
    for name in RESTORED_AFTER_PLACEHOLDER_SWEEP:
        assert name in registered
        assert name in {*AGENT_HELD_TOOLS, *AGENT_UNGATED_TOOLS}
        assert f"`{name}`" in decision


def test_the_glossary_writers_are_held_at_required() -> None:
    for name, command in (
        ("add_glossary_entry_tool", "AddGlossaryEntry"),
        ("remove_glossary_entry_tool", "RemoveGlossaryEntry"),
    ):
        assert name in AGENT_HELD_TOOLS
        assert verdict("host_agent", command, agent_review="required") is Verdict.HOLD


def test_the_decision_names_the_derived_and_proposal_groups_and_why() -> None:
    decision = " ".join(_decision_text().split())
    assert "`speaker_enroll_tool` writes only a voiceprint cache" in decision
    assert "`propose_grounded_copy_tool` already writes only pending proposals" in decision
    assert AGENT_UNGATED_TOOLS["speaker_enroll_tool"] == "derived"
    assert AGENT_UNGATED_TOOLS["propose_grounded_copy_tool"] == "proposal"


async def _glossary_call(
    client: Client, project: Path, tool: str, **arguments: Any
) -> dict[str, Any]:
    reply = await client.call_tool(tool, {"project_path": str(project), **arguments})
    assert not reply.is_error
    return json.loads(reply.content[0].text)


@pytest.mark.asyncio
async def test_an_agent_glossary_add_and_remove_apply_at_off(minimal_project: Path) -> None:
    root = minimal_project.parent
    project = load_project(minimal_project)
    project.meta.agent_review = "off"
    with write_grant(WriteGrantKind.DISPATCHER):
        ProjectStore(minimal_project).commit(project)
    with without_actor():
        async with Client(mcp_server.mcp, client_info=CLAUDE) as client:
            body = await _glossary_call(
                client, minimal_project, "add_glossary_entry_tool", heard="wazoo", corrected="Wazzu"
            )
            assert body.get("already") is not True
            assert "Wazzu" in (root / "transcript_context.yaml").read_text("utf-8")
            removed = await _glossary_call(
                client,
                minimal_project,
                "remove_glossary_entry_tool",
                entry_id=body["entry"]["id"],
            )
            assert removed["removed"] is True
