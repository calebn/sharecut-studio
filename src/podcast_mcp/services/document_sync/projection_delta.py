from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping, Sequence
from difflib import SequenceMatcher
from typing import Any, Final

from podcast_mcp.services.document_sync.results import (
    InsertedUtterance,
    ListDelta,
    SpliceOp,
    UtteranceTextLiteral,
    UtteranceTextSpan,
)
from podcast_mcp.util.coded_error import CodedValueError

DELTA_MAX = 2 * 1024 * 1024

ROOTS = frozenset(
    [
        "project_path",
        "meta",
        "timeline_duration_sec",
        "tracks",
        "clips",
        "chapters",
        "pending_edits",
        "session_suggestions",
        "edit_boundaries",
        "applied_edits",
        "effects_by_track",
        "envelopes",
        "social_clips",
        "comments",
        "render_status",
        "edit_impact",
        "history",
        "transcript",
        "deliver_skip",
        "deliver_empty",
        "video",
    ]
)
LISTS = frozenset(
    [
        "tracks",
        "chapters",
        "pending_edits",
        "session_suggestions",
        "edit_boundaries",
        "envelopes",
        "social_clips",
        "comments",
    ]
)
GROUPS = {
    "clips": ("tracks",),
    "applied_edits": ("records",),
    "effects_by_track": (),
    "render_status": ("tracks", "invalidations"),
    "edit_impact": ("segments",),
    "history": ("groups", "entries"),
    "transcript": ("utterances", "words"),
    "video": ("shots",),
}
COLLECTIONS = LISTS | frozenset(
    [
        "clip_rows",
        "effect_rows",
        "render_tracks",
        "invalidations",
        "impact_segments",
        "history_groups",
        "history_entries",
        "utterances",
        "applied_records",
        "program_shots",
    ]
)
PARENTS = {
    "clip_rows": "clips",
    "effect_rows": "effects_by_track",
    "render_tracks": "render_status",
    "invalidations": "render_status",
    "impact_segments": "edit_impact",
    "history_groups": "history",
    "history_entries": "history",
    "utterances": "transcript",
    "applied_records": "applied_edits",
    "program_shots": "video",
    "words": "transcript",
}
MEMBERS = {
    "records": "applied_records",
    "invalidations": "invalidations",
    "segments": "impact_segments",
    "groups": "history_groups",
    "entries": "history_entries",
    "utterances": "utterances",
    "words": "words",
    "shots": "program_shots",
}


Section = tuple[str, str | None]
"""A section's name and, for rows kept per track, the track."""

WORDS: Section = ("words", None)
ROWS: Section = ("utterances", None)


class _Mixed:
    """Equal to no section, so a delta sends the section whole."""


MIXED: Final = _Mixed()
"""What pages hold of a section when they do not all hold the same."""


def root_of(section: Section) -> str:
    return PARENTS.get(section[0], section[0])


def split(view: Mapping[str, Any]) -> Mapping[Section, Any]:
    if set(view) - ROOTS:
        raise CodedValueError(
            f"Unknown projection fields: {set(view) - ROOTS}", code="projection_fields_unknown"
        )
    sections: dict[Section, Any] = {}
    for root, value in view.items():
        if root not in GROUPS or value is None:
            sections[(root, None)] = value
            continue
        if root == "effects_by_track":
            sections[(root, None)] = {}
            for key, rows in value.items():
                sections[("effect_rows", key)] = rows
            continue
        sections[(root, None)] = {k: v for k, v in value.items() if k not in GROUPS[root]}
        for member in GROUPS[root]:
            if member not in value:
                continue
            part = value[member]
            if member == "tracks":
                if root == "clips":
                    sections[("clips", None)]["tracks"] = {}
                    for key, rows in part.items():
                        sections[("clip_rows", key)] = rows
                else:
                    sections[("render_tracks", None)] = [
                        {"key": k, "value": v} for k, v in part.items()
                    ]
            else:
                sections[(MEMBERS[member], None)] = part
    return sections


_MEMBER_KEYS = {section: member for member, section in MEMBERS.items()}


def join(sections: Mapping[Section, Any]) -> Mapping[str, Any]:
    view: dict[str, Any] = {}
    for (name, _), value in sections.items():
        if name in PARENTS:
            continue
        if name in GROUPS and value is not None:
            value = {**value, "tracks": {}} if name == "clips" and "tracks" in value else {**value}
        view[name] = value
    for (name, parent), value in sections.items():
        if name not in PARENTS:
            continue
        root = view[PARENTS[name]]
        if name == "effect_rows":
            root[parent] = value
        elif name == "clip_rows":
            root["tracks"][parent] = value
        elif name == "render_tracks":
            root["tracks"] = {row["key"]: row["value"] for row in value}
        else:
            root[_MEMBER_KEYS[name]] = value
    return view


def oversized(ops: Sequence[Mapping[str, Any]]) -> bool:
    return len(json.dumps(ops, separators=(",", ":")).encode()) > DELTA_MAX


