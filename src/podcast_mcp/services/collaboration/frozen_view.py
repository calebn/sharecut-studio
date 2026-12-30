"""The frozen review view: pinned Viewer and Commenter guests see the timeline they hear (#3605).

``ReviewService.publish`` freezes a guest-sanitized ProjectView beside ``mix.wav`` as
``timeline.json`` (``review_versions.version_timeline_snapshot`` reads it). This module
decides who is served it, slices it by projection, and shapes the document-plane frames
a frozen guest may still receive. Unpinned links, Editors and the host stay live (#5315).
A pinned version whose timeline is missing, unreadable or invalid is refused with the
coded 409 ``frozen_review_view_unavailable``.
"""

from __future__ import annotations

import logging
import os
import threading
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from podcast_mcp.engines.heard_audio import heard_spans, premix_matches_timeline
from podcast_mcp.engines.play_audit import premix_path
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.collaboration.guest_transcript_rows import guest_transcript
from podcast_mcp.services.collaboration.review_versions import (
    REVIEW_ARTIFACTS_RELDIR,
    TIMELINE_SNAPSHOT_FORMAT,
    TIMELINE_SNAPSHOT_NAME,
    TimelineSnapshot,
    get_version,
    read_review_timeline_snapshot,
)
from podcast_mcp.services.collaboration.share_capabilities import (
    ReviewRole,
    review_role_for_capabilities,
)
from podcast_mcp.services.collaboration.transcript_words import fixed_clock
from podcast_mcp.services.document_sync import ViewProjection
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation, project_ref

log = logging.getLogger(__name__)

FROZEN_CODE = "frozen_review_view"
UNAVAILABLE_CODE = "frozen_review_view_unavailable"

_FROZEN_ROLES = frozenset({ReviewRole.VIEWER, ReviewRole.COMMENTER})

# Keys the snapshot never holds: comments are live, history is the live head.
_LIVE_ONLY_KEYS = ("comments", "history")

# One table: ProjectView keys a projection takes from the frozen view. ``FULL`` and
# ``SHELL`` take everything; DETAIL carries hydration flags only (guest audience).
_FRESHNESS = ("tracks", "render_status")
PROJECTION_KEYS: Mapping[ViewProjection, tuple[str, ...]] = {
    ViewProjection.TRACKS: ("tracks",),
    ViewProjection.CLIPS: ("clips", *_FRESHNESS),
    ViewProjection.FX: ("effects_by_track", *_FRESHNESS),
    ViewProjection.ENVELOPES: ("envelopes", *_FRESHNESS),
    ViewProjection.MIX: _FRESHNESS,
    ViewProjection.TRANSCRIPT_AUDIO: ("clips", *_FRESHNESS),
}

_NO_WORDS_HYDRATION = {"transcript_words": False, "history_groups": False}

# What a frozen guest's document event keeps: sequence, comments and head bookkeeping.
# Never ``project``, ``patch``, ``delta`` or the guest delta that rides beside them.
_EVENT_SNAPSHOT_KEYS = (
    "server_seq",
    "state_token",
    "comments",
    "history",
    "file",
    "file_before",
    "resync",
)

_PRIVATE_EVENT_KEYS = frozenset({"_history_owners", "_hidden_edit_ids"})

_CACHE_SIZE = 8
_cache: OrderedDict[tuple[str, str], tuple[tuple[int, int, int, int], TimelineSnapshot]] = (
    OrderedDict()
)
_cache_lock = threading.Lock()


