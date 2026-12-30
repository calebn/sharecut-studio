"""Three-way merge of saved episode projects.

Long jobs (a pipeline run, an export) work on their own copy of the project for
minutes. When they save, ``ProjectWorkspace.save_merged`` merges the job's
changes (base -> ours) with what other writers committed meanwhile
(base -> theirs) instead of overwriting them.
"""

from __future__ import annotations

import copy
import logging
import re
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from podcast_mcp.models import EpisodeProject, Program
from podcast_mcp.models.episode_setup import EpisodeSetup
from podcast_mcp.models.video import WHOLE
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.project_state import project_state_lock

logger = logging.getLogger(__name__)

# Lists of objects merge item by item when every item carries one of these keys
# (first match wins) as strings, unique within each list; an item can be without a
# source_id, which is then its track's own recording. Other lists (e.g. transcript
# words) merge as one value, so changes on both sides conflict.
_IDENTITY_KEYS: tuple[tuple[str, ...], ...] = (
    ("id",),
    ("track_id", "parameter"),
    ("track_id", "source_id"),
)
# Lists of rows nobody edits, only added or taken away, and that have no key of their own.
_ROW_LISTS = frozenset({"editorial.sound_actions"})
_Ident = tuple[str | None, ...]
_HISTORY = "history"
# Conflict path: one side undid/redid past the checkpoint state while the other recorded.
HISTORY_LINEAGE_CONFLICT = "history.lineage"
# Conflict path: both sides moved the undo cursor (undo/redo) to different entries.
HISTORY_CURSOR_CONFLICT = "history.cursor"
_UNDO_REDO_CONFLICTS = frozenset({HISTORY_LINEAGE_CONFLICT, HISTORY_CURSOR_CONFLICT})


@dataclass(frozen=True)
class ConflictAdvice:
    """What a ``ProjectMergeConflict`` message tells the caller to do next."""

    retry: str = "Run it again."
    # Replaces ``retry`` for an undo/redo conflict (``history.lineage`` / ``history.cursor``).
    undo_redo: str | None = None

    def for_paths(self, paths: list[str]) -> str:
        if self.undo_redo is not None and _UNDO_REDO_CONFLICTS.intersection(paths):
            return self.undo_redo
        return self.retry


RERUN_ADVICE = ConflictAdvice()


class _Missing:
    def __repr__(self) -> str:
        return "<missing>"


_MISSING: Any = _Missing()


# What each part of the project is called in a message; the first that a path matches counts.
_CALLED = tuple(
    (re.compile(path), called)
    for path, called in (
        (r"timeline\.(program|cameras)", "The video"),
        (r"timeline\.tracks\[[^]]*\]$", "The tracks"),
        (r"timeline\.tracks", "A track's settings"),
        (
            r"timeline\.clips\[[^]]*\]"
            r"\.(?!timeline_start|source_start|source_end|source_id|track_id|timing)",
            "A clip's settings",
        ),
        (r"timeline", "The cuts"),
        (r"transcripts", "The transcript"),
        (r"editorial\.edit_decisions", "The suggested edits"),
        (r"editorial\.chapters", "The chapters"),
        (r"mix", "The volume or the music"),
        (r"review", "The comments"),
    )
)


def _what_changed(paths: list[str]) -> str:
    if _UNDO_REDO_CONFLICTS.intersection(paths):
        return "An undo or redo changed the project"
    names = {
        next((called for part, called in _CALLED if part.match(path)), "The project")
        for path in paths
    }
    return f"{names.pop() if len(names) == 1 else 'The project'} changed"


class ProjectMergeConflict(CodedError, RuntimeError):
    """Another writer changed a value this job changed too; nothing was saved."""

    code = "merge_conflict"

    def __init__(self, paths: list[str], *, advice: ConflictAdvice = RERUN_ADVICE) -> None:
        """``paths`` say where, for the log. ``advice`` ends the message: a sentence on what to do."""
        self.paths = paths
        logger.warning("project merge conflict at %s", ", ".join(paths[:20]))
        super().__init__(
            f"{_what_changed(paths)} while this was running, so its result wasn't saved. "
            f"{advice.for_paths(paths)}"
        )


