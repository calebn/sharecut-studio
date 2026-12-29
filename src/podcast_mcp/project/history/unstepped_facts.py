"""What the project saves without a History step, kept apart from edits.

An export notes down where a social clip's file is and the episode's identity in its feed, and
an approved suggestion that writes outside the project (a word-list entry, a file, a pipeline
run) is only marked done here. Undo does not take any of these back, so a move through History
carries them along.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any

from podcast_mcp.models import EpisodeProject, HistoryEntry
from podcast_mcp.models.history import (
    EXPORT_FACTS_OPERATION,
    ProjectStateSnapshot,
)
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.project.store import history_snapshot_matches, read_history_snapshot

_KEPT_FEED_FACTS = ("guid", "first_exported_at")
"""Every move through History keeps these. The show stays with the step, as a person can choose it."""

_FEED_FACTS = (*_KEPT_FEED_FACTS, "show_id")

WITHOUT_STEP = "without_step"
"""On the log record of an approval that left no History step."""


def _as_exported(clip: SocialClipCandidate) -> tuple[object, ...]:
    return (clip.id, clip.track_id, clip.start, clip.end, clip.title_suggestion)


@contextmanager
def keeping_unstepped_facts(project: EpisodeProject) -> Iterator[None]:
    """Carry the facts along while the body puts another step's state in ``project``.

    A clip keeps its file only where the step holds the clip as it was exported.
    """
    exported = {
        _as_exported(clip): clip.exported_path
        for clip in project.social_clip_candidates
        if clip.exported_path
    }
    log = project.editorial.edit_log
    settled = [record for record in log if record.params.get(WITHOUT_STEP) is True]
    yield
    for clip in project.social_clip_candidates:
        clip.exported_path = exported.get(_as_exported(clip), clip.exported_path)
    editorial = project.editorial
    logged = {record.id for record in editorial.edit_log}
    editorial.edit_log.extend(record for record in settled if record.id not in logged)
    done = {each for record in settled for each in record.decision_ids}
    editorial.edit_decisions = [d for d in editorial.edit_decisions if d.id not in done]


def operation_of_unrecorded_state(
    project: EpisodeProject, head: HistoryEntry, state: ProjectStateSnapshot
) -> str | None:
    """``EXPORT_FACTS_OPERATION`` when ``state`` differs from ``head`` only by facts saved
    without a step of their own. ``None`` for any other state, and when ``head`` can't be read."""
    return EXPORT_FACTS_OPERATION if _only_facts(project, head, state, _FEED_FACTS) else None


def only_kept_facts(
    project: EpisodeProject, head: HistoryEntry, state: ProjectStateSnapshot
) -> bool:
    """Whether ``state`` is ``head`` with nothing but facts that every move keeps."""
    return _only_facts(project, head, state, _KEPT_FEED_FACTS)


def _only_facts(
    project: EpisodeProject,
    head: HistoryEntry,
    state: ProjectStateSnapshot,
    feed_facts: tuple[str, ...],
) -> bool:
    try:
        saved = read_history_snapshot(project, head)
    except (OSError, ValueError):
        return False
    files = {clip.get("id"): clip for clip in saved.social.get("clip_candidates") or []}
    clips = [
        _with(clip, files.get(clip.get("id"), {}), ("exported_path",))
        for clip in state.social.get("clip_candidates") or []
    ]
    before_facts = state.model_copy(
        update={
            "feed": _with(state.feed, saved.feed, feed_facts),
            "social": {**state.social, "clip_candidates": clips},
            "editorial": _before_settling(state.editorial, saved.editorial),
        }
    )
    return history_snapshot_matches(project, head, before_facts)


def _with(
    own: Mapping[str, Any], saved: Mapping[str, Any], keys: tuple[str, ...]
) -> dict[str, Any]:
    kept = {key: value for key, value in own.items() if key not in keys}
    return {**kept, **{key: saved[key] for key in keys if key in saved}}


def _before_settling(own: Mapping[str, Any], saved: Mapping[str, Any]) -> dict[str, Any]:
    """``own`` with the suggestions waiting again that were settled without a step since ``saved``."""
    logged = {record["id"] for record in saved.get("edit_log") or []}
    log = own.get("edit_log") or []
    new = [
        record
        for record in log
        if record["id"] not in logged and (record.get("params") or {}).get(WITHOUT_STEP) is True
    ]
    done = {each for record in new for each in record.get("decision_ids") or []}
    if not new:
        return dict(own)
    mine = {d["id"]: d for d in own.get("edit_decisions") or []}
    before = [
        mine.pop(d["id"], d)
        for d in saved.get("edit_decisions") or []
        if d["id"] in mine or d["id"] in done
    ]
    return {
        **own,
        "edit_log": [record for record in log if record not in new],
        "edit_decisions": [*before, *mine.values()],
    }