def build_timeline_snapshot(dumped: Mapping[str, Any], project: EpisodeProject) -> TimelineSnapshot:
    """The sidecar body for a FULL guest-audience dump: sanitized, superset of words."""
    from podcast_mcp.services.collaboration.share_capabilities import GuestWords
    from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_project_view
    from podcast_mcp.services.media import plan_review_picture

    view = dict(sanitize_guest_project_view(dict(dumped), words=GuestWords.SELECTABLE))
    for key in _LIVE_ONLY_KEYS:
        view.pop(key, None)
    transcript = view.get("transcript")
    if isinstance(transcript, dict) and "words" in transcript:
        view["transcript"] = {**transcript, "words": fixed_clock(transcript["words"])}
    rs = view.get("render_status")
    if isinstance(rs, dict) and isinstance(rs.get("premix"), dict):
        premix = dict(rs["premix"])
        premix["rebuilding"] = False
        premix.pop("rebuilding_until", None)
        view["render_status"] = {**rs, "premix": premix}
    # Stored without cameras too: an absent plan means an older version, which shows the live edit.
    picture = plan_review_picture(project, captions=True).to_json()
    heard = heard_spans(project)
    return TimelineSnapshot(
        format=TIMELINE_SNAPSHOT_FORMAT, view=view, picture=picture, heard=heard, drawn=heard
    )


def verified_premix_stamp(ws: Any) -> FileStamp | None:
    if not premix_matches_timeline(ws.project, ws.effective_config()):
        return None
    return file_stamp(premix_path(ws.project))


def only_verified_spans(
    snapshot: TimelineSnapshot, ws: Any, staged: FileStamp | None
) -> TimelineSnapshot:
    if staged is None or verified_premix_stamp(ws) != staged:
        snapshot.pop("heard", None)
    return snapshot


def is_frozen_role(caps: Sequence[str] | None) -> bool:
    return review_role_for_capabilities(list(caps or [])) in _FROZEN_ROLES


def is_pinned_frozen(row: Mapping[str, Any]) -> bool:
    """Viewer and Commenter links pinned to a version; unpinned links are served live."""
    return is_frozen_role(row.get("capabilities")) and not row.get("follow_latest")


class _ProjectHolder:
    """Minimal read-only workspace stand-in carrying the reloaded ``EpisodeProject``."""

    __slots__ = ("project",)

    def __init__(self, project: Any) -> None:
        self.project = project