def project_merge_data(project: EpisodeProject) -> dict[str, Any]:
    """The project as merge input: the JSON shape it is saved in, with what is empty written out."""
    data = project.model_dump(mode="json", by_alias=True, context=WHOLE)
    data.setdefault("setup", EpisodeSetup().model_dump(mode="json"))
    timeline = data["timeline"]
    timeline.setdefault("cameras", [])
    timeline.setdefault("program", Program().model_dump(mode="json", context=WHOLE))
    return data


def merge_project_data(
    base: dict[str, Any],
    ours: dict[str, Any],
    theirs: dict[str, Any],
    *,
    advice: ConflictAdvice = RERUN_ADVICE,
) -> dict[str, Any]:
    """Merge ``ours`` and ``theirs``, both changed from ``base``; raise on a conflict.

    ``advice`` ends the ``ProjectMergeConflict`` message.
    """
    conflicts: list[str] = []
    rest = [{k: v for k, v in side.items() if k != _HISTORY} for side in (base, ours, theirs)]
    merged = _merge(rest[0], rest[1], rest[2], "", conflicts)
    history = _merge_history(
        base.get(_HISTORY) or {}, ours.get(_HISTORY) or {}, theirs.get(_HISTORY) or {}, conflicts
    )
    if conflicts:
        raise ProjectMergeConflict(conflicts, advice=advice)
    merged[_HISTORY] = history
    return merged


def merged_project(
    base: dict[str, Any],
    ours: dict[str, Any],
    theirs: dict[str, Any],
    *,
    advice: ConflictAdvice = RERUN_ADVICE,
) -> EpisodeProject:
    """Three-way merge ``ours`` and ``theirs`` onto ``base`` and validate the result.

    Raises ``ProjectMergeConflict`` for a value both sides changed, or with
    ``(merged project is invalid)`` when the merged data fails validation.
    """
    merged = merge_project_data(base, ours, theirs, advice=advice)
    try:
        return EpisodeProject.model_validate(merged)
    except ValidationError as exc:
        raise ProjectMergeConflict(["(merged project is invalid)"], advice=advice) from exc


def _merge(base: Any, ours: Any, theirs: Any, path: str, conflicts: list[str]) -> Any:
    if ours == theirs or theirs == base:
        return ours
    if ours == base:
        return theirs
    if path.startswith("setup.sign_offs."):
        # The saved sign-off wins whole. One of other words or another plan no longer
        # matches, so this can't clear a review that nobody made.
        return theirs
    if isinstance(base, dict) and isinstance(ours, dict) and isinstance(theirs, dict):
        return _merge_dicts(base, ours, theirs, path, conflicts)
    if isinstance(base, list) and isinstance(ours, list) and isinstance(theirs, list):
        if path in _ROW_LISTS:
            return _merge_rows(base, ours, theirs)
        key = _identity_key(base, ours, theirs)
        if key is not None:
            return _merge_keyed_lists(base, ours, theirs, key, path, conflicts)
    if ".exact_range.media_seals." in path:
        # Both added a recording to the lane. Neither seal fits what the lane plays now, so
        # approval asks to select this range again; that is no reason to drop either edit.
        return ours
    kept = theirs if ours is _MISSING else ours
    one_gone = ours is _MISSING or theirs is _MISSING
    if one_gone and isinstance(base, dict) and isinstance(kept, dict):
        # One side took out what the other changed: say what that was.
        names = dict.fromkeys([*kept, *base])
        conflicts += [
            f"{path}.{n}" for n in names if kept.get(n, _MISSING) != base.get(n, _MISSING)
        ]
    else:
        conflicts.append(path or "(project)")
    return ours


def _merge_rows(base: list[Any], ours: list[Any], theirs: list[Any]) -> list[Any]:
    """The rows either side added, and those of ``base`` that both kept."""
    kept = [row for row in theirs if row in ours or row not in base]
    return kept + [row for row in ours if row not in theirs and row not in base]


