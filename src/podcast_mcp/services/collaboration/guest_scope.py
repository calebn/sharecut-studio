from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from podcast_mcp.edits.comment_versions import comments_in_version
from podcast_mcp.edits.comments import get_comment, list_comments
from podcast_mcp.edits.edit_reasons import GUEST_HOST_EDIT_REASON
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import agent_slug_of
from podcast_mcp.project.io import open_project
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError

log = logging.getLogger(__name__)

HELD_COMMAND_ROW = "command"
HOST_ONLY_EVENT_TYPE = "ExternalMutate"
HOST_ONLY_COMMANDS = frozenset(
    {
        "SetActiveReviewVersion",
        "ClearReviewApproval",
        "AssignRecordTrack",
        "OpenNetworkViewer",
        "RunPipeline",
        "WriteFeed",
        "ExportTranscript",
        "ExportSocialClips",
        "ExportAudio",
        "ExportPart",
        "ExportVideo",
        "TransferOriginals",
    }
)
"""Held commands whose summary names reviewers or host choices no share link reads."""
_MASKED_EVENT_TYPES = frozenset({"ProposeCommand", "SetAgentReview"}) | HOST_ONLY_COMMANDS

_GUEST_CUTAWAY_WORD_FIELDS = ("track_id", "source_id", "word_index", "text", "start", "end")


def guest_applied_row(row: Mapping[str, Any]) -> Mapping[str, Any]:
    params = row.get("params")
    if isinstance(params, Mapping) and params.get("command_type") in HOST_ONLY_COMMANDS:
        return {**row, "reason": GUEST_HOST_EDIT_REASON, "params": {}}
    return row


def hidden_from_guests(row: object) -> bool:
    if not isinstance(row, Mapping):
        return False
    return row.get("type") == HELD_COMMAND_ROW or agent_slug_of(row.get("author")) is not None


def hidden_edit_ids(project: EpisodeProject) -> frozenset[str]:
    return frozenset(
        e.id for e in project.edit_decisions if hidden_from_guests(e.model_dump(mode="json"))
    )


def host_only_comment_ids(project: EpisodeProject) -> frozenset[str] | None:
    from podcast_mcp.services.record import host_only_live_comment_ids
    from podcast_mcp.services.session_sync import sync_db_path

    ids = {c.id for c in project.comments if c.visibility == "hosts"}
    try:
        if sync_db_path(project).is_file():
            ids |= host_only_live_comment_ids(project)
    except (sqlite3.Error, CodedValueError, OSError, KeyError, ValueError, RuntimeError):
        log.warning("Private comments unknown; guests get no comments", exc_info=True)
        return None
    return frozenset(ids)


def without_host_only(project: EpisodeProject, comments: Any) -> Any:
    if not isinstance(comments, list):
        return comments
    private = host_only_comment_ids(project)
    if private is None:
        return []
    return [c for c in comments if not (isinstance(c, Mapping) and c.get("id") in private)]


def private_comment_ids(project_path: str | Path) -> frozenset[str] | None:
    try:
        return host_only_comment_ids(open_project(project_path)[1])
    except (CodedValueError, OSError, KeyError, ValueError, RuntimeError):
        log.warning("Private comments unknown; guests get no comments", exc_info=True)
        return None


def _is_private(row: object, private: frozenset[str]) -> bool:
    return isinstance(row, Mapping) and (
        row.get("visibility") == "hosts" or row.get("id") in private
    )


def _holds_private(node: object, private: frozenset[str]) -> bool:
    if isinstance(node, Mapping):
        return _is_private(node, private) or any(
            _holds_private(value, private) for value in node.values()
        )
    return isinstance(node, list) and any(_holds_private(item, private) for item in node)