class ShareFrozenState:
    """Thread-safe dynamic frozen/paused evaluator for one guest socket.

    True while a pinned Viewer/Commenter is frozen OR an unpinned live share is paused.
    Re-stats the pinned version's ``timeline.json`` whenever the project file moves.
    Never mutates the caller's ``ProjectWorkspace``.
    """

    def __init__(self, row: Mapping[str, Any], ws: Any) -> None:
        self._base_row = dict(row)
        self._token = str(row.get("token") or "")
        self._project_path = ws.path
        self._workspace = project_ref(ws.project)
        self._frozen_role = is_pinned_frozen(row)
        self._is_unpinned_review = (
            str(row.get("kind") or "review") == "review"
            and bool(row.get("follow_latest"))
            and not bool(row.get("deliver_listen"))
        )
        self._paused = bool(row.get("paused"))
        self._lock = threading.Lock()
        self._cached_rev: Any = None
        self._cached_holder = _ProjectHolder(ws.project)

    def is_frozen(self) -> bool:
        if self._frozen_role:
            return self._is_pinned_frozen_now()
        if self._is_unpinned_review:
            return self._is_paused_now()
        return False

    def _is_paused_now(self) -> bool:
        """The last answer stands while the registry can't give one: a pause hides live edits."""
        from podcast_mcp.services.collaboration.share_pause import is_token_paused_live

        try:
            self._paused = is_token_paused_live(self._token)
        except Exception:
            log.debug("paused state check failed for token", exc_info=True)
        return self._paused

    def _is_pinned_frozen_now(self) -> bool:
        try:
            with operation(self._workspace), self._lock:
                return frozen_snapshot_for(self._base_row, self._current()) is not None
        except (CodedValueError, OSError, KeyError, ValueError, RuntimeError):
            # Damaged timeline or project read errors fail closed for frozen roles.
            return True

    def _current(self) -> _ProjectHolder:
        """The project as saved, read again when its file changed. Call under the lock."""
        from podcast_mcp.project.io import open_project
        from podcast_mcp.util.project_state import file_revision

        rev = file_revision(self._project_path)
        if rev != self._cached_rev:
            _, project = open_project(self._project_path)
            self._cached_rev = rev
            self._cached_holder = _ProjectHolder(project)
        return self._cached_holder

    def _paused_row(self) -> Mapping[str, Any]:
        return self._base_row if self._frozen_role else {**self._base_row, "paused": True}

    def _allowed_version_id(self) -> str:
        row = self._paused_row()
        with operation(self._workspace), self._lock:
            return served_version_id(row, self._current())

    def private_comment_ids(self) -> frozenset[str] | None:
        from podcast_mcp.services.collaboration.guest_scope import host_only_comment_ids

        try:
            with operation(self._workspace), self._lock:
                return host_only_comment_ids(self._current().project)
        except (CodedValueError, OSError, KeyError, ValueError, RuntimeError):
            log.warning("Private comments unknown; guests get no comments", exc_info=True)
            return None

    def shown_event(self, event: Mapping[str, Any]) -> Mapping[str, Any]:
        """:func:`frozen_guest_event`, its comments at the seconds of the timeline shown here."""
        try:
            allowed: str | None = self._allowed_version_id()
        except (CodedValueError, OSError, KeyError, ValueError, RuntimeError):
            allowed = None
        out = frozen_guest_event(event, allowed_version_id=allowed)
        snap = out.get("snapshot")
        if not isinstance(snap, Mapping) or not {"comments", "history"} & snap.keys():
            return out
        try:
            return {**out, "snapshot": self._shown_snapshot(snap)}
        except (CodedValueError, OSError, KeyError, ValueError, RuntimeError):
            # The page learns on its own that the timeline it shows is gone.
            log.debug("comments could not be placed in the frozen timeline", exc_info=True)
            return out

    def _shown_snapshot(self, live: Mapping[str, Any]) -> Mapping[str, Any]:
        from podcast_mcp.services.collaboration.share_pause import snapshot_for_share

        row = self._paused_row()
        with operation(self._workspace), self._lock:
            holder = self._current()
            snapshot = snapshot_for_share(row, holder)
            shown = dict(live)
            if "comments" in live:
                shown["comments"] = frozen_comments_for_share(row, holder, snapshot)
            if "history" in live and snapshot is not None:
                shown["history"] = shown_history(live["history"], snapshot)
            return shown


def frozen_snapshot_for(row: Mapping[str, Any], ws: Any) -> TimelineSnapshot | None:
    """The frozen timeline this share row is served, or None for live.

    Pinned Viewer and Commenter links require an available version and a readable, valid
    snapshot. Otherwise raise the coded ``frozen_review_view_unavailable``. The returned
    dict is shared: callers must not mutate it.
    """
    if not is_pinned_frozen(row):
        return None
    version_id = str(row.get("review_version_id") or "")
    project = ws.project
    try:
        get_version(project, version_id)
    except KeyError:
        raise frozen_review_unavailable() from None
    return require_frozen_timeline(project_ref(project), version_id)


def require_frozen_timeline(
    workspace_ref: WorkspaceRef | Path, version_id: str
) -> TimelineSnapshot:
    """Require the published snapshot of a resolved version in its admitted workspace."""
    if not version_id:
        raise frozen_review_unavailable()
    with operation(workspace_ref) as workspace:
        snapshot = cached_timeline_snapshot(
            workspace, workspace.path / REVIEW_ARTIFACTS_RELDIR / version_id
        )
    if snapshot is None:
        raise frozen_review_unavailable()
    return snapshot


