"""Agent/CLI control of the DAW session via SessionSyncService."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.session_sync import (
    GUEST_CLIENT_ID_PREFIX,
    SessionApiSnapshot,
    SessionSyncService,
    normalize_presence_playhead,
    spoken_name,
)
from podcast_mcp.util.coded_error import CodedValueError

_VALID_MODES = frozenset({"mix", "fx", "raw"})


class SessionControlService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.workspace = workspace
        self.project = workspace.project
        self._sync = SessionSyncService(workspace.project)

    def get_state(self) -> SessionApiSnapshot | None:
        return self._sync.state_or_none()

    def seek(
        self,
        playhead_sec: float,
        *,
        selection: dict[str, Any] | None = None,
    ) -> SessionApiSnapshot:
        sec = normalize_presence_playhead(playhead_sec)
        if sec is None:
            raise CodedValueError(
                "playhead_sec must be a finite number >= 0", code="playhead_invalid"
            )
        payload: dict[str, Any] = {"playhead_sec": sec}
        if selection is not None:
            payload["selection"] = selection
        return self._sync.submit_control("SetPlayhead", payload)["snapshot"]

    def set_selection(self, selection: dict[str, Any] | None) -> SessionApiSnapshot:
        return self._sync.submit_control("SetSelection", {"selection": selection})["snapshot"]

    def set_playing(self, playing: bool) -> SessionApiSnapshot:
        return self._sync.submit_control("SetPlaying", {"is_playing": bool(playing)})["snapshot"]

    def stop(self) -> SessionApiSnapshot:
        self._sync.submit_control("ClearRegion", {"stop": True})
        return self._sync.submit_control("SetPlaying", {"is_playing": False})["snapshot"]

    def set_mode(self, mode: str) -> SessionApiSnapshot:
        if mode not in _VALID_MODES:
            raise CodedValueError(
                f"mode must be one of {sorted(_VALID_MODES)}", code="audition_mode_unknown"
            )
        source = {"mix": "premix", "fx": "processed", "raw": "track"}.get(mode)
        return self._sync.submit_control("SetMode", {"audition_mode": mode, "source": source})[
            "snapshot"
        ]

    def set_region(
        self,
        start_sec: float,
        end_sec: float,
        *,
        playing: bool = False,
        query: str | None = None,
        selection: dict[str, Any] | None = None,
    ) -> SessionApiSnapshot:
        start = normalize_presence_playhead(start_sec)
        end = normalize_presence_playhead(end_sec)
        if start is None or end is None:
            raise CodedValueError(
                "start_sec and end_sec must be finite numbers >= 0", code="range_invalid"
            )
        if end <= start:
            raise CodedValueError("end_sec must be after start_sec", code="range_end_before_start")
        payload: dict[str, Any] = {
            "start_sec": start,
            "end_sec": end,
            "playhead_sec": start,
            "is_playing": bool(playing),
            "query": query,
        }
        if selection is not None:
            payload["selection"] = selection
        return self._sync.submit_control("SetRegion", payload)["snapshot"]

    def guest_presence(self, capabilities: Any, *, frozen: bool = False) -> Mapping[str, Any]:
        from podcast_mcp.services.collaboration.share_sanitize import sanitize_guest_session_event
        from podcast_mcp.services.session_sync import access_for_review_guest, strip_link_roles

        role = access_for_review_guest({"capabilities": capabilities}).get("link_role")
        return strip_link_roles(
            sanitize_guest_session_event({"clients": self.presence()}, frozen=frozen), role
        )

    def presence(self) -> list[dict[str, Any]]:
        """Flattened live roster for agents (ephemeral; never journaled)."""
        snap = self._sync.snapshot()
        clients = list(snap.get("clients") or [])

        def sort_key(row: Mapping[str, Any]) -> tuple[int, str]:
            role = str(row.get("role") or "")
            cid = str(row.get("client_id") or "")
            if role == "agent":
                pri = 0
            elif role == "viewer" and not cid.startswith(GUEST_CLIENT_ID_PREFIX):
                pri = 1
            elif role == "cli":
                pri = 2
            else:
                pri = 3
            return (pri, cid)

        out: list[dict[str, Any]] = []
        for row in sorted(clients, key=sort_key):
            raw_meta = row.get("meta")
            meta: Mapping[str, Any] = raw_meta if isinstance(raw_meta, Mapping) else {}
            seat = row.get("seat")
            name = meta.get("display_name") or row.get("label")
            out.append(
                {
                    "client_id": row.get("client_id"),
                    "role": row.get("role"),
                    "display_name": name,
                    "color_index": meta.get("color_index"),
                    "cursor": meta.get("cursor"),
                    "selection": meta.get("selection"),
                    "viewport": meta.get("viewport"),
                    "transport": meta.get("transport"),
                    "editing": meta.get("editing"),
                    "following": meta.get("following"),
                    "ui": meta.get("ui"),
                    "followers": row.get("followers", 0),
                    "access": row.get("access"),
                    "seat": seat,
                    "spoken_name": spoken_name(seat["base"], seat["n"])
                    if seat
                    else (name or row.get("client_id")),
                    "last_seen_ns": row.get("last_seen_ns"),
                }
            )
        return out