def drop_private_comments(
    snapshot: Mapping[str, Any], private: frozenset[str] | None
) -> Mapping[str, Any]:
    delta = snapshot.get("delta")
    if isinstance(delta, Mapping):
        ops = [op for op in delta.get("operations", ()) if op.get("section") == "comments"]
        if ops and (private is None or _holds_private(ops, private)):
            return {"server_seq": snapshot.get("server_seq", 0), "resync": True}
    if private is None:
        out = dict(snapshot)
        if "comments" in out:
            out["comments"] = []
        for key in ("project", "patch"):
            if isinstance(out.get(key), Mapping) and "comments" in out[key]:
                out[key] = {**out[key], "comments": []}
        return out
    return _rewrite_snapshot_comments(
        snapshot,
        lambda rows: (
            [row for row in rows if not _is_private(row, private)]
            if isinstance(rows, list)
            else rows
        ),
    )


def refuse_unseen_comment(project: EpisodeProject, comment_id: object) -> None:
    private = host_only_comment_ids(project)
    if private is None or comment_id in private:
        raise CodedKeyError(f"comment not found: {comment_id}", code="comment_not_found")


def unlink_hidden_edits(comments: Any, hidden: frozenset[str]) -> Any:
    if not hidden or not isinstance(comments, list):
        return comments
    return [
        {**c, "edit_decision_id": None}
        if isinstance(c, Mapping) and c.get("edit_decision_id") in hidden
        else c
        for c in comments
    ]