def _merge_dicts(
    base: dict[str, Any],
    ours: dict[str, Any],
    theirs: dict[str, Any],
    path: str,
    conflicts: list[str],
) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in [*ours, *(k for k in theirs if k not in ours)]:
        value = _merge(
            base.get(key, _MISSING),
            ours.get(key, _MISSING),
            theirs.get(key, _MISSING),
            f"{path}.{key}" if path else key,
            conflicts,
        )
        if value is not _MISSING:
            out[key] = value
    return out


def _identity_key(*lists: list[Any]) -> tuple[str, ...] | None:
    for key in _IDENTITY_KEYS:
        if all(_keyed_uniquely(items, key) for items in lists):
            return key
    return None


def _ident(item: Any, key: tuple[str, ...]) -> _Ident | None:
    if not isinstance(item, dict):
        return None
    values = tuple(item.get(name) for name in key)
    known = all(
        isinstance(value, str) or (value is None and name == "source_id")
        for name, value in zip(key, values, strict=True)
    )
    return values if known else None


def _keyed_uniquely(items: list[Any], key: tuple[str, ...]) -> bool:
    idents = [_ident(item, key) for item in items]
    return None not in idents and len(set(idents)) == len(idents)


def _merge_keyed_lists(
    base: list[dict[str, Any]],
    ours: list[dict[str, Any]],
    theirs: list[dict[str, Any]],
    key: tuple[str, ...],
    path: str,
    conflicts: list[str],
) -> list[Any]:
    def index(items: list[dict[str, Any]]) -> dict[_Ident, dict[str, Any]]:
        return {tuple(item.get(k) for k in key): item for item in items}

    b, o, t = index(base), index(ours), index(theirs)
    # Keep theirs' order (e.g. a track reorder) unless this job reordered too.
    ours_kept_order = [i for i in o if i in b] == [i for i in b if i in o]
    primary, secondary = (t, o) if ours_kept_order else (o, t)
    out: list[Any] = []
    for ident in [*primary, *(i for i in secondary if i not in primary)]:
        value = _merge(
            b.get(ident, _MISSING),
            o.get(ident, _MISSING),
            t.get(ident, _MISSING),
            f"{path}[{'/'.join(filter(None, ident))}]",
            conflicts,
        )
        if value is not _MISSING:
            out.append(value)
    if path.endswith(".points"):  # a volume curve, drawn in this order
        out.sort(key=lambda point: point["time"])
    return out


def _cursor_id(history: dict[str, Any]) -> str | None:
    entries = history.get("entries") or []
    cursor = history.get("cursor", -1)
    return entries[cursor]["id"] if 0 <= cursor < len(entries) else None


def descends_from_base(base: dict[str, Any], side: dict[str, Any]) -> bool:
    """True when ``side``'s current state still builds on base's: base's cursor entry
    is kept and sits at or before ``side``'s cursor (no undo past it, no truncation)."""
    base_id = _cursor_id(base)
    if base_id is None:
        return True
    ids = [e["id"] for e in side.get("entries") or []]
    return base_id in ids and ids.index(base_id) <= side.get("cursor", -1)


def _merge_history(
    base: dict[str, Any],
    ours: dict[str, Any],
    theirs: dict[str, Any],
    conflicts: list[str],
) -> dict[str, Any]:
    """Union both sides' undo entries; new ones go after the shared ones, oldest first.

    The cursor lands on the newest entry when either side added one (the caller
    records the merged state right after); otherwise it follows whichever side
    moved it.

    Conflicts (``history.lineage``) when one side added entries while the other undid
    past, or truncated, the base cursor entry.
    """
    base_entries = base.get("entries") or []
    base_ids = {e["id"] for e in base_entries}
    ours_added = any(e["id"] not in base_ids for e in ours.get("entries") or [])
    theirs_added = any(e["id"] not in base_ids for e in theirs.get("entries") or [])
    if (ours_added and not descends_from_base(base, theirs)) or (
        theirs_added and not descends_from_base(base, ours)
    ):
        # One side undid/redid back past the base state while the other recorded on
        # top of it: interleaving the entries would put undone edits back in the lineage.
        conflicts.append(HISTORY_LINEAGE_CONFLICT)
    entries = _merge(
        base_entries,
        ours.get("entries") or [],
        theirs.get("entries") or [],
        "history.entries",
        conflicts,
    )
    kept = [e for e in entries if e["id"] in base_ids]
    new = sorted(
        (e for e in entries if e["id"] not in base_ids), key=lambda e: e.get("created_at") or ""
    )
    entries = kept + new
    if new:
        cursor = len(entries) - 1
    else:
        chosen = _merge(
            _cursor_id(base),
            _cursor_id(ours),
            _cursor_id(theirs),
            HISTORY_CURSOR_CONFLICT,
            conflicts,
        )
        ids = [e["id"] for e in entries]
        cursor = ids.index(chosen) if chosen in ids else len(entries) - 1
    return {
        **ours,
        "entries": entries,
        "cursor": cursor,
        "snapshots": _merge_snapshots(base, ours, theirs),
    }


