"""What an Editor on a share link reads when someone else's change came first."""

from __future__ import annotations

import ast
import importlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import podcast_mcp
from aligned_share_world import AlignedShareWorld, build_aligned_share_world
from podcast_mcp.models import load_project
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.document_sync.errors import (
    _MISSING_TARGET_CODES,
    DocumentConflictError,
)
from podcast_mcp.services.document_sync.service import STALE_TARGET_ERRORS
from podcast_mcp.util.coded_error import GENERIC_GUEST_MESSAGE, guest_message_for_code

PACKAGE = Path(podcast_mcp.__file__).parent
CONFLICT_ENDINGS = ("_changed", "_not_found", "_stale", "_conflict")
# Where the commands an Editor can run raise their refusals.
COMMAND_CODE = (
    "clips",
    "edits",
    "effects",
    "project/history",
    "services/document",
    "services/document_sync",
)
HOST_ONLY = frozenset(
    {
        # Changed or gone under something that only the host's own commands and tools do.
        "action_item_not_found",
        "agent_review_changed",
        "align_plan_changed",
        "alignment_changed",
        "audition_inputs_changed",
        "camera_name_changed",
        "crop_changed",
        "export_copy_changed",
        "export_names_changed",
        "feed_show_changed",
        "feed_show_not_found",
        "file_not_found",
        "kit_changed",
        "kit_plan_changed",
        "proposal_not_found",
        "record_room_changed",
        "review_version_changed",
        "segment_timeline_changed",
        "segment_update_changed",
        "session_suggestion_not_found",
        "snapshot_not_found",
        "social_clip_filename_conflict",
        "speaker_plan_stale",
        "take_not_found",
        "track_assignment_changed",
        # Named in the list of what can't be restored, never as the refusal itself.
        "debleed_changed",
        "gate_fill_changed",
        "room_tone_changed",
        "split_changed",
        "track_levels_changed",
    }
)


def _raised_codes(path: Path) -> Iterator[str]:
    module: Any = None
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call):
            values = [word.value for word in node.keywords if word.arg == "code"]
        elif isinstance(node, ast.ClassDef):
            values = [
                line.value
                for line in node.body
                if isinstance(line, ast.Assign) and ast.unparse(line.targets[0]) == "code"
            ]
        else:
            continue
        for part in (part for value in values for part in ast.walk(value)):
            if isinstance(part, ast.Constant) and isinstance(part.value, str):
                yield part.value
            elif isinstance(part, ast.Name) and part.id.isupper():
                name = ".".join(path.relative_to(PACKAGE.parent).with_suffix("").parts)
                module = module or importlib.import_module(name)
                yield str(getattr(module, part.id))


def conflict_codes() -> set[str]:
    raised = {
        code
        for folder in COMMAND_CODE
        for path in (PACKAGE / folder).rglob("*.py")
        for code in _raised_codes(path)
    }
    named = {error.code for error in STALE_TARGET_ERRORS} | _MISSING_TARGET_CODES
    return (
        named | {DocumentConflictError.code} | {c for c in raised if c.endswith(CONFLICT_ENDINGS)}
    )


def test_every_conflict_an_editor_can_meet_has_words_of_its_own() -> None:
    codes = conflict_codes()
    assert {"boundary_changed", "envelope_changed", "history_stale", "effect_changed"} <= codes
    wordless = {c for c in codes if guest_message_for_code(c) == GENERIC_GUEST_MESSAGE}
    assert wordless - HOST_ONLY == set()
    assert wordless >= HOST_ONLY, "a code with guest words is no exception"


@pytest.fixture
def world(tmp_path: Path, tmp_workspace: Path) -> AlignedShareWorld:
    return build_aligned_share_world(tmp_path, {"editor": capabilities_for_role("editor")})


def _refused(reply: Any) -> tuple[str, str]:
    assert reply.status_code == 409, reply.text
    detail = reply.json()["detail"]
    text = detail["detail"] if isinstance(detail, dict) else detail
    return reply.headers["x-sharecut-error-code"], text


def test_an_editor_reads_what_changed_and_what_to_do(world: AlignedShareWorld) -> None:
    project = load_project(world.path)
    track = project.tracks[0].id
    clip = next(c for c in project.clips if c.track_id == track)
    at = [{"id": "a", "time": 0.0, "value": 1.0}]
    assert (
        world.host(
            "SetEnvelope", {"track_id": track, "points": at, "expected_points": []}
        ).status_code
        == 200
    )
    assert world.host("AddEffect", {"track_id": track, "effect": "highpass"}).status_code == 200
    late: list[tuple[str, dict[str, Any], str]] = [
        (
            "SetClipGain",
            {"clip_id": clip.id, "gain_db": 3.0, "expected": {"gain_db": 9.0}},
            "clip_gain_changed",
        ),
        (
            "SetClipFade",
            {
                "clip_id": clip.id,
                "fade_in_ms": 30,
                "fade_out_ms": 30,
                "expected": {"fade_in_ms": 999, "fade_out_ms": 0},
            },
            "clip_fade_changed",
        ),
        (
            "SetClipAutoReduction",
            {
                "clip_id": clip.id,
                "auto_reduction": False,
                "expected": {"auto_reduction": False},
            },
            "clip_auto_reduction_changed",
        ),
        (
            "TrimClipEdge",
            {
                "clip_id": clip.id,
                "edge": "in",
                "source_sec": 1.0,
                "mode": "gap",
                "expected_token": "stale",
            },
            "boundary_changed",
        ),
        (
            "SetEnvelope",
            {"track_id": track, "points": at, "expected_points": []},
            "envelope_changed",
        ),
        (
            "ProposeEnvelope",
            {"track_id": track, "points": at, "expected_points": []},
            "envelope_changed",
        ),
        (
            "SetEffectBypass",
            {"track_id": track, "effect_index": 0, "bypass": True, "effect": "compressor"},
            "effect_changed",
        ),
        ("UndoHistory", {"expected_head_id": "gone"}, "history_stale"),
    ]
    for command, payload, code in late:
        got, text = _refused(world.guest("editor", command, payload))
        assert got == code, command
        assert text == guest_message_for_code(code) != GENERIC_GUEST_MESSAGE
        assert _refused(world.host(command, payload))[0] == code
