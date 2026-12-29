"""Host and optional guest applied delta snapshot assembly for DocumentSyncService."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import Any, cast

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import Guest, SubmitActor
from podcast_mcp.models.stored_transcripts import ObjectRef, pack_transcript
from podcast_mcp.services.document_sync.capabilities import edit_commands_allowed
from podcast_mcp.services.document_sync.projection_delta import diff_projection
from podcast_mcp.services.document_sync.projection_types import ViewProjection
from podcast_mcp.services.document_sync.service_results import (
    DocumentCommandSnapshot,
    DocumentDeltaPayload,
    DocumentDeltaSnapshot,
    DocumentResyncSnapshot,
    DocumentSnapshot,
)
from podcast_mcp.services.document_sync.word_views import with_words

log = logging.getLogger(__name__)

GUEST_DELTA_MAX = 256 * 1024
HOST_DELTA_MAX = 2 * 1024 * 1024

_HISTORY_MOVES = frozenset({"UndoHistory", "RedoHistory", "RestoreHistory"})


@dataclass(frozen=True)
class AppliedSnapshots:
    """Host and optional guest/frozen snapshots produced for one applied command."""

    api_snap: DocumentCommandSnapshot
    guest_snapshot: DocumentDeltaSnapshot | DocumentResyncSnapshot | None = None
    editor_snapshot: DocumentDeltaSnapshot | DocumentResyncSnapshot | None = None
    frozen_snapshot: dict[str, Any] | None = None

    def for_actor(
        self, actor: SubmitActor
    ) -> DocumentDeltaSnapshot | DocumentResyncSnapshot | None:
        if isinstance(actor, Guest) and edit_commands_allowed(sorted(actor.capabilities)):
            return self.editor_snapshot
        return self.guest_snapshot


WordVersions = list[tuple[str, str | None, ObjectRef]]


def _word_versions(project: EpisodeProject) -> WordVersions:
    """Each transcript's words by content. A cut leaves them equal; an edit to a word does not."""
    return [(t.track_id, t.source_id, pack_transcript(t).ref) for t in project.transcripts]


@dataclass(frozen=True)
class Predecessor:
    """What readers held before a command: the views to diff, and the words a history move left.

    The host's delta always diffs the whole view. Every delta moves the page's ``state_token``
    on, so one that left out a section its command changed would certify a stale page, and no
    later delta would send what it missed. Guests diff the command's projection (``guest``,
    None while no guest reads).
    """

    view: DocumentSnapshot | None = None
    words: WordVersions | None = None
    guest: DocumentSnapshot | None = None

    def replaced_by(self, project: EpisodeProject) -> str | None:
        """The projection that replaces the readers' views, or None to diff them.

        A history move that changed a word sends ``full``. Shell rows do not show every word
        change (confidence, a hidden word's text, times inside a row), so a reader would keep
        its old words.
        """
        if self.words is not None and self.words != _word_versions(project):
            return ViewProjection.FULL.value
        return ViewProjection.SHELL.value if self.view is None else None


def hold_predecessor(
    command_type: str,
    project: EpisodeProject,
    need_snapshot: bool,
    read_view: Callable[[str], DocumentSnapshot],
    guest_projection: str | None,
) -> Predecessor:
    """Read before *command_type* applies. Undo and redo always send a replacement."""
    if not need_snapshot:
        return Predecessor()
    words = _word_versions(project) if command_type in _HISTORY_MOVES else None
    if command_type in _HISTORY_MOVES - {"RestoreHistory"}:
        return Predecessor(words=words)
    try:
        view = read_view(ViewProjection.SHELL)
        if guest_projection in (None, ViewProjection.SHELL):
            return Predecessor(view, words, None if guest_projection is None else view)
        return Predecessor(view, words, read_view(guest_projection))
    except Exception:
        log.warning("Document predecessor projection failed; falling back to shell", exc_info=True)
        return Predecessor(words=words)


def has_guest_listeners(hub: Any, key: str) -> bool:
    """Return whether *hub* has non-host subscribers on *key* (fail-closed if unsupported)."""
    check = getattr(hub, "has_guest_listeners", None)
    return True if not callable(check) else bool(check(key))


def build_applied_snapshots(
    predecessor: Predecessor,
    read_after: Callable[[str], DocumentSnapshot],
    *,
    snap_proj: str,
    server_seq: int,
    need_guest_snapshot: bool,
    delta_fn: Callable[..., DocumentDeltaSnapshot | DocumentResyncSnapshot],
    project: EpisodeProject,
) -> AppliedSnapshots:
    """The host's delta of the whole view and, when needed, the guests' of *snap_proj*."""
    resync: DocumentResyncSnapshot = {"server_seq": server_seq, "resync": True}
    before = predecessor.view or resync
    after: Mapping[str, Any] = read_after(ViewProjection.SHELL)
    if snap_proj != ViewProjection.SHELL:
        # A later state read is served this cached view, and has no predecessor of its own.
        cached, after = cast(dict[str, Any], after), dict(after)
        cached.pop("file_before", None)
    guests = AppliedSnapshots(resync)
    if need_guest_snapshot:
        held = predecessor.guest or resync
        now = after if snap_proj == ViewProjection.SHELL else read_after(snap_proj)
        guests = _guest_snapshots(held, now, resync, snap_proj, delta_fn, project)
    return replace(guests, api_snap=_host_snapshot(before, after, resync, delta_fn))


