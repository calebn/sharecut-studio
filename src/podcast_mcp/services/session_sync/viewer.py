"""Blob-style publishers that translate into typed session-sync commands.

``SessionSyncService`` (``service.py``) is the sync authority. This module holds
the adapters that turn a viewer snapshot blob or an agent play request into one
or more typed :class:`SyncCommand` submissions against that authority.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.session_sync.commands import SyncCommand, normalize_presence_playhead
from podcast_mcp.services.session_sync.results import SessionApiSnapshot
from podcast_mcp.services.session_sync.service import SessionSyncService, next_client_seq


def publish_agent_play(
    project: EpisodeProject,
    *,
    timeline_start_sec: float,
    timeline_end_sec: float,
    source: str,
    tier: str,
    dry_run: bool,
    query: str | None = None,
    match_index: int | None = None,
    wav: str | Path | None = None,
    compare_segments: list[dict[str, Any]] | None = None,
    selection: dict[str, Any] | None = None,
) -> SessionApiSnapshot:
    """Submit a play command and return the resulting snapshot."""
    result = SessionSyncService(project).submit_play(
        timeline_start_sec=timeline_start_sec,
        timeline_end_sec=timeline_end_sec,
        source=source,
        tier=tier,
        dry_run=dry_run,
        query=query,
        match_index=match_index,
        wav=wav,
        compare_segments=compare_segments,
        selection=selection,
    )
    return result["snapshot"]


def _snapshot_field_changed(
    snapshot: dict[str, Any],
    current: SessionApiSnapshot,
    key: str,
) -> bool:
    return key in snapshot and snapshot.get(key) != current.get(key)


def _submit_ephemeral(
    svc: SessionSyncService,
    command_type: Literal["Ack", "PresenceHeartbeat"],
    payload: dict[str, Any],
    client_id: str,
) -> SessionApiSnapshot:
    return svc.submit(
        SyncCommand(
            type=command_type,
            payload=payload,
            client_id=client_id,
            role="viewer",
            client_seq=next_client_seq(),
        )
    )["snapshot"]


def _publish_viewer_ephemerals(
    svc: SessionSyncService,
    snapshot: dict[str, Any],
    current: SessionApiSnapshot,
    latest: SessionApiSnapshot,
    client_id: str,
    *,
    heartbeat: bool,
) -> SessionApiSnapshot:
    """Emit command ack and ephemeral presence heartbeat before durable field deltas."""
    ack_id = snapshot.get("ack_command_id")
    if ack_id and ack_id == current.get("last_command_id"):
        latest = _submit_ephemeral(
            svc,
            "Ack",
            {
                "acked_server_seq": int(current.get("server_seq") or 0),
                "playhead_sec": snapshot.get("playhead_sec"),
                "label": snapshot.get("label"),
            },
            client_id,
        )
    if heartbeat and "playhead_sec" in snapshot:
        latest = _submit_ephemeral(
            svc,
            "PresenceHeartbeat",
            {
                "label": snapshot.get("label"),
                "playhead_sec": snapshot.get("playhead_sec"),
            },
            client_id,
        )
    return latest


def _publish_viewer_durable_deltas(
    svc: SessionSyncService,
    snapshot: dict[str, Any],
    current: SessionApiSnapshot,
    latest: SessionApiSnapshot,
    client_id: str,
) -> SessionApiSnapshot:
    """Submit durable control commands only for changed viewer fields."""
    if _snapshot_field_changed(snapshot, current, "selection"):
        latest = svc.submit_control(
            "SetSelection",
            {"selection": snapshot["selection"]},
            client_id=client_id,
            role="viewer",
        )["snapshot"]
    if _snapshot_field_changed(snapshot, current, "viewer_mute") or _snapshot_field_changed(
        snapshot, current, "solo_tracks"
    ):
        latest = svc.submit_control(
            "SetMuteSolo",
            {
                "viewer_mute": snapshot.get("viewer_mute", current.get("viewer_mute")),
                "solo_tracks": snapshot.get("solo_tracks", current.get("solo_tracks")),
            },
            client_id=client_id,
            role="viewer",
        )["snapshot"]
    if _snapshot_field_changed(snapshot, current, "audition_mode") or _snapshot_field_changed(
        snapshot, current, "source"
    ):
        latest = svc.submit_control(
            "SetMode",
            {
                "audition_mode": snapshot.get("audition_mode", current.get("audition_mode")),
                "source": snapshot.get("source"),
            },
            client_id=client_id,
            role="viewer",
        )["snapshot"]
    playing_now = bool(snapshot.get("is_playing", current.get("is_playing")))
    if _snapshot_field_changed(snapshot, current, "is_playing"):
        latest = svc.submit_control(
            "SetPlaying",
            {"is_playing": snapshot["is_playing"]},
            client_id=client_id,
            role="viewer",
        )["snapshot"]
    # Paused scrub only - never journal playhead while transport is rolling
    # (local or remote). PresenceHeartbeat above already carries live playhead.
    # An invalid playhead (negative, NaN, inf, bool) is skipped, not journaled.
    scrub_sec = normalize_presence_playhead(snapshot.get("playhead_sec"))
    if (
        scrub_sec is not None
        and not playing_now
        and not bool(latest.get("is_playing"))
        and scrub_sec != float(current.get("playhead_sec") or 0.0)
    ):
        latest = svc.submit_control(
            "SetPlayhead",
            {"playhead_sec": scrub_sec},
            client_id=client_id,
            role="viewer",
        )["snapshot"]
    if "region" in snapshot and snapshot["region"] is None and current.get("region"):
        latest = svc.submit_control(
            "ClearRegion", {"stop": False}, client_id=client_id, role="viewer"
        )["snapshot"]
    return latest


def publish_viewer_snapshot(
    project: EpisodeProject,
    snapshot: dict[str, Any],
    *,
    heartbeat: bool = True,
) -> SessionApiSnapshot:
    """Viewer publish → Ack + presence playhead + durable deltas only.

    Continuous playhead heartbeats must not emit ``SetPlayhead`` (that fans out
    Applied events, the DAW re-seeks, and audio stutters). Live playhead rides
    ``PresenceHeartbeat``; durable ``SetPlayhead`` is for paused scrub only.

    ``heartbeat=False`` skips the ``PresenceHeartbeat``: the WS ``ViewerState``
    path passes it because that socket already carries ``Presence`` frames.

    Thread safety: this runs from the HTTP route's worker threads and from the
    WS path's ``asyncio.to_thread`` worker. ``SyncStore`` serializes every read
    and write under its ``RLock`` on one ``check_same_thread=False`` connection,
    and each write is its own ``BEGIN IMMEDIATE``. Each changed field is its own
    command with no outer transaction, because ``submit`` fans out ``Applied``
    per command (an outer transaction would announce events before commit). A
    publish that fails partway is repaired by the next one, which re-diffs the
    full blob against a fresh snapshot.
    """
    svc = SessionSyncService(project)
    client_id = str(snapshot.get("client_id") or "viewer-default")
    current = svc.snapshot()
    latest = _publish_viewer_ephemerals(
        svc, snapshot, current, current, client_id, heartbeat=heartbeat
    )
    latest = _publish_viewer_durable_deltas(svc, snapshot, current, latest, client_id)

    # Durable submit results do not carry the response clock that snapshot() adds.
    latest["server_time_ns"] = time.time_ns()
    return latest
