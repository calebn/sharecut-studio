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
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from podcast_mcp.models import (
    CombinedTranscript,
    CombinedUtterances,
    EpisodeProject,
    Program,
    TimelineSection,
    Transcript,
    TranscriptsSection,
    TranscriptWords,
)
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
    data.setdefault("setup", EpisodeSetup().model_dump(mode="json", context=WHOLE))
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
        return theirs
    if path.startswith("setup.context."):
        conflicts.append(path)
        return ours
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


def history_has_base_id(base: dict[str, Any], side: dict[str, Any]) -> bool:
    """True when ``base``'s cursor entry still exists in ``side`` (not pruned or truncated)."""
    base_id = _cursor_id(base)
    if base_id is None:
        return True
    return base_id in {e["id"] for e in side.get("entries") or []}


def descends_from_base(base: dict[str, Any], side: dict[str, Any]) -> bool:
    """True when ``side``'s current state still builds on base's: base's cursor entry
    is kept and sits at or before ``side``'s cursor (no undo past it, no truncation)."""
    base_id = _cursor_id(base)
    if base_id is None:
        return True
    ids = [e["id"] for e in side.get("entries") or []]
    return base_id in ids and ids.index(base_id) <= side.get("cursor", -1)


def history_moved_by_undo_or_redo(base: dict[str, Any], side: dict[str, Any]) -> bool:
    """True when ``side`` undid past ``base`` or redid into ``base``'s redo tail."""
    if not descends_from_base(base, side):
        return True
    base_entries = base.get("entries") or []
    base_cursor = base.get("cursor", -1)
    side_entries = side.get("entries") or []
    side_cursor = side.get("cursor", -1)
    if side_cursor == base_cursor:
        return False
    if 0 <= base_cursor + 1 < len(base_entries):
        next_redo_id = base_entries[base_cursor + 1]["id"]
        active_ids = {e["id"] for e in side_entries[: max(side_cursor + 1, 0)]}
        if next_redo_id in active_ids:
            return True
    base_ids = {e["id"] for e in base_entries}
    return not any(e["id"] not in base_ids for e in side_entries)


def _active_entries(history: dict[str, Any]) -> list[dict[str, Any]]:
    entries = history.get("entries") or []
    cursor = history.get("cursor", -1)
    return list(entries[: max(cursor + 1, 0)])


