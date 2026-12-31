"""Per-field LWW materialization from typed commands."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast

from podcast_mcp.services.session_sync.commands import (
    TRANSPORT_FIELDS,
    audition_mode_from_source,
    normalize_presence_playhead,
    track_id_from_source,
)
from podcast_mcp.services.session_sync.results import (
    AttributionFields,
    SessionApiSnapshot,
    SessionSnapshot,
    WireSnapshot,
)

SNAPSHOT_VERSION = 3


def empty_snapshot() -> SessionSnapshot:
    return {
        "version": SNAPSHOT_VERSION,
        "server_seq": 0,
        "updated_at_ns": 0,
        "last_command_id": None,
        "last_client_id": None,
        "last_role": None,
        "fields": {},
        # Flattened convenience view (same keys as legacy session_state)
        "playhead_sec": 0.0,
        "is_playing": False,
        "audition_mode": "mix",
        "region": None,
        "source": None,
        "track_id": None,
        "query": None,
        "match_index": None,
        "selection": None,
        "agent_selection_seq": 0,
        "agent_audition": None,
        "viewer_mute": {},
        "solo_tracks": {},
        "tier": None,
        "dry_run": False,
        "wav": None,
        "compare_segments": None,
        "clients": [],
        "origin": "viewer",
    }


def _set_field(
    snap: dict[str, Any],
    key: str,
    value: Any,
    *,
    server_seq: int,
    client_id: str,
) -> None:
    fields: dict[str, Any] = snap.setdefault("fields", {})
    fields[key] = {
        "value": value,
        "server_seq": server_seq,
        "client_id": client_id,
    }
    snap[key] = value


def _set_playhead(payload: Mapping[str, Any], set_f: Callable[[str, Any], None]) -> None:
    sec = normalize_presence_playhead(payload["playhead_sec"])
    if sec is not None:
        set_f("playhead_sec", sec)
    if "selection" in payload:
        set_f("selection", payload.get("selection"))


def _set_playing(payload: Mapping[str, Any], set_f: Callable[[str, Any], None]) -> None:
    set_f("is_playing", bool(payload["is_playing"]))


def _set_mode(payload: Mapping[str, Any], set_f: Callable[[str, Any], None]) -> None:
    mode = payload["audition_mode"]
    set_f("audition_mode", mode)
    if "source" in payload:
        set_f("source", payload["source"])
    else:
        set_f(
            "source",
            {"mix": "premix", "fx": "processed", "raw": "track"}.get(mode),
        )


def _set_region(payload: Mapping[str, Any], set_f: Callable[[str, Any], None]) -> None:
    region = {
        "start_sec": float(payload["start_sec"]),
        "end_sec": float(payload["end_sec"]),
    }
    set_f("region", region)
    sec = normalize_presence_playhead(payload.get("playhead_sec", region["start_sec"]))
    if sec is not None:
        set_f("playhead_sec", sec)
    if "is_playing" in payload:
        set_f("is_playing", bool(payload["is_playing"]))
    if "query" in payload:
        set_f("query", payload["query"])
    if "selection" in payload:
        set_f("selection", payload.get("selection"))


def _clear_region(payload: Mapping[str, Any], set_f: Callable[[str, Any], None]) -> None:
    set_f("region", None)
    if payload.get("stop"):
        set_f("is_playing", False)


def _set_selection(payload: Mapping[str, Any], set_f: Callable[[str, Any], None]) -> None:
    set_f("selection", payload.get("selection"))


def _set_mute_solo(payload: Mapping[str, Any], set_f: Callable[[str, Any], None]) -> None:
    if "viewer_mute" in payload:
        set_f("viewer_mute", dict(payload["viewer_mute"] or {}))
    if "solo_tracks" in payload:
        set_f("solo_tracks", dict(payload["solo_tracks"] or {}))


def _play_os_audio(payload: Mapping[str, Any], set_f: Callable[[str, Any], None]) -> None:
    # Speakers play OS audio - DAW seeks/highlights only.
    _materialize_playback(payload, set_f, is_playing=False, dry_run=False)


def _materialize_playback(
    payload: Mapping[str, Any],
    set_f: Callable[[str, Any], None],
    *,
    is_playing: bool,
    dry_run: bool,
) -> None:
    """Apply shared playback fields in their stable command sequence.

    What the person listens to (solo, mutes and mode) is theirs, so it isn't written here.
    """
    start = float(payload["timeline_start_sec"])
    end = float(payload["timeline_end_sec"])
    source = payload.get("source")
    set_f("playhead_sec", start)
    set_f("is_playing", is_playing)
    set_f("region", {"start_sec": start, "end_sec": end})
    set_f("source", source)
    set_f("track_id", payload.get("track_id") or track_id_from_source(source))
    set_f("query", payload.get("query"))
    set_f("match_index", payload.get("match_index"))
    set_f("tier", payload.get("tier"))
    set_f("dry_run", dry_run)
    # Host play resolves wav locally from source/region; never persist paths.
    set_f("wav", None)
    set_f("compare_segments", None)
    if "selection" in payload:
        set_f("selection", payload.get("selection"))


def _audition_in_viewer(payload: Mapping[str, Any], set_f: Callable[[str, Any], None]) -> None:
    _materialize_playback(payload, set_f, is_playing=True, dry_run=True)
    source = payload.get("source")
    set_f(
        "agent_audition",
        {
            "track_id": payload.get("track_id") or track_id_from_source(source),
            "audition_mode": audition_mode_from_source(source),
        },
    )


_COMMAND_HANDLERS: dict[str, Callable[[Mapping[str, Any], Callable[[str, Any], None]], None]] = {
    "SetPlayhead": _set_playhead,
    "SetPlaying": _set_playing,
    "SetMode": _set_mode,
    "SetRegion": _set_region,
    "ClearRegion": _clear_region,
    "SetSelection": _set_selection,
    "SetMuteSolo": _set_mute_solo,
    "PlayOsAudio": _play_os_audio,
    "AuditionInViewer": _audition_in_viewer,
}


def attribution_fields(row: Mapping[str, Any]) -> AttributionFields:
    """Last-writer fields naming journal/command ``row``: ``last_command_id``,
    ``last_client_id``, ``last_role`` and ``origin`` (``agent``/``viewer``; any other role
    maps to ``agent``). Shared by ``apply_command`` and the cross-process publish (#695).
    """
    role = row["role"]
    return {
        "last_command_id": row["command_id"],
        "last_client_id": row["client_id"],
        "last_role": role,
        "origin": role if role in ("agent", "viewer") else "agent",
    }


def apply_command(snap: Mapping[str, Any], cmd: Mapping[str, Any]) -> SessionSnapshot:
    """Apply one logged command onto a snapshot (mutates and returns snap)."""
    target: dict[str, Any] = snap if isinstance(snap, dict) else dict(snap)
    ctype = cmd["type"]
    payload = cmd.get("payload") or {}
    server_seq = int(cmd["server_seq"])
    client_id = cmd["client_id"]

    def set_f(key: str, value: Any) -> None:
        if key == "agent_audition" and value:
            value = {**value, "seq": server_seq}
        _set_field(target, key, value, server_seq=server_seq, client_id=client_id)
        if key == "is_playing" and target.get("agent_audition"):
            set_f("agent_audition", None)  # Over: a page that loads later doesn't play it again.
        if key == "selection":
            _set_field(
                target,
                "agent_selection_seq",
                server_seq if cmd["role"] == "agent" else 0,
                server_seq=server_seq,
                client_id=client_id,
            )

    handler = _COMMAND_HANDLERS.get(ctype)
    if handler is not None:
        handler(payload, set_f)

    target["server_seq"] = server_seq
    target["updated_at_ns"] = int(cmd.get("ts_ns") or time.time_ns())
    target.update(attribution_fields(cmd))
    target["version"] = SNAPSHOT_VERSION
    # Ensure all transport keys exist
    defaults: Mapping[str, Any] = empty_snapshot()
    for key in TRANSPORT_FIELDS:
        target.setdefault(key, defaults.get(key))
    return cast(SessionSnapshot, target)


def flatten_for_api(
    snap: Mapping[str, Any], clients: Sequence[Mapping[str, Any]]
) -> SessionApiSnapshot:
    out = dict(snap)
    out["clients"] = clients
    out["available"] = True
    return cast(SessionApiSnapshot, out)


def wire_full_snapshot(snap: Mapping[str, Any]) -> WireSnapshot:
    """Full transport state and envelope for idempotent WS acknowledgments.

    These carry no ``prev_seq`` and can supersede the client's state, since the
    retried command row may precede the current snapshot. Roster and attribution
    stay on their separate wire paths.
    """
    out: dict[str, Any] = {
        key: snap[key]
        for key in (
            "version",
            "server_seq",
            "updated_at_ns",
            "last_command_id",
            "last_client_id",
            "last_role",
            "origin",
            "available",
            "server_time_ns",
            "roster_version",
        )
        if key in snap
    }
    out.update({key: snap[key] for key in TRANSPORT_FIELDS if key in snap})
    return cast(WireSnapshot, out)


def wire_snapshot(
    snap: Mapping[str, Any], *, server_seq: int | None = None, after: int | None = None
) -> WireSnapshot:
    """Wire metadata plus transport fields attributed to ``(after, server_seq]``.

    By default only the snapshot head's fields travel. Local commands pass their row
    sequence; a cross-process collapsed head passes its watcher's previous cursor.
    Neither the roster nor the server-only attribution map travels on this path.
    HTTP/MCP responses and hello snapshots retain the full snapshot.
    """
    if server_seq is None:
        head = snap.get("server_seq")
        server_seq = head if isinstance(head, int) and not isinstance(head, bool) else 0
    after = server_seq - 1 if after is None else after
    out = cast(dict[str, Any], wire_full_snapshot(snap))
    fields = snap.get("fields")
    for key in TRANSPORT_FIELDS:
        field = fields.get(key) if isinstance(fields, Mapping) else None
        seq = field.get("server_seq") if isinstance(field, Mapping) else None
        if not (isinstance(seq, int) and not isinstance(seq, bool) and after < seq <= server_seq):
            out.pop(key, None)
    return cast(WireSnapshot, out)
