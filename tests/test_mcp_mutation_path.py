from __future__ import annotations

import ast
from pathlib import Path

_MCP = Path(__file__).resolve().parents[1] / "src/podcast_mcp/mcp"

_READ_ONLY = frozenset(
    {
        "_resolve",
        "analyze_cleanup",
        "audibility_map",
        "audio_diagnostics",
        "boundary_context",
        "build_context",
        "check_loudness",
        "copy_segment",
        "envelope_points",
        "flagged_words",
        "gate_overreach",
        "impact_report",
        "inspect_clip_bleed",
        "join_label",
        "join_qa_sweep",
        "join_quality",
        "list_applied_edits",
        "list_bleed_words",
        "only_effect",
        "picked_effect",
        "preview_crossfade_joins",
        "preview_fade_joins",
        "preview_reconcile_transcript",
        "preview_suppress_bleed",
        "list_chapters",
        "list_clips",
        "list_decision_rows",
        "list_effects",
        "low_audibility_words",
        "low_confidence_words",
        "overlap_duplicates",
        "preview_inaudible_cut",
        "preview_transcript_replacement",
        "recommend_fades",
        "reconciliation_status",
        "render_status",
        "read",
        "search_part",
        "suggest_handoff_cut",
        "word_timing_context",
    }
)

# TranscriptService also carries ASR and export entry points that predate the edit services.
_ASR_AND_EXPORT = frozenset({"transcribe", "seed", "get", "export", "exported"})
_EDIT_SERVICES = frozenset(
    {"EditService", "TimelineService", "AnalysisService", "TranscriptService"}
)


def _is_edit_service(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _EDIT_SERVICES
    )


def _methods_called_in(source: str) -> set[str]:
    tree = ast.parse(source)
    bound = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign) and _is_edit_service(node.value)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    return {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr not in _ASR_AND_EXPORT
        and (
            _is_edit_service(node.func.value)
            or (isinstance(node.func.value, ast.Name) and node.func.value.id in bound)
        )
    }


def _called_methods() -> set[str]:
    return {
        method
        for path in _MCP.rglob("*.py")
        for method in _methods_called_in(path.read_text(encoding="utf-8"))
    }


def test_mcp_tools_call_edit_service_only_for_reads() -> None:
    assert _called_methods() == _READ_ONLY


_AUDIO_EDIT_METHODS = frozenset(
    {"debleed_tracks", "set_track_debleed", "apply_debleed_tracks", "apply_set_track_debleed"}
)
_SRC = _MCP.parent.parent
_AUDIO_EDIT_BODIES = {
    ("podcast_mcp/services/jobs/audio_edits.py", "run_audio_edit"),
    ("podcast_mcp/services/document/analysis.py", "debleed_tracks"),
    ("podcast_mcp/services/document/analysis.py", "set_track_debleed"),
    ("podcast_mcp/services/document_sync/handlers/debleed.py", "debleed_tracks"),
    ("podcast_mcp/services/document_sync/handlers/debleed.py", "set_track_debleed"),
}


def _applying_audio_edit_calls(source: str) -> int:
    """Count calls of the three apply paths whose ``apply`` is not a literal False."""
    count = 0
    for node in ast.walk(ast.parse(source)):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _AUDIO_EDIT_METHODS
        ):
            continue
        apply = next((kw.value for kw in node.keywords if kw.arg == "apply"), None)
        if not (isinstance(apply, ast.Constant) and apply.value is False):
            count += 1
    return count


def test_only_the_audio_edit_body_and_the_held_handlers_apply_bleed_edits_outside_the_cli() -> None:
    callers = {
        (path.relative_to(_SRC).as_posix(), node.name)
        for path in _SRC.rglob("*.py")
        if "cli" not in path.relative_to(_SRC).parts
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef) and _applying_audio_edit_calls(ast.unparse(node))
    }
    assert callers == _AUDIO_EDIT_BODIES