def _host_snapshot(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    resync: DocumentResyncSnapshot,
    delta_fn: Callable[..., DocumentDeltaSnapshot | DocumentResyncSnapshot],
) -> DocumentDeltaSnapshot | DocumentResyncSnapshot:
    if "resync" in before or "resync" in after:
        return resync
    try:
        views = with_words(before), with_words(after)
        if views[0] is None or views[1] is None:
            return resync
        return delta_fn(*views, ViewProjection.SHELL.value)
    except (KeyError, TypeError, ValueError):
        log.warning("Document delta construction failed; requesting recovery", exc_info=True)
        return resync


def _guest_snapshots(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    resync: DocumentResyncSnapshot,
    snap_proj: str,
    delta_fn: Callable[..., DocumentDeltaSnapshot | DocumentResyncSnapshot],
    project: EpisodeProject,
) -> AppliedSnapshots:
    """Sanitized guest and editor deltas, and the comments a frozen link shows."""
    from podcast_mcp.services.collaboration import sanitize_guest_document_event, unlink_edits

    refused = AppliedSnapshots(resync, guest_snapshot=resync, editor_snapshot=resync)
    if "resync" in before or "resync" in after:
        return refused
    views = [
        [
            sanitize_guest_document_event(
                {"snapshot": unlink_edits(project, snap)}, cut_words=cut_words
            )["snapshot"]
            for snap in (before, after)
        ]
        for cut_words in (False, True)
    ]
    try:
        guest, editor = (delta_fn(*pair, snap_proj, audience="guest") for pair in views)
    except (KeyError, TypeError, ValueError):
        log.warning("Document delta construction failed; requesting recovery", exc_info=True)
        return refused
    guest_before, guest_after = views[0]
    frozen_snapshot: dict[str, Any] | None = None
    if snap_proj == ViewProjection.COMMENTS.value or guest_before.get(
        "comments"
    ) != guest_after.get("comments"):
        frozen_snapshot = {
            k: v for k, v in guest_after.items() if k not in ("project", "patch", "delta")
        }
    return AppliedSnapshots(resync, guest, editor, frozen_snapshot)


def _projected_state(snapshot: Mapping[str, Any]) -> Mapping[str, Any]:
    view = dict(snapshot.get("project") or snapshot.get("patch") or {})
    for key in ("comments", "history"):
        if key in snapshot:
            view[key] = snapshot[key]
    return view


def _delta_snapshot(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    projection: str,
    *,
    audience: str = "host",
) -> DocumentDeltaSnapshot | DocumentResyncSnapshot:
    operations = diff_projection(
        dict(_projected_state(before)),
        dict(_projected_state(after)),
        by_field=audience == "host",
    )
    if audience == "guest" and any(op["type"] == "words" for op in operations):
        return {"server_seq": after["server_seq"], "resync": True}
    envelope: dict[str, Any] = {
        key: after[key]
        for key in ("server_seq", "file", "file_before", "active_version_id", "state_token")
        if key in after
    }
    limit = HOST_DELTA_MAX if audience == "host" else GUEST_DELTA_MAX
    if len(json.dumps(operations, separators=(",", ":")).encode()) > limit:
        return {"server_seq": after["server_seq"], "resync": True}
    delta: DocumentDeltaPayload = {
        "base_seq": before["server_seq"],
        "base_token": before["state_token"],
        "audience": audience,
        "projection": projection,
        "operations": operations,
    }
    return cast(DocumentDeltaSnapshot, {**envelope, "delta": delta})


_GUEST_ONLY_KEYS = frozenset(
    {
        "_guest_snapshot",
        "_editor_snapshot",
        "_frozen_snapshot",
        "_history_owners",
        "_hidden_edit_ids",
    }
)


def published_applied(
    event: Mapping[str, Any],
    *,
    project: EpisodeProject,
    history_owners: Any,
    snapshots: AppliedSnapshots | None,
) -> Mapping[str, Any]:
    from podcast_mcp.services.collaboration import hidden_edit_ids

    published: dict[str, Any] = {
        **event,
        "_history_owners": history_owners,
        "_hidden_edit_ids": hidden_edit_ids(project),
    }
    if snapshots is not None:
        for key, value in (
            ("_guest_snapshot", snapshots.guest_snapshot),
            ("_editor_snapshot", snapshots.editor_snapshot),
            ("_frozen_snapshot", snapshots.frozen_snapshot),
        ):
            if value is not None:
                published[key] = value
    return published


def host_document_event(event: Mapping[str, Any]) -> Mapping[str, Any]:
    return {key: value for key, value in event.items() if key not in _GUEST_ONLY_KEYS}
