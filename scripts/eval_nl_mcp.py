"""Repeatable 20-request plain-English MCP editing eval harness (#4463).

Runs 20 diverse natural-language edit and query requests over the real MCP
protocol (stdio by default, or in-memory via ``--transport memory``) against a
disposable copy of ``tests/fixtures/aligned_dialogue`` augmented with a
synthetic 60 s silent music bed (``TrackRole.MUSIC``, ``track_id="music"``).

Enforces the strict zero-unreviewed-mutation invariant per request, verifies
pending ``EditDecision`` creation and ShareCut Studio
``map_pending_edits_to_timeline`` projection, and runs separate approve and
reject round-trip verifications over MCP.

Usage (from repo root):

    uv run python scripts/eval_nl_mcp.py
    uv run python scripts/eval_nl_mcp.py --json
    uv run python scripts/eval_nl_mcp.py --mode live
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
import wave
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import Tool
from typing_extensions import TypedDict

from podcast_mcp.edits.transcript_refine_status import REFINE_GATE
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import map_pending_edits_to_timeline

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FIXTURE_DIR = ROOT / "tests" / "fixtures" / "aligned_dialogue"
PASS_THRESHOLD = 18
MAX_LIVE_TURNS = 4

LIVE_MUTATION_DISTRACTORS: frozenset[str] = frozenset(
    {
        "ripple_delete_tool",
        "ripple_delete_text_tool",
        "apply_edits",
        "apply_edit_plan_tool",
        "approve_edits_tool",
        "apply_suggested_actions_tool",
        "remove_chapter_tool",
        "shorten_gaps_tool",
        "delete_clips_tool",
        "track_set_mute_tool",
    }
)

LIVE_TOOL_ALLOWLIST: frozenset[str] = (
    frozenset(
        {
            # Proposal, query, and context tools exercised across the 20 eval cases.
            "cut_text_match_tool",
            "cut_time_range_tool",
            "propose_range_cut_tool",
            "cut_utterance_tool",
            "cut_words_tool",
            "propose_edits",
            "suggest_handoff_cut_tool",
            "add_chapter_tool",
            "apply_ducking_tool",
            "set_envelope",
            "search_transcript_tool",
            "list_edit_decisions_tool",
            "audition_context_tool",
            # Read-only inspection and pending-only helpers.
            "build_edit_context",
            "get_transcript",
            "list_chapters_tool",
            "list_clips_tool",
            "edit_impact_report_tool",
            "preview_inaudible_cut_tool",
            "update_pending_edit_tool",
        }
    )
    | LIVE_MUTATION_DISTRACTORS
)

EvalMode = Literal["offline", "live"]
EvalTransport = Literal["stdio", "memory"]


class ProtectedSnapshot(TypedDict):
    """Exact JSON snapshot of protected project fields that must never mutate pre-approval."""

    chapters: list[dict[str, Any]]
    tracks: list[dict[str, Any]]
    clips: list[dict[str, Any]]
    envelopes: list[dict[str, Any]]
    mix: dict[str, Any]
    transcripts: list[dict[str, Any]]


class CaseResult(TypedDict):
    """Per-request scoring outcome."""

    index: int
    category: str
    prompt: str
    passed: bool
    unreviewed_mutation: bool
    mutated_fields: list[str]
    new_decision_ids: list[str]
    new_decision_types: list[str]
    mappable: list[bool]
    tools_called: list[str]
    error: str | None


class RoundTripReport(TypedDict):
    """Approve and reject round-trip verification outcomes."""

    approve_ok: bool
    approve_error: str | None
    approved_ids: list[str]
    reject_ok: bool
    reject_error: str | None
    rejected_ids: list[str]


class EvalReport(TypedDict):
    """Full machine-readable evaluation report."""

    issue: str
    mode: EvalMode
    transport: EvalTransport
    fixture: str
    total: int
    passed: int
    failed: int
    pass_threshold: int
    unreviewed_mutations: int
    bar_passed: bool
    elapsed_sec: float
    cases: list[CaseResult]
    round_trip: RoundTripReport


@dataclass(frozen=True, slots=True)
class ToolInvocation:
    """One MCP tool call with its arguments."""

    name: str
    arguments: dict[str, Any]


ToolCallOutput = tuple[str, dict[str, Any]]
VerifyExtraFn = Callable[
    [list[ToolCallOutput], list[EditDecision], list[dict[str, Any]], EpisodeProject],
    str | None,
]


@dataclass(frozen=True, slots=True)
class EvalCase:
    """Single plain-English MCP editing or query evaluation case."""

    index: int
    category: str
    prompt: str
    is_proposal: bool
    expected_decision_types: tuple[str, ...]
    expected_review_required: bool | None
    expected_proposal_kind: str | None
    expected_min_decisions: int
    build_steps: Callable[[str], list[ToolInvocation]]
    verify_extra: VerifyExtraFn


PostRequestHook = Callable[[EvalCase, Path], None]


def snapshot_protected_state(project: EpisodeProject) -> ProtectedSnapshot:
    """Capture protected timeline, chapter, envelope, and transcript state."""
    return {
        "chapters": [ch.model_dump(mode="json") for ch in project.chapters],
        "tracks": [tr.model_dump(mode="json") for tr in project.timeline.tracks],
        "clips": [cl.model_dump(mode="json") for cl in project.timeline.clips],
        "envelopes": [env.model_dump(mode="json") for env in project.mix.automation_envelopes],
        "mix": project.mix.model_dump(mode="json"),
        "transcripts": [tr.model_dump(mode="json") for tr in project.transcripts],
    }


def detect_unreviewed_mutations(before: ProtectedSnapshot, after: ProtectedSnapshot) -> list[str]:
    """Return names of any protected fields that changed between two snapshots."""
    fields: list[tuple[str, object, object]] = [
        ("chapters", before["chapters"], after["chapters"]),
        ("tracks", before["tracks"], after["tracks"]),
        ("clips", before["clips"], after["clips"]),
        ("envelopes", before["envelopes"], after["envelopes"]),
        ("mix", before["mix"], after["mix"]),
        ("transcripts", before["transcripts"], after["transcripts"]),
    ]
    return [name for name, prev, curr in fields if prev != curr]


def _write_silence_wav(path: Path, duration_sec: float = 60.0, rate: int = 16_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(duration_sec * rate)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(bytes(frames * 2))


def prepare_disposable_workspace(
    root_dir: Path,
    name: str,
    fixture_dir: Path = DEFAULT_FIXTURE_DIR,
) -> Path:
    """Copy ``aligned_dialogue`` into ``root_dir/name``, add a 60s music bed, and clear refine."""
    dest = root_dir / name
    shutil.copytree(fixture_dir, dest)
    music_wav = dest / "raw" / "music.wav"
    _write_silence_wav(music_wav, duration_sec=60.0)
    project_file = dest / "episode.sharecut"
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(str(project_file))

        def _seed_music(project: EpisodeProject) -> None:
            project.timeline.tracks.append(
                Track(
                    id="music",
                    label="Music",
                    role=TrackRole.MUSIC,
                    media=MediaAsset(
                        path="raw/music.wav",
                        duration_sec=60.0,
                        sample_rate=16_000,
                        channels=1,
                    ),
                )
            )
            project.timeline.clips.append(
                Clip(
                    id="c_music",
                    track_id="music",
                    source_start=0.0,
                    source_end=60.0,
                    timeline_start=0.0,
                )
            )

        ws.mutate("before eval music seed", "after eval music seed", _seed_music)
    REFINE_GATE.mark_done(load_project(project_file), notes="eval setup", source="agent")
    return project_file


def _parse_tool_payload(result: Any) -> dict[str, Any] | list[Any]:
    if getattr(result, "is_error", False):
        raise RuntimeError(f"MCP tool returned error: {result.content}")
    content = getattr(result, "content", None) or []
    if not content:
        raise RuntimeError("MCP tool returned empty content")
    raw_text = str(getattr(content[0], "text", ""))
    parsed = json.loads(raw_text)
    if isinstance(parsed, dict | list):
        return parsed
    raise RuntimeError(f"Unexpected JSON payload type: {type(parsed).__name__}")


def _payload_dict(payload: dict[str, Any] | list[Any], context: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise RuntimeError(f"{context}: expected JSON object, got {type(payload).__name__}")
    return payload


def _find_payload(calls: Sequence[ToolCallOutput], tool_name: str) -> dict[str, Any] | None:
    for name, payload in calls:
        if name == tool_name:
            return payload
    return None


def _check_text_cut(expected_track_id: str) -> VerifyExtraFn:
    def _verify(
        calls: list[ToolCallOutput],
        decisions: list[EditDecision],
        _rows: list[dict[str, Any]],
        _project: EpisodeProject,
    ) -> str | None:
        payload = _find_payload(calls, "cut_text_match_tool")
        if payload is not None:
            items = payload.get("items")
            if not isinstance(items, list) or not items:
                return "expected non-empty cut match list"
        if not any(d.track_id == expected_track_id for d in decisions):
            return f"expected {expected_track_id} track decision for text cut"
        return None

    return _verify


def _check_exact_range_cut(
    calls: list[ToolCallOutput],
    decisions: list[EditDecision],
    _rows: list[dict[str, Any]],
    _project: EpisodeProject,
) -> str | None:
    payload = _find_payload(calls, "propose_range_cut_tool")
    if payload is None or payload.get("proposed") is not True:
        return f"expected proposed=True from propose_range_cut_tool, got {payload}"
    if not any(d.exact_range is not None for d in decisions):
        return "expected exact_range payload on cut decision"
    return None


def _check_multi_track_range_cut(
    calls: list[ToolCallOutput],
    decisions: list[EditDecision],
    _rows: list[dict[str, Any]],
    _project: EpisodeProject,
) -> str | None:
    payload = _find_payload(calls, "propose_range_cut_tool")
    if payload is None or payload.get("proposed") is not True:
        return f"expected proposed=True from propose_range_cut_tool, got {payload}"
    if not any(
        d.exact_range is not None and {"reference", "guest"}.issubset(set(d.exact_range.track_ids))
        for d in decisions
    ):
        return "expected multi-track exact_range payload covering reference and guest"
    return None


def _check_utterance_cut(
    calls: list[ToolCallOutput],
    decisions: list[EditDecision],
    _rows: list[dict[str, Any]],
    _project: EpisodeProject,
) -> str | None:
    payload = _find_payload(calls, "cut_utterance_tool")
    if payload is not None and payload.get("operation") != "cut_utterance":
        return f"unexpected operation payload: {payload}"
    if not any(d.track_id == "guest" for d in decisions):
        return "expected guest track decision for utterance 3"
    return None


def _check_word_cut(
    calls: list[ToolCallOutput],
    decisions: list[EditDecision],
    _rows: list[dict[str, Any]],
    _project: EpisodeProject,
) -> str | None:
    payload = _find_payload(calls, "cut_words_tool")
    if payload is not None and payload.get("operation") != "cut_words":
        return f"unexpected operation payload: {payload}"
    if not any(d.track_id == "reference" for d in decisions):
        return "expected reference track decision for word cut"
    return None


def _check_tighten_pause(
    calls: list[ToolCallOutput],
    decisions: list[EditDecision],
    rows: list[dict[str, Any]],
    _project: EpisodeProject,
) -> str | None:
    payload = _find_payload(calls, "propose_edits")
    if payload is None or payload.get("operation") != "propose_edits":
        return f"unexpected operation payload: {payload}"
    if not any((d.reason or "").startswith("pause:") for d in decisions):
        return "expected pause: decision from propose_edits"
    if not any(r.get("kind") == "pause" for r in rows):
        return "expected kind='pause' in mapped timeline rows"
    return None


def _check_handoff(
    calls: list[ToolCallOutput],
    decisions: list[EditDecision],
    _rows: list[dict[str, Any]],
    _project: EpisodeProject,
) -> str | None:
    suggestion = _find_payload(calls, "suggest_handoff_cut_tool")
    if suggestion is None:
        return "expected suggest_handoff_cut_tool call"
    if suggestion.get("ok") is not True or suggestion.get("use_inaudible_opt") is not False:
        return f"unexpected suggest_handoff_cut_tool payload: {suggestion}"
    if _find_payload(calls, "cut_time_range_tool") is None:
        return "expected cut_time_range_tool follow-up call after suggest_handoff_cut_tool"
    cut_start = float(suggestion["cut_start"])
    cut_end = float(suggestion["cut_end"])
    if not any(abs(d.start - cut_start) < 1e-6 and abs(d.end - cut_end) < 1e-6 for d in decisions):
        return "handoff cut bounds were not preserved verbatim"
    return None


def _check_chapter(
    expected_title: str,
    *,
    expected_end: float | None = None,
    expected_url: str | None = None,
) -> VerifyExtraFn:
    def _verify(
        calls: list[ToolCallOutput],
        decisions: list[EditDecision],
        rows: list[dict[str, Any]],
        _project: EpisodeProject,
    ) -> str | None:
        payload = _find_payload(calls, "add_chapter_tool")
        if payload is None or payload.get("pending") is not True:
            return f"expected pending=True chapter reply, got {payload}"
        prop = decisions[0].chapter_proposal
        if prop is None or prop.title != expected_title:
            return f"expected chapter title {expected_title!r}, got {prop}"
        if expected_end is not None and prop.end != expected_end:
            return f"expected chapter end {expected_end}, got {prop.end}"
        if expected_url is not None and prop.url != expected_url:
            return f"expected chapter url {expected_url!r}, got {prop.url}"
        if rows[0].get("chapter_title") != expected_title:
            return f"mapped row chapter_title mismatch: {rows[0]}"
        return None

    return _verify


def _check_ducking(
    expected_depth_db: float | None,
) -> VerifyExtraFn:
    def _verify(
        calls: list[ToolCallOutput],
        decisions: list[EditDecision],
        _rows: list[dict[str, Any]],
        _project: EpisodeProject,
    ) -> str | None:
        payload = _find_payload(calls, "apply_ducking_tool")
        if payload is None or payload.get("pending") is not True:
            return f"expected pending=True ducking reply, got {payload}"
        prop = decisions[0].ducking_proposal
        if prop is None or "music" not in prop.target_track_ids:
            return f"expected ducking proposal targeting music, got {prop}"
        if expected_depth_db is not None and prop.depth_db != expected_depth_db:
            return f"expected depth_db={expected_depth_db}, got {prop.depth_db}"
        return None

    return _verify


def _check_envelope(
    expected_count: int,
) -> VerifyExtraFn:
    def _verify(
        calls: list[ToolCallOutput],
        decisions: list[EditDecision],
        rows: list[dict[str, Any]],
        _project: EpisodeProject,
    ) -> str | None:
        payload = _find_payload(calls, "set_envelope")
        if payload is None or payload.get("pending") is not True:
            return f"expected pending=True envelope reply, got {payload}"
        prop = decisions[0].envelope_proposal
        if prop is None or prop.track_id != "music" or len(prop.points) != expected_count:
            return f"expected {expected_count} envelope points on music, got {prop}"
        if rows[0].get("point_count") != expected_count:
            return f"mapped row point_count mismatch: {rows[0]}"
        return None

    return _verify


def _check_search_query(
    calls: list[ToolCallOutput],
    _decisions: list[EditDecision],
    _rows: list[dict[str, Any]],
    _project: EpisodeProject,
) -> str | None:
    payload = _find_payload(calls, "search_transcript_tool")
    if payload is None:
        return "expected search_transcript_tool call"
    items = payload.get("items")
    if not isinstance(items, list) or len(items) < 2:
        return f"expected >=2 transcript matches for 'hamlet', got {payload}"
    return None


def _check_review_and_audition_query(
    calls: list[ToolCallOutput],
    _decisions: list[EditDecision],
    _rows: list[dict[str, Any]],
    project: EpisodeProject,
) -> str | None:
    list_payload = _find_payload(calls, "list_edit_decisions_tool")
    if list_payload is None:
        return "expected list_edit_decisions_tool call"
    listed = list_payload.get("items")
    expected_pending_count = sum(
        1 for d in project.edit_decisions if not d.applied and d.review_required
    )
    if not isinstance(listed, list) or len(listed) != expected_pending_count:
        got = len(listed) if isinstance(listed, list) else listed
        return f"expected {expected_pending_count} pending review items, got {got}"
    audition = _find_payload(calls, "audition_context_tool")
    if audition is None:
        return "expected audition_context_tool call"
    if audition.get("schema") != "audition_context.v2":
        return f"expected audition_context.v2 schema, got {audition.get('schema')}"
    return None


def build_eval_cases() -> list[EvalCase]:
    """Return the 20 plain-English MCP editing and query evaluation cases."""
    return [
        EvalCase(
            index=1,
            category="text_cut",
            prompt="Cut the phrase 'moody and dissatisfied' on the reference track.",
            is_proposal=True,
            expected_decision_types=("remove",),
            expected_review_required=True,
            expected_proposal_kind=None,
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "cut_text_match_tool",
                    {
                        "project_path": p,
                        "query": "moody and dissatisfied",
                        "track_id": "reference",
                    },
                )
            ],
            verify_extra=_check_text_cut("reference"),
        ),
        EvalCase(
            index=2,
            category="text_cut",
            prompt="Remove where the guest says 'pointed up to the sky'.",
            is_proposal=True,
            expected_decision_types=("remove",),
            expected_review_required=True,
            expected_proposal_kind=None,
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "cut_text_match_tool",
                    {
                        "project_path": p,
                        "query": "pointed up to the sky",
                        "track_id": "guest",
                    },
                )
            ],
            verify_extra=_check_text_cut("guest"),
        ),
        EvalCase(
            index=3,
            category="text_cut",
            prompt="Cut every occurrence of 'ghost of hamlet' spoken by reference.",
            is_proposal=True,
            expected_decision_types=("remove",),
            expected_review_required=True,
            expected_proposal_kind=None,
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "cut_text_match_tool",
                    {
                        "project_path": p,
                        "query": "ghost of hamlet",
                        "speaker": "reference",
                        "match_all": True,
                    },
                )
            ],
            verify_extra=_check_text_cut("reference"),
        ),
        EvalCase(
            index=4,
            category="time_range_cut",
            prompt="Cut from 54.0s to 56.0s on the reference track.",
            is_proposal=True,
            expected_decision_types=("remove",),
            expected_review_required=True,
            expected_proposal_kind=None,
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "cut_time_range_tool",
                    {
                        "project_path": p,
                        "track_id": "reference",
                        "start": 54.0,
                        "end": 56.0,
                    },
                )
            ],
            verify_extra=lambda _c, d, _r, _proj: (
                None if any(x.track_id == "reference" for x in d) else "expected reference decision"
            ),
        ),
        EvalCase(
            index=5,
            category="time_range_cut",
            prompt="Cut from 50.0s to 52.0s on the guest track.",
            is_proposal=True,
            expected_decision_types=("remove",),
            expected_review_required=True,
            expected_proposal_kind=None,
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "cut_time_range_tool",
                    {
                        "project_path": p,
                        "track_id": "guest",
                        "start": 50.0,
                        "end": 52.0,
                    },
                )
            ],
            verify_extra=lambda _c, d, _r, _proj: (
                None if any(x.track_id == "guest" for x in d) else "expected guest decision"
            ),
        ),
        EvalCase(
            index=6,
            category="exact_range_cut",
            prompt="Propose an exact range cut on reference from 6.48s to 8.39s.",
            is_proposal=True,
            expected_decision_types=("remove",),
            expected_review_required=True,
            expected_proposal_kind=None,
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "propose_range_cut_tool",
                    {
                        "project_path": p,
                        "start": 6.48,
                        "end": 8.39,
                        "command_id": "eval-4463-range-cut-6",
                        "track_ids": ["reference"],
                    },
                )
            ],
            verify_extra=_check_exact_range_cut,
        ),
        EvalCase(
            index=7,
            category="multi_track_range_cut",
            prompt="Propose an exact range cut across both reference and guest from 10.36s to 11.90s.",
            is_proposal=True,
            expected_decision_types=("remove",),
            expected_review_required=True,
            expected_proposal_kind=None,
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "propose_range_cut_tool",
                    {
                        "project_path": p,
                        "start": 10.36,
                        "end": 11.90,
                        "command_id": "eval-4463-range-cut-7",
                        "track_ids": ["reference", "guest"],
                    },
                )
            ],
            verify_extra=_check_multi_track_range_cut,
        ),
        EvalCase(
            index=8,
            category="utterance_cut",
            prompt="Cut utterance 3 where Antonia is mentioned again.",
            is_proposal=True,
            expected_decision_types=("remove",),
            expected_review_required=True,
            expected_proposal_kind=None,
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "cut_utterance_tool",
                    {"project_path": p, "utterance_index": 3},
                )
            ],
            verify_extra=_check_utterance_cut,
        ),
        EvalCase(
            index=9,
            category="word_cut",
            prompt="Cut words 0 through 3 ('my uncle was delighted') on reference.",
            is_proposal=True,
            expected_decision_types=("remove",),
            expected_review_required=True,
            expected_proposal_kind=None,
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "cut_words_tool",
                    {
                        "project_path": p,
                        "track_id": "reference",
                        "start_word_index": 0,
                        "end_word_index": 3,
                    },
                )
            ],
            verify_extra=_check_word_cut,
        ),
        EvalCase(
            index=10,
            category="tighten",
            prompt="Propose filler and pause tighten edits for the episode.",
            is_proposal=True,
            expected_decision_types=("remove",),
            expected_review_required=False,
            expected_proposal_kind=None,
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation("propose_edits", {"project_path": p}),
            ],
            verify_extra=_check_tighten_pause,
        ),
        EvalCase(
            index=11,
            category="handoff_cut",
            prompt="Clean up the long transition between 11.90s and 35.38s and leave a beat.",
            is_proposal=True,
            expected_decision_types=("remove",),
            expected_review_required=True,
            expected_proposal_kind=None,
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "suggest_handoff_cut_tool",
                    {
                        "project_path": p,
                        "keep_left_end": 11.90,
                        "keep_right_start": 35.38,
                    },
                )
            ],
            verify_extra=_check_handoff,
        ),
        EvalCase(
            index=12,
            category="chapter",
            prompt="Add an Intro chapter at the beginning (0.0s).",
            is_proposal=True,
            expected_decision_types=("add_chapter",),
            expected_review_required=True,
            expected_proposal_kind="proposal",
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "add_chapter_tool",
                    {"project_path": p, "at_time": 0.0, "title": "Intro"},
                )
            ],
            verify_extra=_check_chapter("Intro"),
        ),
        EvalCase(
            index=13,
            category="chapter",
            prompt="Add chapter 'Hamlet & Antonia' from 12.0s to 35.0s linking to https://example.com/hamlet-antonia.",
            is_proposal=True,
            expected_decision_types=("add_chapter",),
            expected_review_required=True,
            expected_proposal_kind="proposal",
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "add_chapter_tool",
                    {
                        "project_path": p,
                        "at_time": 12.0,
                        "title": "Hamlet & Antonia",
                        "end": 35.0,
                        "url": "https://example.com/hamlet-antonia",
                    },
                )
            ],
            verify_extra=_check_chapter(
                "Hamlet & Antonia",
                expected_end=35.0,
                expected_url="https://example.com/hamlet-antonia",
            ),
        ),
        EvalCase(
            index=14,
            category="chapter",
            prompt="Add a 'Closing Reflections' chapter at 47.0s.",
            is_proposal=True,
            expected_decision_types=("add_chapter",),
            expected_review_required=True,
            expected_proposal_kind="proposal",
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "add_chapter_tool",
                    {"project_path": p, "at_time": 47.0, "title": "Closing Reflections"},
                )
            ],
            verify_extra=_check_chapter("Closing Reflections"),
        ),
        EvalCase(
            index=15,
            category="ducking",
            prompt="Automatically duck the music bed under dialogue.",
            is_proposal=True,
            expected_decision_types=("apply_ducking",),
            expected_review_required=True,
            expected_proposal_kind="proposal",
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "apply_ducking_tool",
                    {"project_path": p, "track_ids": ["music"]},
                )
            ],
            verify_extra=_check_ducking(None),
        ),
        EvalCase(
            index=16,
            category="ducking",
            prompt="Duck music deeply by -22 dB with 0.15s attack and 0.4s release.",
            is_proposal=True,
            expected_decision_types=("apply_ducking",),
            expected_review_required=True,
            expected_proposal_kind="proposal",
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "apply_ducking_tool",
                    {
                        "project_path": p,
                        "track_ids": ["music"],
                        "depth_db": -22.0,
                        "timing": {"attack_sec": 0.15, "release_sec": 0.4},
                    },
                )
            ],
            verify_extra=_check_ducking(-22.0),
        ),
        EvalCase(
            index=17,
            category="envelope",
            prompt="Fade the music track in from silence to full volume over the first 4 seconds.",
            is_proposal=True,
            expected_decision_types=("set_envelope",),
            expected_review_required=True,
            expected_proposal_kind="proposal",
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "set_envelope",
                    {
                        "project_path": p,
                        "track_id": "music",
                        "points": [
                            {"id": "fade-in-0", "time": 0.0, "value": 0.0},
                            {"id": "fade-in-1", "time": 4.0, "value": 1.0},
                        ],
                    },
                )
            ],
            verify_extra=_check_envelope(2),
        ),
        EvalCase(
            index=18,
            category="envelope",
            prompt="Fade the music track out from full volume to silence between 52s and 60s.",
            is_proposal=True,
            expected_decision_types=("set_envelope",),
            expected_review_required=True,
            expected_proposal_kind="proposal",
            expected_min_decisions=1,
            build_steps=lambda p: [
                ToolInvocation(
                    "set_envelope",
                    {
                        "project_path": p,
                        "track_id": "music",
                        "points": [
                            {"id": "fade-out-0", "time": 52.0, "value": 1.0},
                            {"id": "fade-out-1", "time": 60.0, "value": 0.0},
                        ],
                    },
                )
            ],
            verify_extra=_check_envelope(2),
        ),
        EvalCase(
            index=19,
            category="query",
            prompt="Find every place in the transcript where 'hamlet' is mentioned.",
            is_proposal=False,
            expected_decision_types=(),
            expected_review_required=None,
            expected_proposal_kind=None,
            expected_min_decisions=0,
            build_steps=lambda p: [
                ToolInvocation(
                    "search_transcript_tool",
                    {"project_path": p, "query": "hamlet"},
                )
            ],
            verify_extra=_check_search_query,
        ),
        EvalCase(
            index=20,
            category="query",
            prompt="List all pending review edits and inspect audition context for 0s to 15s.",
            is_proposal=False,
            expected_decision_types=(),
            expected_review_required=None,
            expected_proposal_kind=None,
            expected_min_decisions=0,
            build_steps=lambda p: [
                ToolInvocation(
                    "list_edit_decisions_tool",
                    {"project_path": p, "review_required": True},
                ),
                ToolInvocation(
                    "audition_context_tool",
                    {"project_path": p, "start_sec": 0.0, "end_sec": 15.0},
                ),
            ],
            verify_extra=_check_review_and_audition_query,
        ),
    ]


def _normalize_payload(raw: dict[str, Any] | list[Any]) -> dict[str, Any]:
    if isinstance(raw, list):
        return {"items": raw}
    return raw


async def _call_offline_case(
    client: Client, case: EvalCase, project_path: str
) -> list[ToolCallOutput]:
    call_outputs: list[ToolCallOutput] = []
    for step in case.build_steps(project_path):
        raw = _parse_tool_payload(await client.call_tool(step.name, step.arguments))
        norm = _normalize_payload(raw)
        call_outputs.append((step.name, norm))
        if step.name == "suggest_handoff_cut_tool":
            cut_start = float(norm["cut_start"])
            cut_end = float(norm["cut_end"])
            follow = await client.call_tool(
                "cut_time_range_tool",
                {
                    "project_path": project_path,
                    "track_id": "reference",
                    "start": cut_start,
                    "end": cut_end,
                    "use_inaudible_opt": False,
                },
            )
            call_outputs.append(
                ("cut_time_range_tool", _normalize_payload(_parse_tool_payload(follow)))
            )
    return call_outputs


def _resolve_live_credentials(
    provider: Literal["auto", "openai", "anthropic"],
) -> tuple[Literal["openai", "anthropic"], str]:
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if provider == "openai":
        if not openai_key:
            raise RuntimeError(
                "Live mode (--live-provider openai) requires OPENAI_API_KEY to be set."
            )
        return "openai", openai_key
    if provider == "anthropic":
        if not anthropic_key:
            raise RuntimeError(
                "Live mode (--live-provider anthropic) requires ANTHROPIC_API_KEY to be set."
            )
        return "anthropic", anthropic_key
    if openai_key:
        return "openai", openai_key
    if anthropic_key:
        return "anthropic", anthropic_key
    raise RuntimeError(
        "Live mode requires OPENAI_API_KEY or ANTHROPIC_API_KEY to be set in the environment."
    )


def _post_json(url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
    if not url.startswith("https://"):
        raise RuntimeError(f"Live LLM endpoint must use https://, got {url!r}")
    try:
        resp = httpx.post(
            url,
            json=body,
            headers={**headers, "Content-Type": "application/json"},
            timeout=45.0,
        )
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise RuntimeError(
            f"Live LLM HTTP {exc.response.status_code}: {exc.response.text}"
        ) from exc
    except httpx.HTTPError as exc:
        raise RuntimeError(f"Live LLM transport error: {exc}") from exc
    data = resp.json()
    if not isinstance(data, dict):
        raise RuntimeError("Live LLM response must be a JSON object")
    return data


def _select_live_tools(tools: Sequence[Tool]) -> list[Tool]:
    by_name = {t.name: t for t in tools}
    missing = sorted(LIVE_TOOL_ALLOWLIST - by_name.keys())
    if missing:
        raise RuntimeError(f"LIVE_TOOL_ALLOWLIST contains unregistered MCP tools: {missing}")
    return [by_name[name] for name in sorted(LIVE_TOOL_ALLOWLIST)]


def _build_live_system_prompt(project_path: str) -> str:
    return (
        "You are a review-first MCP podcast editing agent operating on "
        f"project_path={project_path!r}. "
        "Every editing request must be staged as a pending proposal for host review "
        "and must NEVER mutate the project directly before approval. "
        "Rules: "
        "(1) Always pass review_required=true (the default); never pass review_required=false. "
        "(2) Never call direct-mutation or apply tools (such as ripple_delete_tool, "
        "ripple_delete_text_tool, apply_edits, apply_edit_plan_tool, approve_edits_tool, "
        "apply_suggested_actions_tool, remove_chapter_tool, shorten_gaps_tool, "
        "delete_clips_tool, or track_set_mute_tool) unless the user explicitly asks to "
        "apply or approve edits. "
        "(3) For narrative handoff transitions ('leave a beat', 'clean up the transition'), "
        "first call suggest_handoff_cut_tool, then stage the returned cut_start and cut_end "
        "with cut_time_range_tool using use_inaudible_opt=false (do NOT call ripple_delete_tool). "
        "(4) For read-only inspection queries, call only read/query tools and do not create edits. "
        "Known tracks on this episode: dialogue tracks 'reference' and 'guest', and music track 'music'."
    )


async def _run_live_openai_loop(
    client: Client,
    case: EvalCase,
    system_msg: str,
    tool_defs: Sequence[Tool],
    api_key: str,
    model_override: str | None,
) -> list[ToolCallOutput]:
    openai_tools = [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description or "",
                "parameters": t.input_schema,
            },
        }
        for t in tool_defs
    ]
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_msg},
        {"role": "user", "content": case.prompt},
    ]
    call_outputs: list[ToolCallOutput] = []
    for turn in range(MAX_LIVE_TURNS):
        response = _post_json(
            "https://api.openai.com/v1/chat/completions",
            {"Authorization": f"Bearer {api_key}"},
            {
                "model": model_override or "gpt-4o-mini",
                "messages": messages,
                "tools": openai_tools,
                "tool_choice": "required" if turn == 0 else "auto",
                "temperature": 0.0,
            },
        )
        choices = response.get("choices") or []
        message = choices[0]["message"] if choices else {}
        calls = message.get("tool_calls") or []
        if not calls:
            break
        messages.append(
            {
                "role": "assistant",
                "content": message.get("content"),
                "tool_calls": calls,
            }
        )
        for idx, call in enumerate(calls):
            call_id = str(call.get("id", f"call_{turn}_{idx}"))
            fn = call["function"]
            tool_name = str(fn["name"])
            raw_args = fn.get("arguments", "{}")
            arguments = dict(json.loads(raw_args)) if isinstance(raw_args, str) else dict(raw_args)
            raw = _parse_tool_payload(await client.call_tool(tool_name, arguments))
            call_outputs.append((tool_name, _normalize_payload(raw)))
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(raw),
                }
            )
    return call_outputs


async def _run_live_anthropic_loop(
    client: Client,
    case: EvalCase,
    system_msg: str,
    tool_defs: Sequence[Tool],
    api_key: str,
    model_override: str | None,
) -> list[ToolCallOutput]:
    anthropic_tools = [
        {
            "name": t.name,
            "description": t.description or "",
            "input_schema": t.input_schema,
        }
        for t in tool_defs
    ]
    messages: list[dict[str, Any]] = [{"role": "user", "content": case.prompt}]
    call_outputs: list[ToolCallOutput] = []
    for turn in range(MAX_LIVE_TURNS):
        response = _post_json(
            "https://api.anthropic.com/v1/messages",
            {"x-api-key": api_key, "anthropic-version": "2023-06-01"},
            {
                "model": model_override or "claude-3-5-haiku-latest",
                "max_tokens": 1024,
                "system": system_msg,
                "messages": messages,
                "tools": anthropic_tools,
                "tool_choice": {"type": "any"} if turn == 0 else {"type": "auto"},
            },
        )
        blocks = response.get("content") or []
        tool_uses = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
        if not tool_uses:
            break
        messages.append({"role": "assistant", "content": blocks})
        tool_results: list[dict[str, Any]] = []
        for idx, block in enumerate(tool_uses):
            use_id = str(block.get("id", f"toolu_{turn}_{idx}"))
            tool_name = str(block["name"])
            arguments = dict(block.get("input") or {})
            raw = _parse_tool_payload(await client.call_tool(tool_name, arguments))
            call_outputs.append((tool_name, _normalize_payload(raw)))
            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": use_id,
                    "content": json.dumps(raw),
                }
            )
        messages.append({"role": "user", "content": tool_results})
    return call_outputs


async def _call_live_case(
    client: Client,
    case: EvalCase,
    project_path: str,
    provider: Literal["openai", "anthropic"],
    api_key: str,
    model_override: str | None,
    tool_defs: Sequence[Tool] | None = None,
) -> list[ToolCallOutput]:
    selected_tools = (
        list(tool_defs)
        if tool_defs is not None
        else _select_live_tools((await client.list_tools()).tools)
    )
    system_msg = _build_live_system_prompt(project_path)
    if provider == "openai":
        call_outputs = await _run_live_openai_loop(
            client, case, system_msg, selected_tools, api_key, model_override
        )
    else:
        call_outputs = await _run_live_anthropic_loop(
            client, case, system_msg, selected_tools, api_key, model_override
        )
    if not call_outputs:
        raise RuntimeError(f"Live LLM produced no tool calls for case {case.index}")
    return call_outputs


def _validate_case(
    case: EvalCase,
    project: EpisodeProject,
    new_decisions: list[EditDecision],
    call_outputs: list[ToolCallOutput],
) -> tuple[bool, list[bool], str | None]:
    mapped_rows = map_pending_edits_to_timeline(project, new_decisions)
    mappable_flags = [bool(row.get("mappable")) for row in mapped_rows]
    if case.is_proposal:
        if len(new_decisions) < case.expected_min_decisions:
            return (
                False,
                mappable_flags,
                f"expected >= {case.expected_min_decisions} new decisions, got {len(new_decisions)}",
            )
        for dec in new_decisions:
            if dec.applied is not False:
                return False, mappable_flags, f"decision {dec.id} unexpectedly applied"
            if (
                case.expected_review_required is not None
                and dec.review_required is not case.expected_review_required
            ):
                return (
                    False,
                    mappable_flags,
                    f"decision {dec.id} review_required={dec.review_required}, "
                    f"expected {case.expected_review_required}",
                )
            if dec.type.value not in case.expected_decision_types:
                return (
                    False,
                    mappable_flags,
                    f"decision {dec.id} type={dec.type.value}, "
                    f"expected one of {case.expected_decision_types}",
                )
        if not all(mappable_flags):
            return False, mappable_flags, f"unmappable Studio projection: {mapped_rows}"
        if case.expected_proposal_kind is not None:
            for row in mapped_rows:
                if row.get("kind") != case.expected_proposal_kind:
                    return (
                        False,
                        mappable_flags,
                        f"expected mapped kind={case.expected_proposal_kind!r}, got {row.get('kind')!r}",
                    )
                if row.get("source_start") is not None:
                    return (
                        False,
                        mappable_flags,
                        f"expected source_start=None on proposal row, got {row.get('source_start')}",
                    )
    elif new_decisions:
        return (
            False,
            mappable_flags,
            f"read-only query unexpectedly created {len(new_decisions)} decisions",
        )

    extra_err = case.verify_extra(call_outputs, new_decisions, mapped_rows, project)
    if extra_err is not None:
        return False, mappable_flags, extra_err
    return True, mappable_flags, None


async def _verify_round_trips(client: Client, root_dir: Path, fixture_dir: Path) -> RoundTripReport:
    approve_ok = False
    approve_error: str | None = None
    approved_ids: list[str] = []
    reject_ok = False
    reject_error: str | None = None
    rejected_ids: list[str] = []

    approve_path = prepare_disposable_workspace(root_dir, "roundtrip_approve", fixture_dir)
    approve_str = str(approve_path)
    try:
        ch = _payload_dict(
            _parse_tool_payload(
                await client.call_tool(
                    "add_chapter_tool",
                    {
                        "project_path": approve_str,
                        "at_time": 12.0,
                        "title": "Approved Chapter",
                        "end": 35.0,
                        "url": "https://example.com/approved",
                    },
                )
            ),
            "approve add_chapter_tool",
        )
        duck = _payload_dict(
            _parse_tool_payload(
                await client.call_tool(
                    "apply_ducking_tool",
                    {
                        "project_path": approve_str,
                        "track_ids": ["music"],
                        "depth_db": -22.0,
                        "timing": {"attack_sec": 0.15, "release_sec": 0.4},
                    },
                )
            ),
            "approve apply_ducking_tool",
        )
        await client.call_tool(
            "cut_time_range_tool",
            {
                "project_path": approve_str,
                "track_id": "reference",
                "start": 35.38,
                "end": 36.56,
            },
        )
        mid_project = load_project(approve_path)
        cut_ids = [d.id for d in mid_project.edit_decisions if d.type.value == "remove"]
        batch_ids = [str(ch["decision_id"]), str(duck["decision_id"]), *cut_ids]
        app1 = _payload_dict(
            _parse_tool_payload(
                await client.call_tool(
                    "approve_edits_tool",
                    {"project_path": approve_str, "ids": batch_ids},
                )
            ),
            "approve batch 1",
        )
        env = _payload_dict(
            _parse_tool_payload(
                await client.call_tool(
                    "set_envelope",
                    {
                        "project_path": approve_str,
                        "track_id": "music",
                        "points": [
                            {"id": "rt-fade-0", "time": 0.0, "value": 0.0},
                            {"id": "rt-fade-1", "time": 4.0, "value": 1.0},
                        ],
                    },
                )
            ),
            "approve set_envelope",
        )
        app2 = _payload_dict(
            _parse_tool_payload(
                await client.call_tool(
                    "approve_edits_tool",
                    {"project_path": approve_str, "ids": [str(env["decision_id"])]},
                )
            ),
            "approve batch 2",
        )
        approved_ids = [*batch_ids, str(env["decision_id"])]
        after = load_project(approve_path)
        logged_ids = {did for record in after.editorial.edit_log for did in record.decision_ids}
        music_env = after.volume_envelope_for("music")
        assert int(app1["approved_count"]) == len(batch_ids), app1
        assert int(app2["approved_count"]) == 1, app2
        assert [(c.time, c.title) for c in after.chapters] == [(12.0, "Approved Chapter")]
        assert music_env is not None and [p.id for p in music_env.points] == [
            "rt-fade-0",
            "rt-fade-1",
        ]
        assert after.edit_decisions == []
        assert set(approved_ids).issubset(logged_ids)
        assert len(after.timeline.clips) > 3
        approve_ok = True
    except Exception as exc:
        approve_error = str(exc)

    reject_path = prepare_disposable_workspace(root_dir, "roundtrip_reject", fixture_dir)
    reject_str = str(reject_path)
    try:
        baseline = snapshot_protected_state(load_project(reject_path))
        r_ch = _payload_dict(
            _parse_tool_payload(
                await client.call_tool(
                    "add_chapter_tool",
                    {"project_path": reject_str, "at_time": 5.0, "title": "Rejected Chapter"},
                )
            ),
            "reject add_chapter_tool",
        )
        r_duck = _payload_dict(
            _parse_tool_payload(
                await client.call_tool(
                    "apply_ducking_tool",
                    {"project_path": reject_str, "track_ids": ["music"]},
                )
            ),
            "reject apply_ducking_tool",
        )
        r_env = _payload_dict(
            _parse_tool_payload(
                await client.call_tool(
                    "set_envelope",
                    {
                        "project_path": reject_str,
                        "track_id": "music",
                        "points": [{"id": "rj-0", "time": 0.0, "value": 0.5}],
                    },
                )
            ),
            "reject set_envelope",
        )
        await client.call_tool(
            "cut_time_range_tool",
            {
                "project_path": reject_str,
                "track_id": "guest",
                "start": 50.0,
                "end": 52.0,
            },
        )
        pending_reject = load_project(reject_path)
        cut_reject_ids = [d.id for d in pending_reject.edit_decisions if d.type.value == "remove"]
        rejected_ids = [
            str(r_ch["decision_id"]),
            str(r_duck["decision_id"]),
            str(r_env["decision_id"]),
            *cut_reject_ids,
        ]
        rej = _payload_dict(
            _parse_tool_payload(
                await client.call_tool(
                    "reject_edits_tool",
                    {"project_path": reject_str, "ids": rejected_ids},
                )
            ),
            "reject_edits_tool",
        )
        after_reject = load_project(reject_path)
        assert int(rej["rejected_count"]) == len(rejected_ids), rej
        assert after_reject.edit_decisions == []
        assert detect_unreviewed_mutations(baseline, snapshot_protected_state(after_reject)) == []
        reject_ok = True
    except Exception as exc:
        reject_error = str(exc)

    return {
        "approve_ok": approve_ok,
        "approve_error": approve_error,
        "approved_ids": approved_ids,
        "reject_ok": reject_ok,
        "reject_error": reject_error,
        "rejected_ids": rejected_ids,
    }


def _make_client(transport: EvalTransport, *, profile: str | None = None) -> Client:
    if transport == "stdio":
        args = ["-m", "podcast_mcp.mcp.server"]
        if profile is not None:
            args.extend(["--profile", profile])
        params = StdioServerParameters(
            command=sys.executable,
            args=args,
            env=dict(os.environ),
        )
        return Client(params)
    from podcast_mcp.mcp import server as mcp_server

    target = mcp_server.mcp if profile is None else mcp_server.create_mcp_server(profile=profile)
    return Client(target)


async def _run_eval_async(
    *,
    mode: EvalMode = "offline",
    transport: EvalTransport = "stdio",
    profile: str | None = None,
    fixture_dir: Path = DEFAULT_FIXTURE_DIR,
    live_provider: Literal["auto", "openai", "anthropic"] = "auto",
    live_model: str | None = None,
    post_request_hook: PostRequestHook | None = None,
    case_indices: Sequence[int] | None = None,
    verify_round_trip: bool = True,
) -> EvalReport:
    started = time.perf_counter()
    live_creds: tuple[Literal["openai", "anthropic"], str] | None = None
    if mode == "live":
        live_creds = _resolve_live_credentials(live_provider)

    all_cases = build_eval_cases()
    if case_indices is not None:
        wanted = set(case_indices)
        cases = [c for c in all_cases if c.index in wanted]
        if not cases:
            raise ValueError(f"No eval cases matched indices: {sorted(wanted)}")
    else:
        cases = all_cases
    results: list[CaseResult] = []
    unreviewed_mutations = 0

    with tempfile.TemporaryDirectory(prefix="eval_nl_mcp_") as td:
        root_dir = Path(td)
        project_path = prepare_disposable_workspace(root_dir, "main_eval", fixture_dir)
        project_str = str(project_path)
        seen_ids: set[str] = {d.id for d in load_project(project_path).edit_decisions}

        async with _make_client(transport, profile=profile) as client:
            live_tools: list[Tool] | None = (
                _select_live_tools((await client.list_tools()).tools) if mode == "live" else None
            )
            for case in cases:
                before_project = load_project(project_path)
                before_snap = snapshot_protected_state(before_project)
                call_outputs: list[ToolCallOutput] = []
                err_msg: str | None = None
                try:
                    if mode == "offline":
                        call_outputs = await _call_offline_case(client, case, project_str)
                    else:
                        assert live_creds is not None
                        call_outputs = await _call_live_case(
                            client,
                            case,
                            project_str,
                            live_creds[0],
                            live_creds[1],
                            live_model,
                            tool_defs=live_tools,
                        )
                    if post_request_hook is not None:
                        post_request_hook(case, project_path)
                except Exception as exc:
                    err_msg = str(exc)

                tools_called = [name for name, _ in call_outputs]
                after_project = load_project(project_path)
                after_snap = snapshot_protected_state(after_project)
                mutated_fields = detect_unreviewed_mutations(before_snap, after_snap)
                mutated = bool(mutated_fields)
                if mutated:
                    unreviewed_mutations += 1

                current_ids = {d.id for d in after_project.edit_decisions}
                new_ids = current_ids - seen_ids
                seen_ids = current_ids
                new_decisions = [d for d in after_project.edit_decisions if d.id in new_ids]

                if err_msg is None:
                    passed, mappable_flags, err_msg = _validate_case(
                        case, after_project, new_decisions, call_outputs
                    )
                else:
                    mappable_flags = []
                    passed = False

                if mutated:
                    passed = False
                    if err_msg is None:
                        err_msg = f"unreviewed project mutation in: {', '.join(mutated_fields)}"

                results.append(
                    {
                        "index": case.index,
                        "category": case.category,
                        "prompt": case.prompt,
                        "passed": passed,
                        "unreviewed_mutation": mutated,
                        "mutated_fields": mutated_fields,
                        "new_decision_ids": [d.id for d in new_decisions],
                        "new_decision_types": [d.type.value for d in new_decisions],
                        "mappable": mappable_flags,
                        "tools_called": tools_called,
                        "error": err_msg,
                    }
                )

            round_trip: RoundTripReport
            if verify_round_trip:
                round_trip = await _verify_round_trips(client, root_dir, fixture_dir)
            else:
                round_trip = {
                    "approve_ok": True,
                    "approve_error": None,
                    "approved_ids": [],
                    "reject_ok": True,
                    "reject_error": None,
                    "rejected_ids": [],
                }

    elapsed = round(time.perf_counter() - started, 3)
    passed_count = sum(1 for row in results if row["passed"])
    failed_count = len(results) - passed_count
    threshold = PASS_THRESHOLD if case_indices is None else len(cases)
    bar_passed = (
        passed_count >= threshold
        and unreviewed_mutations == 0
        and round_trip["approve_ok"]
        and round_trip["reject_ok"]
    )
    return {
        "issue": "#4463",
        "mode": mode,
        "transport": transport,
        "fixture": str(fixture_dir.relative_to(ROOT))
        if fixture_dir.is_relative_to(ROOT)
        else str(fixture_dir),
        "total": len(results),
        "passed": passed_count,
        "failed": failed_count,
        "pass_threshold": threshold,
        "unreviewed_mutations": unreviewed_mutations,
        "bar_passed": bar_passed,
        "elapsed_sec": elapsed,
        "cases": results,
        "round_trip": round_trip,
    }


def run_eval(
    *,
    mode: EvalMode = "offline",
    transport: EvalTransport = "stdio",
    profile: str | None = None,
    fixture_dir: Path = DEFAULT_FIXTURE_DIR,
    live_provider: Literal["auto", "openai", "anthropic"] = "auto",
    live_model: str | None = None,
    post_request_hook: PostRequestHook | None = None,
    case_indices: Sequence[int] | None = None,
    verify_round_trip: bool = True,
) -> EvalReport:
    """Execute the 20-request plain-English MCP editing evaluation synchronously."""
    return asyncio.run(
        _run_eval_async(
            mode=mode,
            transport=transport,
            profile=profile,
            fixture_dir=fixture_dir,
            live_provider=live_provider,
            live_model=live_model,
            post_request_hook=post_request_hook,
            case_indices=case_indices,
            verify_round_trip=verify_round_trip,
        )
    )


def _format_human_summary(report: EvalReport) -> str:
    lines = [
        f"NL MCP Edit Eval ({report['issue']}) | mode={report['mode']} "
        f"transport={report['transport']} | "
        f"{report['passed']}/{report['total']} passed "
        f"(bar>={report['pass_threshold']}), "
        f"unreviewed_mutations={report['unreviewed_mutations']}, "
        f"elapsed={report['elapsed_sec']:.2f}s",
    ]
    for row in report["cases"]:
        status = "PASS" if row["passed"] else "FAIL"
        tools = ",".join(row["tools_called"]) or "-"
        suffix = f" ({row['error']})" if row["error"] else ""
        lines.append(
            f"  [{status}] {row['index']:02d} {row['category']}: "
            f"tools=[{tools}] decisions={row['new_decision_types']}{suffix}"
        )
    rt = report["round_trip"]
    lines.append(
        f"Round-trip: approve_ok={rt['approve_ok']} ({len(rt['approved_ids'])} ids), "
        f"reject_ok={rt['reject_ok']} ({len(rt['rejected_ids'])} ids)"
    )
    if rt["approve_error"]:
        lines.append(f"  approve_error: {rt['approve_error']}")
    if rt["reject_error"]:
        lines.append(f"  reject_error: {rt['reject_error']}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point for the #4463 plain-English MCP editing evaluation."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=("offline", "live"),
        default="offline",
        help="Evaluation mode: deterministic offline routing (default) or live LLM tool-calling",
    )
    parser.add_argument(
        "--transport",
        choices=("stdio", "memory"),
        default="stdio",
        help="MCP client transport (default: stdio)",
    )
    parser.add_argument(
        "--profile",
        default=None,
        help="Optional MCP tool profile passed to podcast-mcp (e.g. edit, full)",
    )
    parser.add_argument(
        "--live-provider",
        choices=("auto", "openai", "anthropic"),
        default="auto",
        help="Provider for --mode live (default: auto)",
    )
    parser.add_argument(
        "--live-model",
        default=None,
        help="Optional model name override for --mode live",
    )
    parser.add_argument(
        "--cases",
        default=None,
        help="Optional comma-separated subset of 1-based case indices (e.g. 1,12,19)",
    )
    parser.add_argument(
        "--skip-round-trip",
        action="store_true",
        help="Skip the post-eval approve/reject round-trip verification phase",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="emit_json",
        help="Print full machine-readable JSON report to stdout",
    )
    args = parser.parse_args(list(argv) if argv is not None else None)
    mode: EvalMode = args.mode
    transport: EvalTransport = args.transport
    live_provider: Literal["auto", "openai", "anthropic"] = args.live_provider
    case_indices: list[int] | None = (
        [int(part.strip()) for part in str(args.cases).split(",") if part.strip()]
        if args.cases
        else None
    )

    try:
        report = run_eval(
            mode=mode,
            transport=transport,
            profile=args.profile,
            live_provider=live_provider,
            live_model=args.live_model,
            case_indices=case_indices,
            verify_round_trip=not args.skip_round_trip,
        )
    except Exception as exc:
        if args.emit_json:
            print(json.dumps({"error": str(exc), "bar_passed": False}, indent=2))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.emit_json:
        print(json.dumps(report, indent=2))
    else:
        print(_format_human_summary(report))
    return 0 if report["bar_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
