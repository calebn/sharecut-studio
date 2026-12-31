from __future__ import annotations

import json
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.decisions import edit_impact_report
from podcast_mcp.edits.transcript_lines import turn_lines
from podcast_mcp.edits.transcript_search import derive_combined_transcript
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.paging import page_of


def build_edit_context(
    project: EpisodeProject,
    *,
    max_utterances: int = 200,
    offset: int = 0,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Compact context for LLM agents (Cursor, Copilot, Claude Code) driving edits.

    ``transcript_excerpt`` and ``transcript_timestamps`` hold the same ``max_utterances`` turns
    from ``offset`` on; ``transcript_page`` says how many there are and where to go on.
    """
    utterances = derive_combined_transcript(project, defaults=defaults).utterances
    turns, page = page_of(
        range(len(utterances)), offset=offset, limit=max_utterances, limit_name="max_utterances"
    )
    tracks = [
        {
            "id": t.id,
            "label": t.label,
            "role": t.role.value,
            "speaker": t.speaker,
            "duration_sec": t.media.duration_sec if t.media else None,
        }
        for t in project.tracks
    ]
    pending = [
        {
            "id": e.id,
            "track_id": e.track_id,
            "start": e.start,
            "end": e.end,
            "reason": e.reason,
            "review_required": e.review_required,
            "applied": e.applied,
        }
        for e in project.edit_decisions
        if e.review_required or not e.applied
    ]
    return {
        "name": project.name,
        "workspace_dir": project.workspace_dir,
        "tracks": tracks,
        "transcript_excerpt": [
            {
                "index": i,
                "track_id": (u := utterances[i]).track_id,
                "speaker": u.speaker,
                "start": u.start,
                "end": u.end,
                "text": u.text,
            }
            for i in turns
        ],
        "transcript_timestamps": "\n".join(turn_lines(project, utterances, turns)),
        "transcript_page": page,
        "edit_decisions_pending": pending,
        "edit_impact": edit_impact_report(project),
        "tools_hint": (
            "Use search_transcript_tool, cut_time_range_tool, cut_text_match_tool, cut_utterance_tool, "
            "cut_words_tool, apply_edit_plan_tool, edit_impact_report_tool, render_preview. "
            "Times in transcript_excerpt are the recording's own, as cut_time_range_tool takes them; "
            "transcript_timestamps gives when the episode plays each of the same turns. "
            "Both hold part of a long transcript: transcript_page.next_offset is the offset of the next part. "
            "Your edits apply at once and are undoable unless the host turned on review; then they wait in the host's Review Queue and only the host approves them. "
            "Cuts are boundary-optimized by default (docs/inaudible-cuts.md); "
            "preview_inaudible_cut_tool or podcast edit preview-cut to inspect shifts; "
            "use_inaudible_opt=false or --no-inaudible-opt to disable per call. "
            "Raw audio in raw/ is never modified. "
            "Undoable state changes use ProjectWorkspace.mutate (docs/history.md)."
        ),
        "doc_refs": {
            "inaudible_cuts": "docs/inaudible-cuts.md",
            "nl_editing": "docs/nl-editing.md",
            "history": "docs/history.md",
            "contributing_history": "docs/contributing.md#history-non-destructive-undoable-state",
        },
    }


def build_edit_context_json(project: EpisodeProject, **kwargs: Any) -> str:
    return json.dumps(build_edit_context(project, **kwargs), indent=2)
