"""Agent/CLI façade over RecordSessionService."""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.control_results import RecordTracks
from podcast_mcp.services.record.landing import RecordLandingService, RecordTakeOpenError
from podcast_mcp.services.record.live_comments import LIVE_COMMENT_ID_PREFIX
from podcast_mcp.services.record.preflight import with_unsaved_takes
from podcast_mcp.services.record.reducer import (
    START_SUPERSEDED_MSG,
    RecordStartWaitingError,
    RecordStateError,
)
from podcast_mcp.services.record.service import RecordSessionService
from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID, parse_session_target
from podcast_mcp.services.record.track_choice import RecordTrackService

_SKIP_WORDING: dict[str, Callable[[list[str]], str]] = {
    "cli": lambda ids: " ".join(f"--without {pid}" for pid in ids),
    "mcp": lambda ids: f"without={json.dumps(ids)}",
}


class PreRollSetting(BaseModel):
    """What ``SetPreRoll`` settled: the room's Quiet please switch and any round still open."""

    pre_roll_enabled: bool
    state: str
    pre_roll_left_ms: int = 0


class RecordControlService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.workspace = workspace
        session_id = RecordSessionService.active_session_id(workspace.project)
        if not session_id:
            raise FileNotFoundError("no active record room")
        self._svc = RecordSessionService(workspace.project, session_id=session_id)

    def snapshot(self) -> Mapping[str, Any]:
        """Host snapshot plus ``unlanded_take``, ``unlanded_takes``, ``unlanded_saving``, ``unlanded_stalled`` and
        ``land_first_possible`` (the mint preflight: true when a land can save a finished recording, nothing is still
        saving and the room's session was not already accepted or skipped). ``unlanded_saving`` counts takes,
        ``unlanded_stalled`` counts recordings."""
        # The looking-in count lives in the GUI process only: another process would report a false 0.
        snap = {key: value for key, value in self._svc.snapshot().items() if key != "watchers"}
        return with_unsaved_takes(self.workspace.project, snap)

    def roster(self) -> list[dict[str, Any]]:
        return list(self._svc.snapshot().get("participants") or [])

    def start(
        self,
        *,
        quiet_please: bool = False,
        without: Sequence[str] = (),
        surface: Literal["cli", "mcp"] = "cli",
    ) -> Mapping[str, Any]:
        """Start the take; with ``quiet_please`` the first take waits out the announced pre-roll.

        Any other case (not the first take, setting off, a live room-tone round) starts at once.
        When a countdown is already open (a GUI host started it) this joins it: it waits out the
        rest, then starts. A Start another surface got in first is not an error.
        """
        ids = list(without)
        snap: Mapping[str, Any] = self._svc.snapshot() if quiet_please or ids else {}
        skip = (
            {"without": ids, "expected_take_index": int(snap.get("take_index", -1))} if ids else {}
        )
        try:
            return self._start(snap, quiet_please=quiet_please, ids=ids, skip=skip)
        except RecordStartWaitingError as exc:
            raise RecordStartWaitingError(exc.blockers, skip_with=_SKIP_WORDING[surface]) from exc

    def _start(
        self,
        snap: Mapping[str, Any],
        *,
        quiet_please: bool,
        ids: list[str],
        skip: dict[str, Any],
    ) -> Mapping[str, Any]:
        if quiet_please and self._pre_roll_applies(snap):
            snap = self._host("PreRoll", {"without": ids})
        elif not (quiet_please and self._pre_roll_open(snap)):
            return self._host("Start", skip)
        time.sleep(max(0, int(snap.get("pre_roll_left_ms") or 0)) / 1000)
        try:
            return self._host("Start", {"expected_take_index": -1, "without": ids})
        except RecordStateError as exc:
            if START_SUPERSEDED_MSG not in str(exc):
                raise
            return self.snapshot()

    @staticmethod
    def _pre_roll_open(snap: Mapping[str, Any]) -> bool:
        return (
            snap.get("state") == "lobby"
            and not snap.get("takes")
            and int(snap.get("pre_roll_left_ms") or 0) > 0
        )

    @staticmethod
    def _pre_roll_applies(snap: Mapping[str, Any]) -> bool:
        return (
            snap.get("state") == "lobby"
            and not snap.get("takes")
            and snap.get("pre_roll_enabled") is not False
            and not snap.get("countdown_left_ms")
            and not snap.get("pre_roll_left_ms")
        )

    def pause(self) -> Mapping[str, Any]:
        return self._host("Pause")

    def resume(self) -> Mapping[str, Any]:
        return self._host("Resume")

    def stop(self) -> Mapping[str, Any]:
        return self._host("Stop")

    def room_tone_countdown(self) -> Mapping[str, Any]:
        return self._host("RoomToneCountdown")

    def set_target(self, target: str | dict[str, Any] | None = None) -> Mapping[str, Any]:
        return self._host("SetTarget", {"target": parse_session_target(target).model_dump()})

    def set_pre_roll(self, enabled: bool) -> PreRollSetting:
        snap = self._host("SetPreRoll", {"enabled": enabled})
        return PreRollSetting(
            pre_roll_enabled=snap.get("pre_roll_enabled") is not False,
            state=str(snap.get("state") or ""),
            pre_roll_left_ms=int(snap.get("pre_roll_left_ms") or 0),
        )

    def set_guests_see_notes(self, enabled: bool) -> Mapping[str, Any]:
        return self._host("SetGuestsSeeNotes", {"enabled": enabled})

    def marker(self, body: str = "Marker") -> Mapping[str, Any]:
        """Drop a live comment at this moment of the open take; it lands as a comment."""
        marker_id = f"{LIVE_COMMENT_ID_PREFIX}{uuid4().hex}"
        snapshot = self._host("Comment", {"id": marker_id, "body": body})
        return {"marker_id": marker_id, **snapshot}

    def land(self) -> Mapping[str, Any]:
        """Host land (HTTP, MCP, CLI); refuses an open take.

        Landing on upload completion calls ``RecordLandingService.land`` directly, so a
        keeper that arrives during a later take still lands.
        """
        if self._svc.snapshot().get("state") in ("recording", "paused"):
            raise RecordTakeOpenError
        return RecordLandingService(self.workspace).land()

    def discard_take(self, take_index: int) -> Mapping[str, Any]:
        return RecordLandingService(self.workspace).delete_take(take_index)

    def tracks(self) -> RecordTracks:
        """Which track each recorded person lands on: matched by name, new, or ambiguous."""
        return {"participants": RecordTrackService(self.workspace, self._svc.session_id).matches()}

    def assign_track(self, participant_id: str, track: str) -> Mapping[str, Any]:
        """Host correction: put a person on an existing track id, or ``new``, before Accept."""
        return dict(self.track_service().assign(participant_id, track))

    def track_service(self) -> RecordTrackService:
        return RecordTrackService(self.workspace, self._svc.session_id)

    def submit_host(
        self, command_type: str, payload: dict[str, Any] | None = None
    ) -> Mapping[str, Any]:
        cmd = RecordCommand.parse(
            command_type=command_type,
            payload=payload or {},
            client_id="cli",
            role="host",
            participant_id=HOST_PARTICIPANT_ID,
            client_seq=None,
        )
        return self._svc.submit(cmd)

    def _host(self, command_type: str, payload: dict[str, Any] | None = None) -> Mapping[str, Any]:
        snap = self.submit_host(command_type, payload)
        return {key: value for key, value in snap.items() if key != "watchers"}
