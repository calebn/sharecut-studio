"""Which track each person of a recording room lands on."""

from __future__ import annotations

from collections.abc import Collection, Mapping

from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.models import (
    EpisodeProject,
)
from podcast_mcp.services.record.landing_base import LandingBase
from podcast_mcp.services.record.landing_math import (
    record_source_id,
)
from podcast_mcp.services.record.state import (
    ParticipantState,
    RecordSnapshot,
)
from podcast_mcp.services.record.track_match import TrackMatch, resolve_session_tracks
from podcast_mcp.services.record.upload import (
    ROOM_TONE_TAKE_INDEX,
)


class LandingTracks(LandingBase):
    def _track_matches(
        self, project: EpisodeProject, snap: RecordSnapshot | None = None
    ) -> Mapping[str, TrackMatch]:
        if snap is not None and not hasattr(self, "workspace"):
            choices = self._room.track_choices()
            resolved_snap = snap
        else:
            loaded_snap, choices = self._snapshot_and_choices()
            resolved_snap = snap or loaded_snap
        return dict(
            resolve_session_tracks(project, self.session_id, resolved_snap.participants, choices)
        )

    def _contest_inputs(
        self, extra_tombstoned: set[int] | None = None
    ) -> tuple[list[ParticipantState], Mapping[str, str], set[str]]:
        """The people, host choices and recorded people that decide who still wants a track.

        Read before the project lock is taken: the room's database is not the project's.
        """
        snap, choices = self._snapshot_and_choices()
        gone = set(self._upload.tombstoned_takes(self.session_id)) | (extra_tombstoned or set())
        status = self._upload.status(session_id=self.session_id)
        removed = {person.participant_id for person in snap.participants if person.removed}
        taken = {
            str(row["participant_id"])
            for row in status["segments"]
            if row.get("file_ack") and int(row["take_index"]) not in gone
        }
        recorded = taken | {
            str(row["participant_id"])
            for row in self._upload.room_tone_status(session_id=self.session_id)
            if row.get("file_ack")
            and (str(row["participant_id"]) not in removed or str(row["participant_id"]) in taken)
        }
        return list(snap.participants), choices, recorded

    def _contested_tracks(
        self,
        project: EpisodeProject,
        people: list[ParticipantState],
        choices: Mapping[str, str],
        recorded: set[str],
        release: Collection[str] = (),
    ) -> set[str]:
        """Tracks another person holds by choice, or whose acked recording would stage onto them.

        The people in ``release`` are the ones being moved back; their own choice and recordings
        do not hold a track.

        Decided by the same matcher landing uses, so a follow is never restored onto a track the
        next land would give to somebody else.
        """
        choices = {pid: track for pid, track in choices.items() if pid not in release}
        matches = resolve_session_tracks(project, self.session_id, people, choices)
        return set(choices.values()) | {
            match.track_id
            for pid, match in matches.items()
            if pid in recorded and pid not in release
        }

    def _track_id_for(self, participant_id: str) -> str:
        plan = self._plan if self._plan is not None else self._track_matches(self.workspace.project)
        match = plan.get(participant_id)
        return match.track_id if match is not None else slug_track_id(participant_id)

    def _landed_source_id(self, participant_id: str, take_index: int, segment_index: int) -> str:
        if take_index == ROOM_TONE_TAKE_INDEX:
            return room_tone_source_id(self._track_id_for(participant_id))
        return record_source_id(self.session_id, take_index, participant_id, segment_index)
