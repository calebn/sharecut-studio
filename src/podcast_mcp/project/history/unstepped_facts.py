"""What the project saves without a History step, kept apart from edits.

An export notes down where a social clip's file is and the episode's identity in its feed, and
an approved suggestion that writes outside the project (a word-list entry, a file, a pipeline
run) is only marked done here. Undo does not take any of these back, so a move through History
carries them along.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from podcast_mcp.models import EpisodeProject, HistoryEntry
from podcast_mcp.models.history import (
    CARRIED_CLIPS_PARAM,
    EXPORT_FACTS_OPERATION,
    EXPORTED_PARAM,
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


def exported_clips(project: EpisodeProject) -> list[list[object]]:
    """Each exported clip as it is now, with its file last."""
    return [
        [*_as_exported(clip), clip.exported_path]
        for clip in project.social_clip_candidates
        if clip.exported_path
    ]


def note_exported_clips(
    entries: Sequence[HistoryEntry], left: Sequence[HistoryEntry], clips: list[list[object]]
) -> None:
    """Keep on the steps a move *left* the files their clips had, for the move back to them."""
    if not clips:
        return
    number = 1 + _last_number(entries)
    for entry in left:
        entry.params = {**(entry.params or {}), EXPORTED_PARAM: [number, clips]}


def carry_exported_clips(entries: Sequence[HistoryEntry], kept: HistoryEntry) -> None:
    """Keep on the *kept* step which clip each file holds, as the steps after it are dropped."""
    newest, held = _files(entries)
    clips = [[*state, path] for path, state in held.items() if newest[state] == path]
    if clips:
        note = [_last_number(entries), clips]
        kept.params = {**(kept.params or {}), CARRIED_CLIPS_PARAM: note}


def bring_back_exported_clips(
    project: EpisodeProject, entries: Sequence[HistoryEntry], entry: HistoryEntry
) -> None:
    """Give the clips of the step just reached the files they had when a move left it.

    A clip exported again since, at another step that holds it the same, has that newer file. A
    file's name says only the title and the id, so an export at a step with other times may have
    replaced what it held: then the clip has no file.
    """
    own = {tuple(clip[:-1]) for clip in _noted(entry)[1]}
    newest, held = _files(entries)
    for clip in project.social_clip_candidates:
        exported = _as_exported(clip)
        path = newest[exported] if exported in own else clip.exported_path
        clip.exported_path = path if held.get(path, exported) == exported else None


def _files(
    entries: Sequence[HistoryEntry],
) -> tuple[dict[tuple[object, ...], Any], dict[Any, tuple[object, ...]]]:
    """The newest file of each clip, and the clip that each file holds."""
    newest: dict[tuple[object, ...], Any] = {}
    held: dict[Any, tuple[object, ...]] = {}
    for _number, clips in sorted(_notes(entries), key=lambda noted: noted[0]):
        for *state, path in clips:
            newest[tuple(state)] = path
            held[path] = tuple(state)
    return newest, held


def _notes(entries: Sequence[HistoryEntry]) -> list[tuple[int, list[list[object]]]]:
    params = (EXPORTED_PARAM, CARRIED_CLIPS_PARAM)
    return [_noted(entry, param) for entry in entries for param in params]


def _last_number(entries: Sequence[HistoryEntry]) -> int:
    return max((number for number, _clips in _notes(entries)), default=0)


def _noted(entry: HistoryEntry, param: str = EXPORTED_PARAM) -> tuple[int, list[list[object]]]:
    number, clips = (entry.params or {}).get(param) or (0, [])
    return number, clips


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