def cached_timeline_snapshot(workspace: WorkspaceRef, directory: Path) -> TimelineSnapshot | None:
    """The snapshot in *directory* of an admitted workspace, parsed once per file revision.

    None for an absent or damaged file. The dict is shared: callers must not mutate it.
    """
    path = directory / TIMELINE_SNAPSHOT_NAME
    try:
        st = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    key = file_stamp(st).revision
    cache_key = (workspace.generation, str(path))
    with _cache_lock:
        hit = _cache.get(cache_key)
        if hit is not None and hit[0] == key:
            _cache.move_to_end(cache_key)
            return hit[1]
    snapshot = read_review_timeline_snapshot(directory)
    if snapshot is None:
        return None
    with _cache_lock:
        _cache[cache_key] = (key, snapshot)
        _cache.move_to_end(cache_key)
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return snapshot


def frozen_review_unavailable() -> CodedValueError:
    return CodedValueError(
        "The published timeline of this version cannot be read.",
        code=UNAVAILABLE_CODE,
    )


def refuse_if_frozen(row: Mapping[str, Any], ws: Any, what: str) -> None:
    """Refuse a live-timeline action for a guest who is served the frozen version."""
    if frozen_snapshot_for(row, ws) is not None:
        raise CodedPermissionError(
            f"{what} is not available on a published version; ask the host for the latest.",
            code=FROZEN_CODE,
        )


# Projections that carry the live history head and the live comments.
LIVE_HISTORY = frozenset({ViewProjection.FULL, ViewProjection.SHELL})
LIVE_COMMENTS = LIVE_HISTORY | {ViewProjection.COMMENTS}


def refuse_frozen_command(
    row: Mapping[str, Any], ws: Any, command_type: str, caps: Sequence[str] | None
) -> None:
    """Refuse a document command when the link is pinned frozen or host-paused."""
    from podcast_mcp.services.collaboration.share_pause import refuse_if_paused
    from podcast_mcp.services.document_sync import document_command_types_for_caps

    if command_type in document_command_types_for_caps(list(caps or [])):
        refuse_if_frozen(row, ws, "Editing or suggesting")
        refuse_if_paused(row, "Editing or suggesting")


def frozen_projection(snapshot: Mapping[str, Any], projection: ViewProjection) -> Mapping[str, Any]:
    """The frozen slice for *projection*; ``comments`` and ``history`` are the caller's.

    Mirrors ``dump_project_projection`` for a guest: patches carry only their own keys.
    """
    view: Mapping[str, Any] = snapshot["view"]
    if projection is ViewProjection.FULL:
        return dict(view)
    if projection is ViewProjection.SHELL:
        out = dict(view)
        out["transcript"] = guest_transcript(out.get("transcript"))
        meta = dict(out.get("meta") or {})
        meta["hydration"] = dict(_NO_WORDS_HYDRATION)
        out["meta"] = meta
        return out
    if projection is ViewProjection.COMMENTS:
        return {}
    if projection in (ViewProjection.DETAIL, ViewProjection.TRANSCRIPT_AUDIO):
        out = {"meta": {"hydration": dict(_NO_WORDS_HYDRATION)}}
    else:
        out = {}
    for key in PROJECTION_KEYS.get(projection, ()):
        if key in view:
            out[key] = view[key]
    return out


def served_version_id(row: Mapping[str, Any], ws: Any) -> str:
    """The single review version id a pinned or paused guest share can actually open."""
    if is_pinned_frozen(row):
        return str(row.get("review_version_id") or "")
    from podcast_mcp.services.collaboration.share_pause import is_share_paused, paused_meta_for

    if is_share_paused(row):
        meta = paused_meta_for(row, ws)
        if meta is not None:
            return str(meta.get("review_version_id") or "")
    return str(row.get("review_version_id") or "")


def sanitize_frozen_comment(comment: Any, allowed_version_id: str | None) -> Any:
    """Strip ``review_version_id`` from *comment* when it names an unreachable version."""
    if not isinstance(comment, Mapping):
        return comment
    vid = comment.get("review_version_id")
    if not vid or (allowed_version_id is not None and vid == allowed_version_id):
        return comment
    return {**comment, "review_version_id": None}


