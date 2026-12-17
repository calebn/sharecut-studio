"""Human-readable labels for pending edit decisions."""

from __future__ import annotations

from podcast_mcp.edits.tighten_reasons import is_pause_reason
from podcast_mcp.models import EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.util.timebase import clock_label


def speakers_by_track(project: EpisodeProject) -> dict[str, str]:
    """Map track id to speaker name, falling back to track label or id."""
    return {t.id: t.speaker or t.label or t.id for t in project.tracks}


def cut_label(project: EpisodeProject, edit: EditDecision) -> str:
    """People's name for a pending edit: whose, what kind and where in the recording."""
    speakers = speakers_by_track(project)
    if edit.command_proposal is not None:
        return edit.command_proposal.summary
    if edit.type == EditDecisionType.ADD_CHAPTER:
        title = edit.chapter_proposal.title if edit.chapter_proposal else "chapter"
        return f"Chapter “{title}” at {clock_label(edit.start)}"
    if edit.type == EditDecisionType.APPLY_DUCKING:
        tracks = edit.track_ids or ([edit.track_id] if edit.track_id else [])
        who = ", ".join(speakers.get(tid, tid) for tid in tracks) if tracks else "music"
        return f"Duck {who}"
    if edit.type == EditDecisionType.SET_ENVELOPE:
        tid = edit.track_id or ""
        who = speakers.get(tid, tid) if tid else "track"
        return f"{who}'s volume envelope"
    if edit.exact_range is not None:
        who = " and ".join(speakers.get(tid, tid) for tid in edit.exact_range.track_ids)
        kind = "mute" if edit.type is EditDecisionType.MUTE else "cut"
    else:
        tid = edit.track_id or ""
        who = speakers.get(tid, tid)
        kind = "pause trim" if is_pause_reason(edit.reason) else "cut"
    return f"{who}'s {kind} at {clock_label(edit.start)}"
