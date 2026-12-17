from __future__ import annotations

import ast
import asyncio
import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

import test_service_result_types as guard
from podcast_mcp.services import session_sync as session_sync_facade
from podcast_mcp.services.session_sync import (
    AttributionFields,
    PresenceDeltaEvent,
    PresenceMetaDict,
    PresenceResyncEvent,
    PresenceRosterEvent,
    PresenceRowChanges,
    SessionApiSnapshot,
    SessionSnapshot,
    SyncCommand,
    SyncCommandRow,
    WireSnapshot,
    wire_full_snapshot,
    wire_snapshot,
)
from podcast_mcp.services.session_sync import commands as commands_mod
from podcast_mcp.services.session_sync import hub as hub_mod
from podcast_mcp.services.session_sync import presence_delta as presence_delta_mod
from podcast_mcp.services.session_sync import results as results_mod
from podcast_mcp.services.session_sync import snapshot as snapshot_mod

_LEAF_MODULES = ("commands.py", "hub.py", "presence_delta.py", "snapshot.py")


def _strict_validate(tp: Any, value: Any) -> Any:
    if hasattr(tp, "__required_keys__"):
        keys = set(value)
        assert tp.__required_keys__ <= keys <= (tp.__required_keys__ | tp.__optional_keys__)
    return TypeAdapter(tp).validate_python(value, strict=True, extra="forbid")


def test_public_result_types_exported_from_session_sync_facade() -> None:
    exported = (
        ("AttributionFields", AttributionFields),
        ("PresenceDeltaEvent", PresenceDeltaEvent),
        ("PresenceMetaDict", PresenceMetaDict),
        ("PresenceResyncEvent", PresenceResyncEvent),
        ("PresenceRosterEvent", PresenceRosterEvent),
        ("PresenceRowChanges", PresenceRowChanges),
        ("SessionApiSnapshot", SessionApiSnapshot),
        ("SessionSnapshot", SessionSnapshot),
        ("SyncCommandRow", SyncCommandRow),
        ("WireSnapshot", WireSnapshot),
    )
    for name, cls in exported:
        assert getattr(session_sync_facade, name) is cls
        assert getattr(results_mod, name) is cls


def test_typeddict_required_and_optional_keys() -> None:
    assert SyncCommandRow.__required_keys__ == frozenset(
        {"command_id", "client_id", "client_seq", "role", "type", "payload", "causation_id"}
    )
    assert SyncCommandRow.__optional_keys__ == frozenset()

    assert PresenceMetaDict.__required_keys__ == frozenset()
    assert PresenceMetaDict.__optional_keys__ == frozenset(
        {
            "display_name",
            "color_index",
            "cursor",
            "selection",
            "viewport",
            "transport",
            "following",
            "editing",
            "ui",
        }
    )

    assert PresenceRowChanges.__required_keys__ == frozenset({"last_seen_ns"})
    assert PresenceRowChanges.__optional_keys__ == frozenset(
        {
            "role",
            "label",
            "acked_server_seq",
            "playhead_sec",
            "followers",
            "access",
            "seat",
            "meta",
        }
    )

    assert PresenceRosterEvent.__required_keys__ == frozenset(
        {"type", "clients", "roster_version", "server_time_ns"}
    )
    assert PresenceRosterEvent.__optional_keys__ == frozenset()

    assert PresenceDeltaEvent.__required_keys__ == frozenset(
        {"type", "author_client_id", "changes", "roster_version", "server_time_ns"}
    )
    assert PresenceDeltaEvent.__optional_keys__ == frozenset()

    assert PresenceResyncEvent.__required_keys__ == frozenset({"type"})
    assert PresenceResyncEvent.__optional_keys__ == frozenset()

    assert AttributionFields.__required_keys__ == frozenset(
        {"last_command_id", "last_client_id", "last_role", "origin"}
    )
    assert AttributionFields.__optional_keys__ == frozenset()

    assert len(SessionSnapshot.__required_keys__) == 25
    assert SessionSnapshot.__optional_keys__ == frozenset()

    assert SessionApiSnapshot.__required_keys__ == SessionSnapshot.__required_keys__ | {"available"}
    assert SessionApiSnapshot.__optional_keys__ == frozenset({"server_time_ns", "roster_version"})

    assert WireSnapshot.__required_keys__ == frozenset()
    assert len(WireSnapshot.__optional_keys__) == 26


