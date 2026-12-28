"""Host and optional guest applied delta snapshot assembly for DocumentSyncService."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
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
# Under half of what the reload it replaces puts on the wire for a 3 h episode (gzipped).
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
    """What readers held before a command: the view to diff, and the words a history move left."""

    view: DocumentSnapshot | None = None
    words: WordVersions | None = None

    def to_diff(self, project: EpisodeProject) -> tuple[DocumentSnapshot | None, str]:
        """The view to diff against, and the projection that replaces it when there is none.

        A history move that changed a word sends ``full``. Shell rows do not show every word
        change (confidence, a hidden word's text, times inside a row), so a reader would keep
        its old words.
        """
        if self.words is not None and self.words != _word_versions(project):
            return None, ViewProjection.FULL.value
        return self.view, ViewProjection.SHELL.value


def hold_predecessor(
    command_type: str,
    project: EpisodeProject,
    need_snapshot: bool,
    read_view: Callable[[str], DocumentSnapshot],
    projection: str,
) -> Predecessor:
    """Read before *command_type* applies. Undo and redo always send a replacement."""
    if not need_snapshot:
        return Predecessor()
    words = _word_versions(project) if command_type in _HISTORY_MOVES else None
    if command_type in _HISTORY_MOVES - {"RestoreHistory"}:
        return Predecessor(words=words)
    try:
        return Predecessor(read_view(projection), words)
    except Exception:
        log.warning("Document predecessor projection failed; falling back to shell", exc_info=True)
        return Predecessor(words=words)


def has_guest_listeners(hub: Any, key: str) -> bool:
    """Return whether *hub* has non-host subscribers on *key* (fail-closed if unsupported)."""
    check = getattr(hub, "has_guest_listeners", None)
    return True if not callable(check) else bool(check(key))


def build_applied_snapshots(
    before: Mapping[str, Any],
    api_snap: Mapping[str, Any],
    *,
    snap_proj: str,
    server_seq: int,
    need_guest_snapshot: bool,
    delta_fn: Callable[..., DocumentDeltaSnapshot | DocumentResyncSnapshot],
    project: EpisodeProject,
) -> AppliedSnapshots:
    """Build host delta and, when needed, sanitized guest delta and frozen comment snapshot."""
    views: dict[bool, tuple[dict[str, Any], dict[str, Any]]] = {}
    if need_guest_snapshot:
        from podcast_mcp.services.collaboration import sanitize_guest_document_event, unlink_edits

        for cut_words in (False, True):
            views[cut_words] = tuple(
                sanitize_guest_document_event(
                    {"snapshot": unlink_edits(project, snap)}, cut_words=cut_words
                )["snapshot"]
                for snap in (before, api_snap)
            )
    guest_before, guest_after = views.get(False, (None, None))
    guest_snapshot: DocumentDeltaSnapshot | DocumentResyncSnapshot | None = None
    editor_snapshot: DocumentDeltaSnapshot | DocumentResyncSnapshot | None = None
    frozen_snapshot: dict[str, Any] | None = None
    try:
        if views:
            guest_snapshot = delta_fn(*views[False], snap_proj, audience="guest")
            editor_snapshot = delta_fn(*views[True], snap_proj, audience="guest")
        host_delta = delta_fn(*with_words(before, api_snap), snap_proj)
    except (KeyError, TypeError, ValueError):
        log.warning("Document delta construction failed; requesting recovery", exc_info=True)
        resync: DocumentResyncSnapshot = {"server_seq": server_seq, "resync": True}
        return AppliedSnapshots(
            api_snap=resync,
            guest_snapshot=resync if need_guest_snapshot else None,
            editor_snapshot=resync if need_guest_snapshot else None,
        )
    if (
        guest_before is not None
        and guest_after is not None
        and (
            snap_proj == ViewProjection.COMMENTS.value
            or guest_before.get("comments") != guest_after.get("comments")
        )
    ):
        frozen_snapshot = {
            k: v for k, v in guest_after.items() if k not in ("project", "patch", "delta")
        }
    return AppliedSnapshots(
        api_snap=host_delta,
        guest_snapshot=guest_snapshot,
        editor_snapshot=editor_snapshot,
        frozen_snapshot=frozen_snapshot,
    )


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