def _merge_snapshots(
    base: dict[str, Any], ours: dict[str, Any], theirs: dict[str, Any]
) -> list[dict[str, Any]]:
    def by_id(side: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {saved["id"]: saved for saved in side.get("snapshots") or []}

    base_rows, our_rows, their_rows = by_id(base), by_id(ours), by_id(theirs)
    merged: list[dict[str, Any]] = []
    for snapshot_id in dict.fromkeys([*our_rows, *their_rows]):
        if snapshot_id in base_rows and (
            snapshot_id not in our_rows or snapshot_id not in their_rows
        ):
            continue
        mine, other = our_rows.get(snapshot_id), their_rows.get(snapshot_id)
        base_row = base_rows.get(snapshot_id)
        if base_row is not None and mine is not None and other is not None:
            merged.append(
                {
                    key: mine.get(key) if mine.get(key) != base_row.get(key) else other.get(key)
                    for key in dict.fromkeys([*mine, *other])
                }
            )
            continue
        chosen = mine if mine is not None else other
        if chosen is not None:
            merged.append(dict(chosen))
    return _unique_snapshot_names(merged)


def _unique_snapshot_names(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    used: set[str] = set()
    for row in rows:
        if row.get("deleted_at") is not None:
            continue
        name = str(row.get("name", ""))
        candidate, n = name, 2
        while candidate.casefold() in used:
            candidate, n = f"{name} {n}", n + 1
        used.add(candidate.casefold())
        if candidate != name:
            row["name"] = candidate
    return rows


def adopt_project_state(
    target: EpisodeProject, source: EpisodeProject, *, keeps_source: bool = True
) -> None:
    """Copy ``source``'s sections into ``target`` in place, so holders of ``target`` see them.

    Not ``history.manager.apply_snapshot_to_project``: that copies only
    ``EDITABLE_FIELDS``, and a merge also changes history and ``pipeline_runs``.
    Changed sections are deep-copied, so ``target`` never shares mutable state with
    ``source`` (a pipeline step's private copy may outlive the publish). ``keeps_source`` False
    is for one that nothing else holds, such as a merge just made: its sections are taken.
    """
    for name in type(target).model_fields:
        value = getattr(source, name)
        if getattr(target, name) != value:
            setattr(target, name, copy.deepcopy(value) if keeps_source else value)


def publish_project_changes(
    project: EpisodeProject,
    base: dict[str, Any],
    work: EpisodeProject,
    *,
    advice: ConflictAdvice = RERUN_ADVICE,
) -> None:
    """Apply ``work``'s changes since ``base`` onto ``project`` in one ``project_state_lock`` hold (#357).

    ``base`` is ``project_merge_data(project)`` taken when ``work`` was copied from it. A
    render snapshot (``snapshot_project``) sees ``project`` before or after all of them,
    never a mix. A change another thread made to ``project`` meanwhile is merged in with
    ``merge_project_data`` (as ``save_merged`` merges saved ones); a value both changed
    raises ``ProjectMergeConflict`` and publishes nothing.
    """
    with project_state_lock(project):
        theirs = project_merge_data(project)
        if theirs == base:
            adopt_project_state(project, work)
            return
        adopted = merged_project(base, project_merge_data(work), theirs, advice=advice)
        adopt_project_state(project, adopted, keeps_source=False)
