"""Strip host paths and live presence from what a share guest receives."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from typing import Any

from podcast_mcp.edits.edit_reasons import guest_edit_reason
from podcast_mcp.models.history import HISTORY_ROOT_ID, StepOwners
from podcast_mcp.services.collaboration import guest_scope
from podcast_mcp.services.collaboration import share_results as _sr
from podcast_mcp.services.collaboration.guest_transcript_rows import guest_transcript
from podcast_mcp.services.collaboration.share_capabilities import (
    GuestView,
    GuestWords,
    guest_reads_transcript_words,
)
from podcast_mcp.services.document_sync import (
    document_command_types_for_caps,
    edit_commands_allowed,
)
from podcast_mcp.services.session_sync import GUEST_CLIENT_ID_PREFIX
from podcast_mcp.util.redact import looks_like_abs_fs_path

log = logging.getLogger("podcast_mcp.services.collaboration.share")


def _sanitize_guest_tracks(tracks: Any) -> list[dict[str, Any]]:
    tracks_out: list[dict[str, Any]] = []
    for track in tracks or []:
        if not isinstance(track, dict):
            continue
        td = dict(track)
        # Keep source presence after removing the private host media path.
        td["has_source_audio"] = bool(td.get("has_source_audio") or td.get("media_path"))
        td["media_path"] = None
        proxy = td.get("proxy")
        if isinstance(proxy, dict):
            px = dict(proxy)
            px.pop("object_store_prefix", None)
            px.pop("object_store_uploaded_at", None)
            td["proxy"] = px
        tracks_out.append(td)
    return tracks_out


def _sanitize_guest_render_status(rs: Any) -> Any:
    if not isinstance(rs, dict):
        return rs
    rs_out = dict(rs)
    tracks_rs = rs_out.get("tracks")
    if isinstance(tracks_rs, dict):
        cleaned_tracks: dict[str, Any] = {}
        for tid, info in tracks_rs.items():
            if isinstance(info, dict):
                row = dict(info)
                row.pop("stem_path", None)
                row.pop("path", None)
                cleaned_tracks[tid] = row
            else:
                cleaned_tracks[tid] = info
        rs_out["tracks"] = cleaned_tracks
    premix = rs_out.get("premix")
    if isinstance(premix, dict):
        premix_out = dict(premix)
        premix_out.pop("path", None)
        rs_out["premix"] = premix_out
    return rs_out


_GUEST_IMPACT_STUB: dict[str, Any] = {
    "pending_review_count": 0,
    "total_removed_sec": 0.0,
    "by_track_sec": {},
}


def _guest_history(history: Any) -> _sr.GuestHistoryState:
    source = history if isinstance(history, dict) else {}
    out: _sr.GuestHistoryState = {
        "cursor": 0,
        "can_undo": False,
        "can_redo": False,
        "entries": [],
        "groups": [],
        "head_id": source.get("head_id"),
    }
    edit_head = source.get("edit_head_id")
    if isinstance(edit_head, str) and (
        edit_head == HISTORY_ROOT_ID or re.fullmatch(r"[0-9a-f]{12}", edit_head)
    ):
        out["edit_head_id"] = edit_head
    return out


def _with_viewer_flags(history: Any, owners: StepOwners, viewer: str) -> Mapping[str, Any]:
    """*history* with the two flags this *viewer* is entitled to: a step is theirs only when
    they wrote it (Undo) or undid it (Redo). Booleans only; no id leaves the server."""
    base = history if isinstance(history, Mapping) else {}
    return {**base, "can_undo": owners.undo == viewer, "can_redo": owners.redo == viewer}


def _guest_view_is_full(view: Mapping[str, Any]) -> bool:
    """True for a complete ProjectView; false for patch slices (TRACKS/CLIPS/FX/…)."""
    return "project_path" in view


def guest_selects_transcript_words(caps: Sequence[str] | None) -> bool:
    """A guest the document-command gate lets submit ``EditSelectedRange`` (Commenter
    or Editor) may select a range from timed transcript words."""
    return "EditSelectedRange" in document_command_types_for_caps(list(caps or []))


def guest_words(caps: Sequence[str] | None) -> GuestWords:
    if guest_selects_transcript_words(caps):
        return GuestWords.SELECTABLE
    if guest_reads_transcript_words(list(caps or [])):
        return GuestWords.READING
    return GuestWords.NONE


def guest_view(caps: Sequence[str] | None) -> GuestView | None:
    """The view a link with *caps* holds, or None where no delta may be built for it.

    The words and ``cut_words`` of a view are those a ``document/state`` read of the link gets.
    """
    words, cut = guest_words(caps), edit_commands_allowed(list(caps or []))
    return next((view for view in GuestView if view.value == (words, cut)), None)


def sanitize_guest_project_view(
    view: Mapping[str, Any],
    *,
    words: GuestWords = GuestWords.NONE,
    cut_words: bool = False,
    built_words: bool = False,
    edit_words: GuestWords | None = None,
) -> Mapping[str, Any]:
    """Strip host filesystem paths from a ProjectView-shaped dict for guests.

    Size (words[]) is handled by named projections. This keeps **privacy** only.
    TRACKS/DETAIL/CLIPS/FX/ENVELOPES patches sanitize existing keys and do not
    inject full-view stubs. ``words`` says which unsuppressed timed words stay
    (see ``guest_words``); ``GuestWords.NONE`` drops them. ``built_words`` says the server
    built the transcript's words from this project, so their shape is not checked again.
    ``edit_words`` is the grant pending edits' ``unsure_words`` follow where it is not
    ``words``: a document frame carries no transcript words but keeps the link's own.
    """
    words = GuestWords.of(words)
    edit_words = words if edit_words is None else edit_words
    out = {key: value for key, value in view.items() if key not in ("session_suggestions", "video")}
    if isinstance(out.get("editorial"), dict):
        out["editorial"] = {
            key: value for key, value in out["editorial"].items() if key != "session_suggestions"
        }
    full = _guest_view_is_full(view)
    if full or "project_path" in out:
        out["project_path"] = ""
    if full or "meta" in out:
        meta = dict(out.get("meta") or {})
        meta.pop("workspace_dir", None)
        # A patch's meta (DETAIL: hydration only) must not blank the merged name.
        guest_meta: dict[str, Any] = {k: meta[k] for k in ("name", "hydration") if k in meta}
        if full:
            guest_meta.setdefault("name", None)
        out["meta"] = guest_meta
    if "tracks" in out:
        out["tracks"] = _sanitize_guest_tracks(out.get("tracks"))
    if "history" in out:
        out["history"] = _guest_history(out["history"])
    applied = out.get("applied_edits")
    if isinstance(applied, dict) and isinstance(applied.get("records"), list):
        # The restore payload holds dropped comment bodies; the client reads only `restore`.
        out["applied_edits"] = {
            **applied,
            "records": [
                {
                    k: (guest_edit_reason(v) if k == "reason" else v)
                    for k, v in guest_scope.guest_applied_row(row).items()
                    if k not in {"inverse", "applied_by"}
                }
                if isinstance(row, dict)
                else row
                for row in applied["records"]
            ],
        }
    # Guest ShareCut Studio keeps a zeroed impact stub so StatusBar stays safe.
    if full or "edit_impact" in out:
        out["edit_impact"] = dict(_GUEST_IMPACT_STUB)
    if full or "social_clips" in out:
        out["social_clips"] = []
    if "edit_boundaries" in out:
        out["edit_boundaries"] = guest_scope.guest_edit_boundaries(
            out["edit_boundaries"], cut_words=cut_words
        )
    if out.get("transcript") is not None:
        out["transcript"] = guest_transcript(
            out["transcript"], words=words, cut_words=cut_words, built_words=built_words
        )
        if words is GuestWords.NONE:
            meta = dict(out.get("meta") or {})
            hydra = dict(meta.get("hydration") or {})
            hydra["transcript_words"] = False
            meta["hydration"] = hydra
            out["meta"] = meta
    if isinstance(out.get("pending_edits"), list):
        # Word text, indices and scores follow the grant to select words, not to read them;
        # the count alone says a cut needs a look. Host-internal reasons map across all modes.
        out["pending_edits"] = [
            {
                k: (
                    guest_edit_reason(v)
                    if k == "reason"
                    else guest_scope.guest_unsure_words(v, cut_words=cut_words)
                    if k == "unsure_words"
                    else v
                )
                for k, v in row.items()
                if not (edit_words is not GuestWords.SELECTABLE and k == "unsure_words")
            }
            if isinstance(row, dict)
            else row
            for row in out["pending_edits"]
            if not guest_scope.hidden_from_guests(row)
        ]
    if "render_status" in out:
        out["render_status"] = _sanitize_guest_render_status(out.get("render_status"))
    if isinstance(out.get("deliver_skip"), list):
        out["deliver_skip"] = [item for item in out["deliver_skip"] if item in {"chapters", "feed"}]
    if isinstance(out.get("deliver_empty"), dict):
        out["deliver_empty"] = {
            k: bool(v) for k, v in out["deliver_empty"].items() if k in {"chapters", "feed"}
        }
    return _drop_absolute_path_strings(out)


def _guest_file_signature(value: Any) -> _sr.GuestFileSignature | None:
    """Numeric-only ``{mtime_ns, size}`` for guests; never dev, inode or a path (#657)."""
    if not isinstance(value, dict):
        return None
    mtime_ns, size = value.get("mtime_ns"), value.get("size")
    if not isinstance(mtime_ns, int) or isinstance(mtime_ns, bool):
        return None
    if not isinstance(size, int) or isinstance(size, bool):
        return None
    return {"mtime_ns": mtime_ns, "size": size}


def sanitize_guest_document_event(
    event: Mapping[str, Any],
    *,
    cut_words: bool = False,
    capabilities: Sequence[str] | None = None,
    reading: Sequence[str] | None = None,
    viewer: str | None = None,
) -> Mapping[str, Any]:
    """Sanitize a document-plane hub event for share guests.

    Drops host filesystem paths from ``snapshot.project`` / ``snapshot.patch``
    and reduces ``command`` to ``{"type": ...}`` only. ``snapshot.history`` keeps
    the opaque ``head_id`` for Undo/Redo and optional ``edit_head_id`` for edit identity.
    ``snapshot.file`` / ``snapshot.file_before`` are reduced to numeric
    ``{mtime_ns, size}``. ``_history_owners`` is always dropped; with a *viewer* (their
    ``share:<id>``) on a frame that is not a resync, it becomes that viewer's ``can_undo``
    and ``can_redo`` in ``snapshot.history``.

    ``_guest_deltas`` becomes the delta of this link's view (:class:`GuestDeltas`), built
    here: call it off the event loop.
    """
    words = GuestWords.NONE
    if reading is not None:
        words, capabilities = guest_words(list(reading)), reading
    if capabilities is not None:
        cut_words = edit_commands_allowed(list(capabilities))
    held = dict(event)
    deltas = held.pop("_guest_deltas", None)
    if deltas is not None:
        view = guest_view(capabilities)
        held["snapshot"] = deltas.resync() if view is None else deltas.for_view(view)
    known = held.get("_hidden_edit_ids")
    hidden = frozenset(known) if isinstance(known, (set, frozenset, list, tuple)) else frozenset()
    out = dict(guest_scope.unlink_hidden_in_event(held, hidden))
    out.pop("_hidden_edit_ids", None)
    owners = out.pop("_history_owners", None)
    out.pop("can_undo", None)
    if viewer is not None and owners is not None and out.get("history_head_id"):
        out["can_undo"] = owners.undo == viewer
    out.pop("_frozen_snapshot", None)
    cmd = out.get("command")
    if isinstance(cmd, dict):
        out["command"] = {"type": guest_scope.guest_event_type(cmd)}
    snap = out.get("snapshot")
    if isinstance(snap, dict):
        snap = dict(snap)
        if isinstance(snap.get("delta"), dict) and snap["delta"].get("audience") != "guest":
            snap = {"server_seq": snap.get("server_seq", 0), "resync": True}
        for key in ("project", "patch"):
            if isinstance(snap.get(key), dict):
                snap[key] = sanitize_guest_project_view(
                    snap[key],
                    words=words,
                    cut_words=cut_words,
                    edit_words=guest_words(capabilities),
                )
                if key == "patch" and not snap[key]:
                    del snap[key]
        if "history" in snap:
            snap["history"] = _guest_history(snap["history"])
        for key in ("file", "file_before"):
            if key in snap:
                signature = _guest_file_signature(snap[key])
                if signature is None:
                    snap.pop(key)
                else:
                    snap[key] = signature
        if viewer is not None and owners is not None and not snap.get("resync"):
            snap["history"] = _with_viewer_flags(snap.get("history"), owners, viewer)
        out["snapshot"] = snap
    return _drop_absolute_path_strings(out)


def _is_guest_client_id(client_id: Any) -> bool:
    return isinstance(client_id, str) and client_id.startswith(GUEST_CLIENT_ID_PREFIX)


_FROZEN_STRIPPED_META_KEYS = ("selection", "transport", "editing")


def _strip_live_presence_meta(meta: Mapping[str, Any]) -> Mapping[str, Any]:
    return {k: v for k, v in meta.items() if k not in _FROZEN_STRIPPED_META_KEYS}


def _strip_host_client_presence(client: Mapping[str, Any]) -> Mapping[str, Any]:
    out = dict(client)
    for key in ("playhead_sec", *_FROZEN_STRIPPED_META_KEYS):
        if key in out:
            out[key] = None
    if isinstance(meta := out.get("meta"), Mapping):
        out["meta"] = _strip_live_presence_meta(meta)
    return out


def _sanitize_guest_clients(clients: Any, *, frozen: bool) -> Any:
    if not frozen or not isinstance(clients, list):
        return clients
    return [
        _strip_host_client_presence(c)
        if isinstance(c, Mapping) and not _is_guest_client_id(c.get("client_id"))
        else c
        for c in clients
    ]


def _sanitize_host_presence_delta(changes: Mapping[str, Any]) -> Mapping[str, Any]:
    out = {k: v for k, v in changes.items() if k != "playhead_sec"}
    meta = out.get("meta")
    if isinstance(meta, Mapping):
        cleaned_meta = _strip_live_presence_meta(meta)
        if cleaned_meta:
            out["meta"] = cleaned_meta
        else:
            out.pop("meta", None)
    return out


def _sanitize_frozen_command(command: Mapping[str, Any]) -> Mapping[str, Any]:
    out = dict(command)
    payload = out.get("payload")
    if isinstance(payload, Mapping):
        out["payload"] = {
            k: v for k, v in payload.items() if k not in ("playhead_sec", "selection")
        }
    return out


def sanitize_guest_session_snapshot(
    snap: Mapping[str, Any], *, frozen: bool = False
) -> Mapping[str, Any]:
    """Belt-and-suspenders: never send host wav paths on the guest session plane."""
    out = dict(snap)
    out["wav"] = None
    out.pop("compare_segments", None)
    out["compare_segments"] = None
    if frozen:
        if "playhead_sec" in out:
            out["playhead_sec"] = None
        if "selection" in out:
            out["selection"] = None
        if "agent_selection_seq" in out:
            out["agent_selection_seq"] = 0
        fields = out.get("fields")
        if isinstance(fields, Mapping):
            out["fields"] = {
                k: v
                for k, v in fields.items()
                if k not in ("playhead_sec", "selection", "agent_selection_seq")
            }
        if "clients" in out:
            out["clients"] = _sanitize_guest_clients(out["clients"], frozen=True)
    return _drop_absolute_path_strings(out)


def sanitize_guest_session_event(
    event: Mapping[str, Any], *, frozen: bool = False
) -> Mapping[str, Any]:
    out = dict(event)
    snap = out.get("snapshot")
    if isinstance(snap, dict):
        out["snapshot"] = sanitize_guest_session_snapshot(snap, frozen=frozen)
    # Some fanout events put fields at the top level.
    if "wav" in out:
        out["wav"] = None
    if "compare_segments" in out:
        out["compare_segments"] = None
    if frozen:
        if "playhead_sec" in out:
            out["playhead_sec"] = None
        if "selection" in out:
            out["selection"] = None
        if "clients" in out:
            out["clients"] = _sanitize_guest_clients(out["clients"], frozen=True)
        if out.get("type") == "PresenceDelta" and not _is_guest_client_id(
            out.get("author_client_id")
        ):
            changes = out.get("changes")
            if isinstance(changes, Mapping):
                out["changes"] = _sanitize_host_presence_delta(changes)
        cmd = out.get("command")
        if isinstance(cmd, Mapping):
            out["command"] = _sanitize_frozen_command(cmd)
    return _drop_absolute_path_strings(out)


#: Person-typed keys a guest reply model or client types as ``str``, so None breaks the page.
_HIDDEN_TEXT_KEYS = frozenset(
    {
        "author",
        "body",
        "display_label",
        "display_name",
        "label",
        "name",
        "participant_name",
        "speaker",
        "title",
    }
)
#: Must not read as a path itself: guest payloads are sanitized twice.
_HIDDEN_TEXT = "Hidden: contains a file path"


def drop_absolute_path_strings(obj: Any) -> Any:
    """Fail-closed scan: withhold whole string values that look like absolute filesystem paths."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if isinstance(v, str) and looks_like_abs_fs_path(v):
                log.debug("Stripped absolute path from guest payload key %s", k)
                # ``done`` marks an action item, ``speaker`` a transcript row, ``word_index``
                # with ``source_id`` a word preview; word ``text`` stays nullable.
                required = k in _HIDDEN_TEXT_KEYS or (
                    k == "text"
                    and (
                        "done" in obj or "speaker" in obj or {"word_index", "source_id"} <= set(obj)
                    )
                )
                out[k] = _HIDDEN_TEXT if required else None
            else:
                out[k] = drop_absolute_path_strings(v)
        return out
    if isinstance(obj, list):
        return [drop_absolute_path_strings(x) for x in obj]
    return obj


_drop_absolute_path_strings = drop_absolute_path_strings