def test_session_sync_leaf_modules_have_no_bare_dict_returns() -> None:
    session_sync_dir = Path(results_mod.__file__).resolve().parent
    bare_dicts: list[str] = []
    for filename in _LEAF_MODULES:
        path = session_sync_dir / filename
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and guard._is_dict(
                node.returns
            ):
                bare_dicts.append(f"{filename}:{node.lineno}:{node.name}")
    assert bare_dicts == []


def test_session_sync_leaf_runtime_type_hints() -> None:
    assert typing.get_type_hints(commands_mod.SyncCommand.to_row)["return"] is SyncCommandRow
    assert (
        typing.get_type_hints(commands_mod.normalize_presence_meta)["return"]
        == PresenceMetaDict | None
    )

    assert (
        typing.get_type_hints(hub_mod._enqueue_prefer_drop_signal)["return"]
        == Mapping[str, Any] | None
    )
    assert typing.get_type_hints(hub_mod.document_overflow_resync)["return"] == Mapping[str, Any]

    assert typing.get_type_hints(presence_delta_mod.row_changes)["return"] is PresenceRowChanges
    assert typing.get_type_hints(presence_delta_mod.meta_changes)["return"] == Mapping[str, Any]
    assert (
        typing.get_type_hints(presence_delta_mod.presence_roster_event)["return"]
        is PresenceRosterEvent
    )
    assert (
        typing.get_type_hints(presence_delta_mod.presence_delta_event)["return"]
        is PresenceDeltaEvent
    )
    assert (
        typing.get_type_hints(presence_delta_mod.presence_resync_event)["return"]
        is PresenceResyncEvent
    )

    assert typing.get_type_hints(snapshot_mod.empty_snapshot)["return"] is SessionSnapshot
    assert typing.get_type_hints(snapshot_mod.attribution_fields)["return"] is AttributionFields
    assert typing.get_type_hints(snapshot_mod.apply_command)["return"] is SessionSnapshot
    assert typing.get_type_hints(snapshot_mod.flatten_for_api)["return"] is SessionApiSnapshot
    assert typing.get_type_hints(snapshot_mod.wire_full_snapshot)["return"] is WireSnapshot
    assert typing.get_type_hints(wire_full_snapshot)["return"] is WireSnapshot
    assert typing.get_type_hints(snapshot_mod.wire_snapshot)["return"] is WireSnapshot
    assert typing.get_type_hints(wire_snapshot)["return"] is WireSnapshot


def test_commands_leaf_wire_parity() -> None:
    cmd = SyncCommand(
        type="SetPlayhead",
        payload={"playhead_sec": 2.5},
        client_id="viewer-1",
        role="viewer",
        client_seq=7,
        command_id="cmd-7",
        causation_id="cause-1",
    )
    row = cmd.to_row()
    assert type(row) is dict
    assert list(row) == [
        "command_id",
        "client_id",
        "client_seq",
        "role",
        "type",
        "payload",
        "causation_id",
    ]
    assert _strict_validate(SyncCommandRow, row) == row

    meta = commands_mod.normalize_presence_meta(
        {
            "display_name": "Host",
            "cursor": {"t_sec": 1.25, "track_id": "t1"},
            "ui": {"tab": "transcript", "viewer_mute": ["t2"]},
            "unknown_key": "dropped",
        },
        guest=True,
    )
    assert meta is not None
    assert type(meta) is dict
    assert meta == {
        "display_name": "Host (guest)",
        "cursor": {"t_sec": 1.25, "track_id": "t1"},
        "ui": {"tab": "transcript", "viewer_mute": ["t2"]},
    }
    _strict_validate(PresenceMetaDict, meta)
    assert commands_mod.normalize_presence_meta({"cursor": {"t_sec": -1}}) is None


