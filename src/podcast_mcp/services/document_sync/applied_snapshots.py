"""Host and optional guest applied delta snapshot assembly for DocumentSyncService."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, cast

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import Guest, SubmitActor
from podcast_mcp.models.stored_transcripts import ObjectRef, pack_transcript
from podcast_mcp.services.document_sync.capabilities import edit_commands_allowed
from podcast_mcp.services.document_sync.page_views import (
    PageView,
    Sections,
    page_sections,
    page_views,
)
from podcast_mcp.services.document_sync.page_views import projected_state as _projected_state
from podcast_mcp.services.document_sync.projection_delta import (
    ROWS,
    WORDS,
    diff_sections,
    split,
)
from podcast_mcp.services.document_sync.projection_types import ViewProjection
from podcast_mcp.services.document_sync.projections import host_projection
from podcast_mcp.services.document_sync.service_results import (
    DocumentCommandSnapshot,
    DocumentDeltaPayload,
    DocumentDeltaSnapshot,
    DocumentResyncSnapshot,
    DocumentSnapshot,
)
from podcast_mcp.services.document_sync.snapshot_cache import state_token
from podcast_mcp.services.document_sync.word_views import current_transcript

if TYPE_CHECKING:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.document_sync.service import DocumentSyncService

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
    pages: PageView | None = None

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
    """What readers held before a command, and the words a history move left.

    ``pages`` is what the host's pages hold (:mod:`page_views`), None when a replacement
    follows. Guests diff the server's view of the command's projection (``guest``, None
    while no guest reads).
    """

    pages: PageView | None = None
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
        return ViewProjection.SHELL.value if self.pages is None else None


def hold_predecessor(
    svc: DocumentSyncService,
    command_type: str,
    need_snapshot: bool,
    projection: str,
    *,
    guests: bool,
) -> Predecessor:
    """Read before *command_type* applies. Undo and redo always send a replacement."""
    if not need_snapshot:
        return Predecessor()
    words = _word_versions(svc.ws.project) if command_type in _HISTORY_MOVES else None
    if command_type in _HISTORY_MOVES - {"RestoreHistory"}:
        return Predecessor(words=words)
    try:
        pages = _pages_before(svc, host_projection(ViewProjection(projection)))
        return Predecessor(pages, words, svc._before_snapshot(projection) if guests else None)
    except Exception:
        log.warning("Document predecessor projection failed; falling back to shell", exc_info=True)
        return Predecessor(words=words)


def _pages_before(svc: DocumentSyncService, projection: ViewProjection) -> PageView:
    """What the host's pages hold, for a delta of *projection*.

    When nobody read this state no page can apply the delta, so the server's own view
    stands in.
    """
    key = svc._snapshot_key(projection)
    token = state_token(key)
    pages = page_views.at(key.path, key.head)
    if pages is None:
        before = svc._before_snapshot(projection)
        sections = None if "resync" in before else page_sections(before)
    else:
        sections = pages.sections if token in pages.tokens else None
    if projection is ViewProjection.SHELL and sections is not None:
        sections = _with_words(svc.ws, sections)
    return PageView(key.head, frozenset({token}), sections)


def _with_words(ws: ProjectWorkspace, sections: Sections) -> Sections:
    """*sections* with the words of the same rows, after a page read them without words."""
    from podcast_mcp.services.document_sync.service import dump_projection_in_place

    if ROWS not in sections or WORDS in sections:
        return sections
    transcript = current_transcript(
        ws, lambda: dump_projection_in_place(ws, projection=ViewProjection.DETAIL)["transcript"]
    )
    if not isinstance(transcript, Mapping) or transcript["utterances"] != sections[ROWS]:
        return sections
    return {**sections, WORDS: transcript["words"]}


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
    """The host's delta and, when needed, the guests' of *snap_proj*."""
    host_proj = host_projection(ViewProjection(snap_proj)).value
    resync: DocumentResyncSnapshot = {"server_seq": server_seq, "resync": True}
    after: Mapping[str, Any] = read_after(host_proj)
    if snap_proj != host_proj:
        # A later state read is served this cached view, and has no predecessor of its own.
        cached, after = cast(dict[str, Any], after), dict(after)
        cached.pop("file_before", None)
    guests = AppliedSnapshots(resync)
    if need_guest_snapshot:
        held = predecessor.guest or resync
        now = after if snap_proj == host_proj else read_after(snap_proj)
        guests = _guest_snapshots(held, now, resync, snap_proj, delta_fn, project)
    host, pages = _host_snapshot(predecessor.pages, after, resync, host_proj, delta_fn)
    return replace(guests, api_snap=host, pages=pages)


def _host_snapshot(
    pages: PageView | None,
    after: Mapping[str, Any],
    resync: DocumentResyncSnapshot,
    projection: str,
    delta_fn: Callable[..., DocumentDeltaSnapshot | DocumentResyncSnapshot],
) -> tuple[DocumentDeltaSnapshot | DocumentResyncSnapshot, PageView | None]:
    """The delta from what the host's pages hold, and what they hold after it."""
    if pages is None or pages.sections is None or "resync" in after:
        return resync, None
    try:
        sections = page_sections(after)
        if not pages.covers(sections):
            return resync, None
        (base_token,) = pages.tokens
        base = {"server_seq": pages.seq, "state_token": base_token}
        delta = delta_fn(base, after, projection, sections=(pages.sections, sections))
    except (KeyError, TypeError, ValueError):
        log.warning("Document delta construction failed; requesting recovery", exc_info=True)
        return resync, None
    if "resync" in delta:
        return resync, None
    return delta, pages.fed(after["server_seq"], after["state_token"], sections)


def _guest_snapshots(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    resync: DocumentResyncSnapshot,
    snap_proj: str,
    delta_fn: Callable[..., DocumentDeltaSnapshot | DocumentResyncSnapshot],
    project: EpisodeProject,
) -> AppliedSnapshots:
    """Sanitized guest and editor deltas, and the comments a frozen link shows."""
    from podcast_mcp.services.collaboration import (
        host_only_comment_ids,
        sanitize_guest_document_event,
        unlink_edits,
    )

    refused = AppliedSnapshots(resync, guest_snapshot=resync, editor_snapshot=resync)
    if "resync" in before or "resync" in after:
        return refused
    private = host_only_comment_ids(project)
    if private is None:
        return refused
    views = [
        [
            sanitize_guest_document_event(
                {"snapshot": unlink_edits(project, snap)},
                cut_words=cut_words,
                private_comments=private,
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


def _delta_snapshot(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    projection: str,
    *,
    audience: str = "host",
    sections: tuple[Sections, Sections] | None = None,
) -> DocumentDeltaSnapshot | DocumentResyncSnapshot:
    """The delta from *before* to *after*, or from the one to the other of *sections*."""
    if sections is None:
        sections = split(_projected_state(before)), split(_projected_state(after))
    operations = diff_sections(*sections, by_field=audience == "host")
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
