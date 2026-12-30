from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.stored_transcripts import ObjectRef, pack_transcript
from podcast_mcp.services.document_sync.guest_deltas import GuestDeltas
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
    oversized,
    root_of,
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

_HISTORY_MOVES = frozenset({"UndoHistory", "RedoHistory", "RestoreHistory"})


@dataclass(frozen=True)
class AppliedSnapshots:
    api_snap: DocumentCommandSnapshot
    guest_deltas: GuestDeltas | None = None
    frozen_snapshot: Mapping[str, Any] | None = None
    pages: PageView | None = None


WordVersions = list[tuple[str, str | None, ObjectRef]]


def _word_versions(project: EpisodeProject) -> WordVersions:
    """Each transcript's words by content. A cut leaves them equal; an edit to a word does not."""
    return [(t.track_id, t.source_id, pack_transcript(t).ref) for t in project.transcripts]


@dataclass(frozen=True)
class Predecessor:
    """What readers held before a command, and the words a history move left.

    ``pages`` is what the host's pages hold (:mod:`page_views`), None when a replacement
    follows.
    """

    pages: PageView | None = None
    words: WordVersions | None = None
    hidden: frozenset[str] = frozenset()
    private: frozenset[str] = frozenset()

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
) -> Predecessor:
    """Read before *command_type* applies. Undo and redo always send a replacement."""
    from podcast_mcp.services.collaboration import hidden_edit_ids, host_only_comment_ids

    if not need_snapshot:
        return Predecessor()
    words = _word_versions(svc.ws.project) if command_type in _HISTORY_MOVES else None
    if command_type in _HISTORY_MOVES - {"RestoreHistory"}:
        return Predecessor(words=words)
    try:
        pages = _pages_before(svc, host_projection(ViewProjection(projection)))
        project = svc.ws.project
        return Predecessor(pages, words, hidden_edit_ids(project), host_only_comment_ids(project))
    except Exception:
        log.warning("Document predecessor projection failed; falling back to shell", exc_info=True)
        return Predecessor(words=words)


def hold_system_predecessor(
    svc: DocumentSyncService,
    *,
    need_snapshot: bool,
    projection: str,
    before_project: EpisodeProject,
    adopt: bool,
) -> Predecessor:
    """Capture open-page state before a ``SystemMutation`` writes.

    Always records ``before_project``'s word versions when ``need_snapshot`` is True so any
    word-changing system write triggers a ``FULL`` replacement. Only attaches ``pages`` when
    ``page_views`` already holds a single-token view at the current ``server_seq`` matching
    the pre-mutation state; cold ``page_views`` falls back cleanly to one replacement snapshot.
    """
    from podcast_mcp.services.collaboration import hidden_edit_ids, host_only_comment_ids

    if not need_snapshot:
        return Predecessor()
    words = _word_versions(before_project)
    try:
        host_proj = host_projection(ViewProjection(projection))
        key = svc._snapshot_key(host_proj.value)
        token = state_token(key)
        pages = page_views.at(key.path, key.head)
        if (
            pages is None
            or pages.sections is None
            or len(pages.tokens) != 1
            or token not in pages.tokens
        ):
            return Predecessor(words=words)
        sections = pages.sections
        if host_proj is ViewProjection.SHELL:
            if adopt:
                sections = _with_words(svc.ws, sections)
            elif ROWS in sections and WORDS not in sections:
                return Predecessor(words=words)
        held = PageView(key.head, frozenset({token}), sections)
        return Predecessor(
            held,
            words,
            hidden_edit_ids(before_project),
            host_only_comment_ids(before_project),
        )
    except Exception:
        log.warning("System predecessor projection failed; falling back to shell", exc_info=True)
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
    path: str,
) -> AppliedSnapshots:
    host_proj = host_projection(ViewProjection(snap_proj)).value
    resync: DocumentResyncSnapshot = {"server_seq": server_seq, "resync": True}
    after: Mapping[str, Any] = read_after(host_proj)
    if snap_proj != host_proj:
        # A later state read is served this cached view, and has no predecessor of its own.
        cached, after = cast(dict[str, Any], after), dict(after)
        cached.pop("file_before", None)
    host, pages, sections = _host_snapshot(predecessor.pages, after, resync, host_proj, delta_fn)
    if not need_guest_snapshot or "resync" in after:
        return AppliedSnapshots(host, pages=pages)
    deltas = None
    held = predecessor.pages.sections if predecessor.pages is not None else None
    if held is not None and sections is not None:
        deltas = _guest_deltas(
            held,
            sections,
            predecessor.hidden,
            predecessor.private,
            cast(DocumentDeltaSnapshot, host),
            project,
            path,
        )
    return AppliedSnapshots(host, deltas, _frozen_snapshot(after, project), pages)