def fingerprint(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def match_key(section: str, row: dict[str, Any]) -> Any:
    if section == "utterances":
        return (row["track_id"], row.get("source_id"), row["start"], row["end"])
    if section == "envelopes":
        return (row["track_id"], row["parameter"])
    if section == "render_tracks":
        return row["key"]
    if section == "history_groups":
        if row.get("id") is not None:
            return ("snapshot", row["id"])
        if row.get("before_id") and row.get("after_id"):
            return ("mutation", row["before_id"], row["after_id"])
    if isinstance(row, dict) and row.get("id") is not None:
        return row["id"]
    return fingerprint(row)


def splice(before: Any, after: Any) -> SpliceOp:
    left = 0
    while left < min(len(before), len(after)) and before[left] == after[left]:
        left += 1
    right = 0
    while (
        right < min(len(before) - left, len(after) - left)
        and before[-1 - right] == after[-1 - right]
    ):
        right += 1
    return {
        "index": left,
        "delete": len(before) - left - right,
        "insert": after[left : len(after) - right if right else None],
    }


def row_update(
    section: str, before: Mapping[str, Any], after: Mapping[str, Any]
) -> Mapping[str, Any]:
    if section == "envelopes":
        return {
            "set": {k: v for k, v in after.items() if k != "points" and before.get(k) != v},
            "unset": [k for k in before if k not in after],
            "point_edits": list_delta("points", before.get("points", []), after.get("points", [])),
        }
    if section != "utterances":
        return {
            "set": {k: v for k, v in after.items() if k not in before or before[k] != v},
            "unset": [k for k in before if k not in after],
        }
    headers = {k: v for k, v in after.items() if k != "text" and before.get(k) != v}
    deleted = [k for k in before if k not in after]
    op: dict[str, Any] = {"set": headers, "unset": deleted}
    if before.get("text") != after.get("text"):
        # Wire indices count Unicode scalar values, not UTF-16 code units.
        op["text"] = splice(before.get("text", ""), after.get("text", ""))
    return op


def inserted_utterance(
    row: Mapping[str, Any], previous: Sequence[Mapping[str, Any]], text_budget: list[int]
) -> InsertedUtterance:
    text = row.get("text", "")
    text_ref: UtteranceTextLiteral | UtteranceTextSpan = {"literal": text}
    for index, prior in enumerate(previous):
        prior_text = prior.get("text", "")
        text_budget[0] -= len(prior_text)
        if text_budget[0] < 0:
            break
        offset = prior_text.find(text)
        if text and offset >= 0:
            text_ref = {"row": index, "index": offset, "count": len(text)}
            break
    return {"header": {k: v for k, v in row.items() if k != "text"}, "text": text_ref}


def list_delta(
    section: str, before: list[dict[str, Any]], after: list[dict[str, Any]]
) -> ListDelta:
    keys_before = [match_key(section, row) for row in before]
    keys_after = [match_key(section, row) for row in after]
    left = 0
    while left < min(len(keys_before), len(keys_after)) and keys_before[left] == keys_after[left]:
        left += 1
    right = 0
    while (
        right < min(len(keys_before) - left, len(keys_after) - left)
        and keys_before[-1 - right] == keys_after[-1 - right]
    ):
        right += 1
    old_end = len(before) - right
    new_end = len(after) - right
    codes = [("equal", 0, left, 0, left)]
    middle_before, middle_after = keys_before[left:old_end], keys_after[left:new_end]
    counts_before, counts_after = Counter(middle_before), Counter(middle_after)
    match_work = sum(count * counts_after[key] for key, count in counts_before.items())
    if match_work > 1_000_000:
        codes.append(("replace", left, old_end, left, new_end))
    else:
        matcher = SequenceMatcher(None, middle_before, middle_after, autojunk=False)
        codes.extend(
            (tag, i + left, j + left, x + left, y + left)
            for tag, i, j, x, y in matcher.get_opcodes()
        )
    codes.append(("equal", old_end, len(before), new_end, len(after)))
    text_budget = [2_000_000]
    splices: list[SpliceOp] = []
    updates: list[dict[str, Any]] = []
    for tag, i, j, x, y in codes:
        if tag == "equal":
            for a, b in zip(range(i, j), range(x, y), strict=True):
                if before[a] != after[b]:
                    update = row_update(section, before[a], after[b])
                    updates.append({"index": b, **update})
        else:
            inserted: list[Any] = (
                [inserted_utterance(row, before, text_budget) for row in after[x:y]]
                if section == "utterances"
                else after[x:y]
            )
            splices.append(
                {
                    "index": i,
                    "delete": j - i,
                    "insert": inserted,
                }
            )
    delta: ListDelta = {
        "before_count": len(before),
        "splices": splices,
        "updates": updates,
    }
    if section == "utterances":
        delta["row_encoding"] = "predecessor-spans"
    return delta


def diff_projection(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """The ops that turn *before* into *after*."""
    return diff_sections(split(before), split(after))


def diff_sections(old: Mapping[Section, Any], new: Mapping[Section, Any]) -> list[dict[str, Any]]:
    """The ops that turn *old* into *new*, for every section under a root that *new* has.

    A changed row sends its changed fields, not itself, and the words go only when a word
    or a row changed. A :data:`MIXED` old section is replaced whole.
    """
    send_words = any(old.get(k) != new.get(k) for k in (WORDS, ROWS))
    ops: list[dict[str, Any]] = []
    for key, value in new.items():
        if key == WORDS:
            if send_words:
                from podcast_mcp.services.collaboration import words_op

                ops.append(dict(words_op(old.get(key), value)))
            continue
        if key in old and old[key] == value:
            continue
        section, parent = key
        # The page keeps these by track id in an object, which has its own key order.
        whole = section == "render_tracks"
        if key in old and section in COLLECTIONS and not whole and old[key] is not MIXED:
            ops.append(
                {
                    "type": "rows",
                    "section": section,
                    "parent": parent,
                    **list_delta(section, old[key], value),
                }
            )
        else:
            ops.append({"type": "replace", "section": section, "parent": parent, "value": value})
    for section, parent in old.keys() - new.keys():
        root = root_of((section, parent))
        if (root, None) in new and (section, parent) != WORDS:
            ops.append({"type": "remove", "section": section, "parent": parent})
    return ops