def test_presence_delta_and_hub_leaf_wire_parity() -> None:
    prev = {
        "client_id": "c1",
        "role": "viewer",
        "label": "Alice",
        "acked_server_seq": 1,
        "last_seen_ns": 100,
        "playhead_sec": 1.0,
        "followers": 0,
        "meta": {"display_name": "Alice", "cursor": {"t_sec": 1.0}},
    }
    curr = {
        **prev,
        "last_seen_ns": 200,
        "followers": 1,
        "meta": {"display_name": "Alice", "cursor": {"t_sec": 2.0}},
    }

    initial_changes = presence_delta_mod.row_changes(None, curr)
    assert type(initial_changes) is dict
    _strict_validate(PresenceRowChanges, initial_changes)

    delta_changes = presence_delta_mod.row_changes(prev, curr)
    assert type(delta_changes) is dict
    assert delta_changes == {
        "last_seen_ns": 200,
        "followers": 1,
        "meta": {"cursor": {"t_sec": 2.0}},
    }
    _strict_validate(PresenceRowChanges, delta_changes)

    roster_ev = presence_delta_mod.presence_roster_event(
        [curr], roster_version=3, server_time_ns=500
    )
    assert type(roster_ev) is dict
    assert list(roster_ev) == ["type", "clients", "roster_version", "server_time_ns"]
    _strict_validate(PresenceRosterEvent, roster_ev)

    delta_ev = presence_delta_mod.presence_delta_event(
        "c1", delta_changes, roster_version=3, server_time_ns=501
    )
    assert type(delta_ev) is dict
    assert list(delta_ev) == [
        "type",
        "author_client_id",
        "changes",
        "roster_version",
        "server_time_ns",
    ]
    _strict_validate(PresenceDeltaEvent, delta_ev)

    resync_ev = presence_delta_mod.presence_resync_event()
    assert type(resync_ev) is dict
    assert resync_ev == {"type": "PresenceResync"}
    _strict_validate(PresenceResyncEvent, resync_ev)

    doc_resync = hub_mod.document_overflow_resync(
        {"type": "Applied", "plane": "document", "snapshot": {"server_seq": 9}}
    )
    assert doc_resync["snapshot"]["resync"] is True
    assert doc_resync["snapshot"]["server_seq"] == 9

    q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1)
    q.put_nowait({"type": "Signal", "plane": "record"})
    kept = hub_mod._enqueue_prefer_drop_signal(q, {"type": "Applied", "server_seq": 2})
    assert kept == {"type": "Applied", "server_seq": 2}
    assert hub_mod._enqueue_prefer_drop_signal(q, {"type": "Signal", "plane": "record"}) is None


def test_snapshot_leaf_wire_parity() -> None:
    empty = snapshot_mod.empty_snapshot()
    assert type(empty) is dict
    assert len(empty) == 25
    _strict_validate(SessionSnapshot, empty)

    cmd_row = {
        "type": "PlayOsAudio",
        "payload": {
            "timeline_start_sec": 1.5,
            "timeline_end_sec": 4.5,
            "source": "processed:host",
            "tier": "stem",
            "query": "intro",
            "match_index": 0,
            "selection": {"kind": "track", "track_id": "host"},
        },
        "server_seq": 4,
        "client_id": "cli-1",
        "role": "cli",
        "command_id": "cmd-4",
        "ts_ns": 999,
    }
    attr = snapshot_mod.attribution_fields(cmd_row)
    assert type(attr) is dict
    assert attr == {
        "last_command_id": "cmd-4",
        "last_client_id": "cli-1",
        "last_role": "cli",
        "origin": "agent",
    }
    _strict_validate(AttributionFields, attr)

    applied = snapshot_mod.apply_command(empty, cmd_row)
    assert applied is empty
    _strict_validate(SessionSnapshot, applied)

    api_snap = snapshot_mod.flatten_for_api(applied, [{"client_id": "c1", "last_seen_ns": 1}])
    assert type(api_snap) is dict
    assert api_snap["available"] is True
    _strict_validate(SessionApiSnapshot, api_snap)

    api_snap_with_clock: SessionApiSnapshot = {
        **api_snap,
        "server_time_ns": 12345,
        "roster_version": 2,
    }
    _strict_validate(SessionApiSnapshot, api_snap_with_clock)

    full_wire = wire_full_snapshot(api_snap_with_clock)
    assert type(full_wire) is dict
    assert "clients" not in full_wire
    assert "fields" not in full_wire
    _strict_validate(WireSnapshot, full_wire)

    delta_wire = wire_snapshot(api_snap_with_clock)
    assert type(delta_wire) is dict
    assert "clients" not in delta_wire
    assert "fields" not in delta_wire
    _strict_validate(WireSnapshot, delta_wire)