def _host_snapshot(
    pages: PageView | None,
    after: Mapping[str, Any],
    resync: DocumentResyncSnapshot,
    projection: str,
    delta_fn: Callable[..., DocumentDeltaSnapshot | DocumentResyncSnapshot],
) -> tuple[DocumentDeltaSnapshot | DocumentResyncSnapshot, PageView | None, Sections | None]:
    if pages is None or pages.sections is None or "resync" in after:
        return resync, None, None
    try:
        sections = page_sections(after)
        if not pages.covers(sections):
            return resync, None, None
        (base_token,) = pages.tokens
        base = {"server_seq": pages.seq, "state_token": base_token}
        delta = delta_fn(base, after, projection, sections=(pages.sections, sections))
    except (KeyError, TypeError, ValueError):
        log.warning("Document delta construction failed; requesting recovery", exc_info=True)
        return resync, None, None
    if "resync" in delta:
        return resync, None, None
    return delta, pages.fed(after["server_seq"], after["state_token"], sections), sections


def _guest_deltas(
    held: Sections,
    sections: Sections,
    hidden_before: frozenset[str],
    private_before: frozenset[str],
    host: DocumentDeltaSnapshot,
    project: EpisodeProject,
    path: str,
) -> GuestDeltas:
    from podcast_mcp.services.collaboration import hidden_edit_ids, host_only_comment_ids

    roots = {root_of(key) for key in sections}
    envelope: dict[str, Any] = {key: value for key, value in host.items() if key != "delta"}
    envelope |= {key: host["delta"][key] for key in ("base_seq", "base_token", "projection")}
    return GuestDeltas(
        path,
        {key: value for key, value in held.items() if root_of(key) in roots},
        sections,
        (hidden_before, hidden_edit_ids(project)),
        (private_before, host_only_comment_ids(project)),
        envelope,
    )


def _frozen_snapshot(after: Mapping[str, Any], project: EpisodeProject) -> Mapping[str, Any]:
    from podcast_mcp.services.collaboration import (
        host_only_comment_ids,
        sanitize_guest_document_event,
        unlink_edits,
    )

    live = {key: value for key, value in after.items() if key not in ("project", "patch")}
    return sanitize_guest_document_event(
        {"snapshot": unlink_edits(project, live)},
        private_comments=host_only_comment_ids(project),
    )["snapshot"]


def _delta_snapshot(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    projection: str,
    *,
    sections: tuple[Sections, Sections] | None = None,
) -> DocumentDeltaSnapshot | DocumentResyncSnapshot:
    if sections is None:
        sections = split(_projected_state(before)), split(_projected_state(after))
    operations = diff_sections(*sections)
    if oversized(operations):
        return {"server_seq": after["server_seq"], "resync": True}
    envelope: dict[str, Any] = {
        key: after[key]
        for key in ("server_seq", "file", "file_before", "active_version_id", "state_token")
        if key in after
    }
    delta: DocumentDeltaPayload = {
        "base_seq": before["server_seq"],
        "base_token": before["state_token"],
        "audience": "host",
        "projection": projection,
        "operations": operations,
    }
    return cast(DocumentDeltaSnapshot, {**envelope, "delta": delta})


_GUEST_ONLY_KEYS = frozenset(
    {
        "_guest_deltas",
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
            ("_guest_deltas", snapshots.guest_deltas),
            ("_frozen_snapshot", snapshots.frozen_snapshot),
        ):
            if value is not None:
                published[key] = value
    return published


def host_document_event(event: Mapping[str, Any]) -> Mapping[str, Any]:
    return {key: value for key, value in event.items() if key not in _GUEST_ONLY_KEYS}
