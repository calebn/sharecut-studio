"""Holds stored show notes and clip copy against what the episode says now."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from podcast_mcp.export.transcript import TimelineUtterance, format_clock
from podcast_mcp.feed.grounded_copy import (
    ClipCopyProposal,
    GroundedCopyDocument,
    GroundingIssue,
    SpokenWords,
    check_bullet_grounding,
    check_clip_copy_grounding,
)
from podcast_mcp.feed.grounded_copy_places import bullets_where_they_play
from podcast_mcp.models import EpisodeProject, SocialClipCandidate


@dataclass(frozen=True, slots=True)
class AcceptedCopy:
    """A clip's accepted title and post, checked against the episode as it is now.

    ``outdated`` says that it held when it was accepted and no longer does. Copy that a person
    accepted although it did not hold is still theirs to use.
    """

    copy: ClipCopyProposal
    outdated: bool


def rechecked(
    project: EpisodeProject,
    doc: GroundedCopyDocument,
    *,
    utterances: Sequence[TimelineUtterance],
    duration_sec: float,
    allowed_names: Sequence[str],
    ids: Collection[str] | None = None,
) -> GroundedCopyDocument:
    """*doc* where its passages play now, with what the transcript no longer supports.

    With *ids*, only those. Without, all but the rejected ones, which nobody reads any more.
    Without a transcript there is nothing to hold them against, so they keep what they have.
    """
    if not utterances and ids is None:
        return doc.model_copy(
            update={"show_notes": bullets_where_they_play(project, doc.show_notes)}
        )
    episode = SpokenWords.of(utterances, allowed_names)

    def skipped(item_id: str, status: str) -> bool:
        return status == "rejected" if ids is None else item_id not in ids

    notes = []
    for note in bullets_where_they_play(project, doc.show_notes):
        if not note.removed and not skipped(note.id, note.status):
            issues = check_bullet_grounding(
                note.text,
                note.at_sec,
                utterances,
                duration_sec=duration_sec,
                episode=episode,
            )
            note = note.model_copy(update={"grounding_issues": issues, "grounded": not issues})
        notes.append(note)
    live = {clip.id: clip for clip in project.social_clip_candidates}
    return GroundedCopyDocument(
        show_notes=notes,
        clip_copy=[
            item
            if skipped(item.id, item.status)
            else _rechecked_copy(item, live.get(item.clip_id), utterances, allowed_names)
            for item in doc.clip_copy
        ],
    )


def _rechecked_copy(
    item: ClipCopyProposal,
    clip: SocialClipCandidate | None,
    utterances: Sequence[TimelineUtterance],
    allowed_names: Sequence[str],
) -> ClipCopyProposal:
    if clip is None or not clip.approved:
        gone = "no longer exists" if clip is None else "is no longer approved"
        issue = GroundingIssue(
            kind="missing_evidence",
            token=item.clip_id,
            message=f"Social clip {item.clip_id!r} {gone}.",
        )
        return item.model_copy(update={"grounding_issues": [issue], "grounded": False})
    start_sec, end_sec = round(float(clip.start), 2), round(float(clip.end), 2)
    issues = check_clip_copy_grounding(
        item.title, item.post, start_sec, end_sec, utterances, allowed_names=allowed_names
    )
    return item.model_copy(
        update={
            "start_sec": start_sec,
            "end_sec": end_sec,
            "clock": f"{format_clock(start_sec)}-{format_clock(end_sec)}",
            "grounding_issues": issues,
            "grounded": not issues,
        }
    )