def _preserve_redone_tail(
    base_entries: list[dict[str, Any]],
    base_tail_ids: set[str],
    writer_entries: list[dict[str, Any]],
    other_active: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Keep base redo-tail entries that the other side redid when this side truncated them."""
    writer_ids = {e["id"] for e in writer_entries}
    redone_by_id = {
        e["id"]: e for e in other_active if e["id"] in base_tail_ids and e["id"] not in writer_ids
    }
    if not redone_by_id:
        return writer_entries
    base_ids = {e["id"] for e in base_entries}
    writer_by_id = {e["id"]: e for e in writer_entries}
    kept_in_base_order = [
        writer_by_id[e["id"]] if e["id"] in writer_by_id else redone_by_id[e["id"]]
        for e in base_entries
        if e["id"] in writer_by_id or e["id"] in redone_by_id
    ]
    added = [e for e in writer_entries if e["id"] not in base_ids]
    return kept_in_base_order + added


def _resolve_idle_history_cursor(
    base: dict[str, Any],
    ours: dict[str, Any],
    theirs: dict[str, Any],
    kept: list[dict[str, Any]],
    base_ids: set[str],
    ours_active_ids: set[str],
    theirs_active_ids: set[str],
    conflicts: list[str],
) -> tuple[list[dict[str, Any]], int]:
    """Resolve entries and cursor when neither side added an active entry."""
    chosen = _merge(
        _cursor_id(base),
        _cursor_id(ours),
        _cursor_id(theirs),
        HISTORY_CURSOR_CONFLICT,
        conflicts,
    )
    ours_inactive_new = [
        e
        for e in (ours.get("entries") or [])
        if e["id"] not in base_ids and e["id"] not in ours_active_ids
    ]
    theirs_inactive_new = [
        e
        for e in (theirs.get("entries") or [])
        if e["id"] not in base_ids and e["id"] not in theirs_active_ids
    ]
    at_kept_end = chosen is None or (bool(kept) and kept[-1]["id"] == chosen)
    if (
        at_kept_end
        and theirs_inactive_new
        and not ours_inactive_new
        and chosen == _cursor_id(theirs)
    ):
        entries = kept + theirs_inactive_new
    elif (
        at_kept_end and ours_inactive_new and not theirs_inactive_new and chosen == _cursor_id(ours)
    ):
        entries = kept + ours_inactive_new
    else:
        entries = kept
    ids = [e["id"] for e in entries]
    if chosen is None:
        cursor = -1
    elif chosen in ids:
        cursor = ids.index(chosen)
    else:
        cursor = len(entries) - 1
    return entries, cursor


def _merge_history(
    base: dict[str, Any],
    ours: dict[str, Any],
    theirs: dict[str, Any],
    conflicts: list[str],
) -> dict[str, Any]:
    """Union both sides' undo entries; new ones go after the shared ones, oldest first.

    The cursor lands on the newest entry when either side added an active entry
    (the caller records the merged state right after); inactive redo-tail entries
    added and undone on one side are dropped once either side adds an active entry
    so linear undo history never resurrects an undone edit. Otherwise the cursor
    follows whichever side moved it.

    Conflicts (``history.lineage``) when one side added active entries while the
    other pruned or truncated the base cursor entry. Pure cursor moves (undo/redo
    that keep the base entry) truncate any undone redo tail before appending new
    active entries and keep any base redo-tail entries the other side redid.
    """
    base_entries = base.get("entries") or []
    ours_entries = ours.get("entries") or []
    theirs_entries = theirs.get("entries") or []
    base_ids = {e["id"] for e in base_entries}
    ours_active = _active_entries(ours)
    theirs_active = _active_entries(theirs)
    ours_active_ids = {e["id"] for e in ours_active}
    theirs_active_ids = {e["id"] for e in theirs_active}
    ours_added_any = any(e["id"] not in base_ids for e in ours_entries)
    theirs_added_any = any(e["id"] not in base_ids for e in theirs_entries)
    ours_added_active = any(e["id"] not in base_ids for e in ours_active)
    theirs_added_active = any(e["id"] not in base_ids for e in theirs_active)
    if (ours_added_active and not history_has_base_id(base, theirs)) or (
        theirs_added_active and not history_has_base_id(base, ours)
    ):
        conflicts.append(HISTORY_LINEAGE_CONFLICT)

    base_cursor = base.get("cursor", -1)
    base_prefix_ids = {e["id"] for e in base_entries[: max(base_cursor + 1, 0)]}
    base_tail_ids = base_ids - base_prefix_ids

    ours_for_merge = (
        _preserve_redone_tail(base_entries, base_tail_ids, ours_entries, theirs_active)
        if ours_added_any and history_has_base_id(base, theirs)
        else ours_entries
    )
    theirs_for_merge = (
        _preserve_redone_tail(base_entries, base_tail_ids, theirs_entries, ours_active)
        if theirs_added_any and history_has_base_id(base, ours)
        else theirs_entries
    )

    entries = _merge(
        base_entries,
        ours_for_merge,
        theirs_for_merge,
        "history.entries",
        conflicts,
    )
    kept = [e for e in entries if e["id"] in base_ids]
    if (
        ours_added_active
        and not descends_from_base(base, theirs)
        and history_has_base_id(base, theirs)
    ):
        kept = [e for e in kept if e["id"] in theirs_active_ids]
    if (
        theirs_added_active
        and not descends_from_base(base, ours)
        and history_has_base_id(base, ours)
    ):
        kept = [e for e in kept if e["id"] in ours_active_ids]
    active_new_ids = (ours_active_ids | theirs_active_ids) - base_ids
    active_new = sorted(
        (e for e in entries if e["id"] in active_new_ids),
        key=lambda e: e.get("created_at") or "",
    )
    if active_new:
        entries = kept + active_new
        cursor = len(entries) - 1
    else:
        entries, cursor = _resolve_idle_history_cursor(
            base, ours, theirs, kept, base_ids, ours_active_ids, theirs_active_ids, conflicts
        )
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


_T = TypeVar("_T")
_IMMUTABLE_ATOMS = (str, int, float, bool, bytes, type(None))


def _values_differ_or_share_mutable(cur: object, new: object) -> bool:
    """True when ``cur != new``, or both reference the same mutable object."""
    return bool(cur != new) or (cur is new and not isinstance(cur, _IMMUTABLE_ATOMS))


def _adopt_element_list(
    cur_items: Sequence[_T], new_items: Sequence[_T], memo: dict[int, Any]
) -> tuple[list[_T], bool]:
    """Adopt ``new_items`` keeping non-aliased equal items from ``cur_items``."""
    deepcopy = copy.deepcopy
    if cur_items is new_items:
        return [deepcopy(item, memo) for item in new_items], True
    cur_len = len(cur_items)
    new_len = len(new_items)
    if cur_len == new_len:
        out: list[_T] = []
        append = out.append
        changed = False
        for cur, new in zip(cur_items, new_items, strict=True):
            if cur is not new and cur == new:
                append(cur)
            else:
                changed = True
                append(deepcopy(new, memo))
        return out, changed
    prefix = 0
    limit = min(cur_len, new_len)
    while prefix < limit:
        cur = cur_items[prefix]
        new = new_items[prefix]
        if cur is new or cur != new:
            break
        prefix += 1
    cur_end = cur_len
    new_end = new_len
    while cur_end > prefix and new_end > prefix:
        cur = cur_items[cur_end - 1]
        new = new_items[new_end - 1]
        if cur is new or cur != new:
            break
        cur_end -= 1
        new_end -= 1
    return [
        *cur_items[:prefix],
        *(deepcopy(item, memo) for item in new_items[prefix:new_end]),
        *cur_items[cur_end:],
    ], True


def _copy_model_shell_without_field(
    source: _ModelT, field_name: str, replacement: object, memo: dict[int, Any]
) -> _ModelT:
    shell = source.model_copy(update={field_name: []})
    copied = copy.deepcopy(shell, memo)
    object.__setattr__(copied, "__pydantic_fields_set__", set(source.__pydantic_fields_set__))
    copied.__dict__[field_name] = replacement
    memo[id(source)] = copied
    return copied


def _adopt_timeline_section(
    cur_tl: TimelineSection, new_tl: TimelineSection, memo: dict[int, Any]
) -> TimelineSection | None:
    if cur_tl is new_tl:
        return copy.deepcopy(new_tl, memo)
    adopted_clips, clips_changed = _adopt_element_list(cur_tl.clips, new_tl.clips, memo)
    other_changed = any(
        _values_differ_or_share_mutable(getattr(cur_tl, fname), getattr(new_tl, fname))
        for fname in TimelineSection.model_fields
        if fname != "clips"
    )
    if not clips_changed and not other_changed:
        return None
    clips_out = adopted_clips if clips_changed else list(cur_tl.clips)
    return _copy_model_shell_without_field(new_tl, "clips", clips_out, memo)


def _adopt_single_transcript(
    cur_tr: Transcript, new_tr: Transcript, memo: dict[int, Any]
) -> Transcript:
    if cur_tr is new_tr:
        return copy.deepcopy(new_tr, memo)
    adopted_words, words_changed = _adopt_element_list(cur_tr.words, new_tr.words, memo)
    meta_changed = any(
        _values_differ_or_share_mutable(getattr(cur_tr, fname), getattr(new_tr, fname))
        for fname in Transcript.model_fields
        if fname != "words"
    )
    if not words_changed and not meta_changed:
        return cur_tr
    if not words_changed:
        words_out: list[Any] = (
            cur_tr.words.copy_preserving_memo()
            if isinstance(cur_tr.words, TranscriptWords)
            else list(cur_tr.words)
        )
    elif isinstance(new_tr.words, TranscriptWords):
        words_out = TranscriptWords(adopted_words)
    else:
        words_out = adopted_words
    return _copy_model_shell_without_field(new_tr, "words", words_out, memo)


def _adopt_combined_transcript(
    cur_cb: CombinedTranscript | None,
    new_cb: CombinedTranscript | None,
    memo: dict[int, Any],
) -> CombinedTranscript | None:
    if cur_cb is new_cb:
        return None if new_cb is None else copy.deepcopy(new_cb, memo)
    if cur_cb is None or new_cb is None:
        return None if new_cb is None else copy.deepcopy(new_cb, memo)
    adopted_utts, utts_changed = _adopt_element_list(cur_cb.utterances, new_cb.utterances, memo)
    if not utts_changed:
        return cur_cb
    utts_out: list[Any] = (
        CombinedUtterances(adopted_utts)
        if isinstance(new_cb.utterances, CombinedUtterances)
        else adopted_utts
    )
    return _copy_model_shell_without_field(new_cb, "utterances", utts_out, memo)


def _adopt_transcripts_section(
    cur_td: TranscriptsSection, new_td: TranscriptsSection, memo: dict[int, Any]
) -> TranscriptsSection | None:
    if cur_td is new_td:
        return copy.deepcopy(new_td, memo)
    cur_by_key: dict[tuple[str, str | None], Transcript] = {}
    for tr in cur_td.per_track:
        cur_by_key.setdefault(tr.key, tr)
    new_keys = {tr.key for tr in new_td.per_track}
    unique_keys = len(cur_by_key) == len(cur_td.per_track) and len(new_keys) == len(
        new_td.per_track
    )
    adopted_tracks: list[Transcript] = []
    used_cur_ids: set[int] = set()
    for idx, new_tr in enumerate(new_td.per_track):
        cur_tr = (
            cur_by_key.pop(new_tr.key, None)
            if unique_keys
            else (cur_td.per_track[idx] if idx < len(cur_td.per_track) else None)
        )
        if cur_tr is None or id(cur_tr) in used_cur_ids:
            adopted_tracks.append(copy.deepcopy(new_tr, memo))
        else:
            used_cur_ids.add(id(cur_tr))
            adopted_tracks.append(_adopt_single_transcript(cur_tr, new_tr, memo))
    adopted_cb = _adopt_combined_transcript(cur_td.combined, new_td.combined, memo)
    same_tracks = len(adopted_tracks) == len(cur_td.per_track) and all(
        a is b for a, b in zip(adopted_tracks, cur_td.per_track, strict=True)
    )
    if same_tracks and adopted_cb is cur_td.combined:
        return None
    copied_td = new_td.model_copy()
    copied_td.__dict__["per_track"] = adopted_tracks
    copied_td.__dict__["combined"] = adopted_cb
    memo[id(new_td)] = copied_td
    return copied_td


_ModelT = TypeVar("_ModelT", bound=BaseModel)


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
    if not keeps_source:
        for name in type(target).model_fields:
            value = getattr(source, name)
            if getattr(target, name) != value:
                setattr(target, name, value)
        return
    memo: dict[int, Any] = {}
    for name in type(target).model_fields:
        value = getattr(source, name)
        if name == "timeline":
            adopted_tl = _adopt_timeline_section(target.timeline, value, memo)
            if adopted_tl is not None:
                target.timeline = adopted_tl
            continue
        if name == "transcript_data":
            adopted_td = _adopt_transcripts_section(target.transcript_data, value, memo)
            if adopted_td is not None:
                target.transcript_data = adopted_td
            continue
        current = getattr(target, name)
        if _values_differ_or_share_mutable(current, value):
            setattr(target, name, copy.deepcopy(value, memo))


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