def heard_view(snapshot: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """The published ``ProjectView`` of a frozen or paused link's snapshot; None on a live link."""
    return None if snapshot is None else snapshot["view"]


def step_read_at(snapshot: Mapping[str, Any] | None, times_head_id: str | None) -> str | None:
    """The step of History a guest read their times at; None for the seconds of *snapshot*.

    A page can still hold times from before its link was paused, or from an earlier pause.
    """
    if snapshot is None:
        return times_head_id
    taken_at = snapshot.get("head", {}).get("head_id")
    return None if taken_at in (None, times_head_id) else times_head_id


def guest_comments_for_view(
    project: EpisodeProject, heard: Mapping[str, Any] | None = None
) -> list[dict[str, Any]]:
    """The live comments, at the seconds of the *heard* view where the guest's link plays one."""
    comments = list_comments(project)
    if heard is not None:
        comments = comments_in_version(project, comments, heard)
    rows = without_host_only(project, [c.model_dump() for c in comments])
    return unlink_hidden_edits(rows, hidden_edit_ids(project))


def without_removed_tracks(
    project: EpisodeProject, track_ids: Sequence[str], heard: Mapping[str, Any]
) -> list[str]:
    """*track_ids* but the ones that only the *heard* view still has."""
    shown = {track["id"] for track in heard["tracks"]}
    return [tid for tid in track_ids if tid not in shown or project.track_by_id(tid)]


def posted_comment(
    project: EpisodeProject, posted: Mapping[str, Any], heard: Mapping[str, Any] | None
) -> Mapping[str, Any]:
    """A comment a guest just *posted*, at the seconds of the view they hear."""
    if heard is None:
        return posted
    [placed] = comments_in_version(project, [get_comment(project, posted["id"])], heard)
    return placed.model_dump()


def posted_reply(
    project: EpisodeProject, posted: Mapping[str, Any], heard: Mapping[str, Any] | None
) -> Mapping[str, Any]:
    """A reply a guest just *posted*, its typed times at the seconds of the view they hear."""
    if heard is None:
        return posted
    [placed] = comments_in_version(project, [get_comment(project, posted["comment_id"])], heard)
    mentions = [m for m in placed.time_mentions if m.reply_id == posted["reply"]["id"]]
    return {**posted, "time_mentions": [mention.model_dump() for mention in mentions]}


def _rewrite_snapshot_comments(
    snapshot: Mapping[str, Any], rewrite: Callable[[Any], Any]
) -> Mapping[str, Any]:
    out = dict(snapshot)
    if "comments" in out:
        out["comments"] = rewrite(out["comments"])
    for key in ("project", "patch"):
        if isinstance(out.get(key), Mapping) and "comments" in out[key]:
            out[key] = {**out[key], "comments": rewrite(out[key]["comments"])}
    return out


def unlink_hidden_edits_in_snapshot(snapshot: Mapping[str, Any], hidden: frozenset[str]) -> Any:
    return _rewrite_snapshot_comments(snapshot, lambda rows: unlink_hidden_edits(rows, hidden))


def unlink_edits(project: EpisodeProject, snapshot: Mapping[str, Any]) -> Any:
    shown = drop_private_comments(snapshot, host_only_comment_ids(project))
    return unlink_hidden_edits_in_snapshot(shown, hidden_edit_ids(project))


def guest_visible_project(project: EpisodeProject) -> EpisodeProject:
    hidden = hidden_edit_ids(project)
    private = host_only_comment_ids(project)
    seen = [e for e in project.edit_decisions if e.id not in hidden]
    comments = [
        c.model_copy(update={"edit_decision_id": None}) if c.edit_decision_id in hidden else c
        for c in project.comments
        if private is not None and c.id not in private
    ]
    editorial = project.editorial.model_copy(update={"edit_decisions": seen})
    review = project.review.model_copy(update={"comments": comments})
    return project.model_copy(update={"editorial": editorial, "review": review})


_EDIT_ROW_KEYS = frozenset({"pending_edits", "edit_decisions"})


def _collect_hidden_ids(node: Any, found: set[str]) -> None:
    if isinstance(node, Mapping):
        for key, value in node.items():
            if key in _EDIT_ROW_KEYS and isinstance(value, list):
                found.update(
                    str(row["id"]) for row in value if hidden_from_guests(row) and row.get("id")
                )
            else:
                _collect_hidden_ids(value, found)
    elif isinstance(node, list):
        for item in node:
            _collect_hidden_ids(item, found)


def _unlink_everywhere(node: Any, hidden: frozenset[str]) -> Any:
    if isinstance(node, Mapping):
        out = {k: _unlink_everywhere(v, hidden) for k, v in node.items()}
        if out.get("edit_decision_id") in hidden:
            out["edit_decision_id"] = None
        return out
    if isinstance(node, list):
        return [_unlink_everywhere(item, hidden) for item in node]
    return node


def unlink_hidden_in_event(event: Mapping[str, Any], known: frozenset[str] = frozenset()) -> Any:
    found = set(known)
    _collect_hidden_ids(event, found)
    return _unlink_everywhere(event, frozenset(found)) if found else dict(event)


def guest_event_type(command: Mapping[str, Any]) -> Any:
    command_type = command.get("type")
    if command_type in _MASKED_EVENT_TYPES or (
        command.get("role") == "agent" and command_type != "SystemMutation"
    ):
        return HOST_ONLY_EVENT_TYPE
    return command_type


def refuse_unseen_edit(project: EpisodeProject, edit_id: str) -> None:
    edit = next((e for e in project.edit_decisions if e.id == edit_id), None)
    if edit is not None and hidden_from_guests(edit.model_dump(mode="json")):
        raise CodedKeyError(f"pending edit not found: {edit_id}", code="edit_not_found")


def guest_edit_boundaries(boundaries: Any, *, cut_words: bool = False) -> list[dict[str, Any]]:
    if not isinstance(boundaries, list):
        return []
    out: list[dict[str, Any]] = []
    for boundary in boundaries:
        if not isinstance(boundary, dict):
            continue
        words = boundary.get("cutaway_word_ids")
        visible = [
            {key: word[key] for key in _GUEST_CUTAWAY_WORD_FIELDS}
            for word in (words if cut_words and isinstance(words, list) else [])
            if isinstance(word, dict)
            and word.get("suppressed", False) is False
            and all(key in word for key in _GUEST_CUTAWAY_WORD_FIELDS)
        ]
        out.append({**boundary, "cutaway_word_ids": visible})
    return out


def guest_unsure_words(entries: Any, *, cut_words: bool) -> list[Any]:
    return [
        {k: v for k, v in entry.items() if k != "unheard"} if isinstance(entry, dict) else entry
        for entry in entries
        if cut_words or not (isinstance(entry, dict) and entry.get("unheard"))
    ]