def _sanitize_comments_value(comments: Any, allowed_version_id: str | None) -> Any:
    if not isinstance(comments, list):
        return comments
    return [sanitize_frozen_comment(c, allowed_version_id) for c in comments]


def sanitize_frozen_comments(
    comments: Sequence[dict[str, Any]], allowed_version_id: str | None
) -> list[dict[str, Any]]:
    """Return projected *comments* with unreachable ``review_version_id`` values cleared."""
    return [sanitize_frozen_comment(c, allowed_version_id) for c in comments]


def frozen_comments_for_share(
    row: Mapping[str, Any], ws: Any, snapshot: Mapping[str, Any] | None
) -> list[dict[str, Any]]:
    """Project guest comments onto *snapshot*, clearing unreachable ``review_version_id`` values."""
    from podcast_mcp.services.collaboration.guest_scope import guest_comments_for_view, heard_view

    comments = guest_comments_for_view(ws.project, heard_view(snapshot))
    if snapshot is None:
        return comments
    return sanitize_frozen_comments(comments, served_version_id(row, ws))


def shown_history(history: Any, snapshot: Mapping[str, Any]) -> Mapping[str, Any]:
    """The live *history* at the step that the timeline of *snapshot* is of, when it says so.

    The page sends that step along with the times it reads in that timeline.
    """
    return {**(history if isinstance(history, Mapping) else {}), **snapshot.get("head", {})}


def frozen_document_snapshot(
    snapshot: Mapping[str, Any],
    projection: str,
    comments_snapshot: Mapping[str, Any],
    *,
    allowed_version_id: str | None = None,
) -> Mapping[str, Any]:
    """A ``document_snapshot`` whose project or patch is the frozen view.

    *comments_snapshot* is the live ``comments`` projection (sequence, comments, history
    wire), so command sequencing and live comments keep working.
    """
    # The live version can be one that this guest is not to hear of.
    out = {k: v for k, v in comments_snapshot.items() if k != "active_version_id"}
    out["history"] = shown_history(out.get("history"), snapshot)
    if "comments" in out:
        out["comments"] = _sanitize_comments_value(out["comments"], allowed_version_id)
    history = out["history"]
    view: Mapping[str, Any] = snapshot["view"]
    if projection == ViewProjection.DETAIL.value:
        out["patch"] = {
            "transcript": view.get("transcript"),
            "history": history,
            "meta": {"hydration": {"transcript_words": True, "history_groups": True}},
        }
        return out
    shape = ViewProjection.FULL if projection == ViewProjection.FULL.value else ViewProjection.SHELL
    project = dict(frozen_projection(snapshot, shape))
    project["history"] = history
    project["comments"] = out.get("comments", [])
    out["project"] = project
    out.pop("patch", None)
    return out


def frozen_guest_event(
    event: Mapping[str, Any], *, allowed_version_id: str | None = None
) -> Mapping[str, Any]:
    """A live document event reduced for a frozen guest (WS pump).

    The live ``project``, ``patch`` and ``delta`` (and the guest delta beside them) are
    dropped whole, as is every private key outside ``_PRIVATE_EVENT_KEYS``; sequence,
    comments and head bookkeeping stay. When a delta event
    carried live comment changes in ``_frozen_snapshot``, promote that comments view so
    pinned/frozen guests still receive live comments without any timeline delta.
    """
    out = {k: v for k, v in event.items() if not k.startswith("_") or k in _PRIVATE_EVENT_KEYS}
    snap = event.get("_frozen_snapshot")
    if not isinstance(snap, dict):
        snap = out.get("snapshot")
    if isinstance(snap, dict):
        filtered = {k: snap[k] for k in _EVENT_SNAPSHOT_KEYS if k in snap}
        if "comments" in filtered:
            filtered["comments"] = _sanitize_comments_value(
                filtered["comments"], allowed_version_id
            )
        out["snapshot"] = filtered
    return out
