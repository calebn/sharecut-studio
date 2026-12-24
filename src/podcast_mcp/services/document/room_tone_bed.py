"""Cut and register a room-tone bed for a track that has none (#1216)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, cast

from typing_extensions import TypedDict

from podcast_mcp.edits.extracted_bed import (
    bedless_reason,
    clear_extracted_bed,
    register_extracted_bed,
    remove_extracted_bed,
)
from podcast_mcp.edits.record_placement import place_room_tone
from podcast_mcp.engines.render_invalidations import record_invalidation
from podcast_mcp.engines.room_tone import SampleAbsent
from podcast_mcp.engines.room_tone_extract import plan_extracted_bed
from podcast_mcp.models import EpisodeProject, Track, TrackRole
from podcast_mcp.services.document.service_base import WorkspaceService
from podcast_mcp.services.media import restore_freed
from podcast_mcp.util.coded_error import CodedValueError


class RoomToneBedReply(TypedDict, total=False):
    track_id: str
    extracted: bool
    cleared: bool
    reason: str
    rejected_checks: list[str]
    path: str
    source_start: float
    source_end: float
    replaced: bool
    session_id: str
    participant_id: str
    previous_path: str | None
    kept: bool


class RoomToneBedService(WorkspaceService):
    def _commit(
        self,
        verb: str,
        operation: str,
        tid: str,
        edit: Callable[[EpisodeProject], Mapping[str, Any]],
        extra: dict[str, str] | None = None,
    ) -> RoomToneBedReply:
        return cast(
            RoomToneBedReply,
            self.ws.mutate(
                f"before {verb}",
                f"after {verb}",
                edit,
                operation=operation,
                params={"track_id": tid, **(extra or {})},
            ),
        )

    def extract_room_tone_bed(
        self, *, track_id: str | None = None, speaker: str | None = None
    ) -> RoomToneBedReply:
        """Give ``track_id`` a bed cut from its own audio when it has none.

        Only a track with no bed, or one the pipeline cut earlier from audio that has since
        changed, takes a new bed; a recorded or assigned bed is left alone. A rerun on the same
        audio changes nothing. With no clean stretch the track stays without a bed and the
        reply says why.
        """
        tid = self._resolve(track_id, speaker)
        project = self.ws.project
        reason = bedless_reason(project, tid, explicit=True)
        if reason is not None:
            return {"track_id": tid, "extracted": False, "reason": reason}
        project = restore_freed(self.ws)
        plan = plan_extracted_bed(project, tid)
        if isinstance(plan, SampleAbsent):
            return {
                "track_id": tid,
                "extracted": False,
                "reason": plan.cause,
                "rejected_checks": list(plan.rejected_checks),
            }
        return self._commit(
            "extracting room tone",
            "extract_room_tone_bed",
            tid,
            lambda p: register_extracted_bed(p, tid, plan, explicit=True),
        )

    def clear_extracted_room_tone_bed(
        self, *, track_id: str | None = None, speaker: str | None = None
    ) -> RoomToneBedReply:
        """Take the bed the pipeline cut off ``track_id``, in one undo step.

        A recorded or assigned bed is never removed, and a track with no bed is left as it is;
        the reply says why. Fills baked into mutes keep their own copy of the bed; fills
        under timing holes follow the track's bed, so they fall back once it is gone. History
        undo brings the bed back. Automatic preparation leaves the bed off until a
        successful explicit Extract.
        """
        tid = self._resolve(track_id, speaker)
        track = self.ws.project.track_by_id(tid)
        if track is None or track.room_tone is None or track.room_tone_origin is None:
            return cast(RoomToneBedReply, clear_extracted_bed(self.ws.project, tid))
        return self._commit(
            "clearing extracted room tone",
            "clear_extracted_room_tone_bed",
            tid,
            lambda p: remove_extracted_bed(p, tid),
        )

    def replace_room_tone_bed(
        self, *, session_id: str, participant_id: str, track_id: str | None = None
    ) -> RoomToneBedReply:
        """Give a track the room-tone bed a record session kept, on the host's request, in one undo step.

        The bed is the participant's acknowledged room-tone file, checked against its recorded
        SHA-256, or a copy already in ``raw/``. The copy goes to
        ``raw/room-tone/{session}/{participant}-{sha12}.wav`` before the step, a new file for each
        bed and never over the landed ``{participant}.wav``, and is hashed again after copying.
        The registration on the track and its bed source is the History step, so Undo puts the
        earlier bed back with its bytes. The session's upload row is marked ``landed`` afterwards,
        which also clears a failed land, and stays ``landed`` after Undo.
        Refusals: ``no_bed``, ``bed_missing``, ``bed_changed``, ``already_current``, ``no_track``,
        ``missing_track``, ``not_dialogue_track``.
        """
        from podcast_mcp.services.record import (
            parse_participant_id,
            parse_session_id,
            replace_session_bed,
        )

        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id)
        track, label, why = self._bed_target(sid, pid, track_id)
        base: RoomToneBedReply = {"session_id": sid, "participant_id": pid}
        if track is not None:
            base = {"track_id": track.id, **base}

        def refuse(reason: str) -> RoomToneBedReply:
            return {**base, "replaced": False, "reason": reason}

        if why is not None or track is None:
            return refuse(why or "no_track")
        tid = track.id
        outcome = replace_session_bed(
            self.ws.project,
            session_id=sid,
            participant_id=pid,
            track=track,
            commit=lambda rel: self._commit(
                "replacing room tone",
                "replace_room_tone_bed",
                tid,
                lambda p: _place_session_bed(p, rel=rel, tid=tid, label=label),
                extra={"session_id": sid, "participant_id": pid},
            ),
            current_project=lambda: self.ws.project,
        )
        if outcome.reason is not None or outcome.committed is None:
            return refuse(outcome.reason or "no_track")
        return {**base, **outcome.committed}

    def keep_room_tone_bed(self, *, session_id: str, participant_id: str) -> RoomToneBedReply:
        """Keep the track's current room tone over a session's new bed, the host's answer to the ask.

        Writes no project change and no History step. The session's bed stays in the record store
        with its row marked ``room_tone_kept``, so landing leaves it and the track picker can
        still give it to a track on request (``replace_room_tone_bed``). A bed already kept
        answers ``kept: true`` again. Refusals: ``no_bed`` (nothing was recorded) and
        ``not_waiting`` (the bed already landed, or has not been held for the host).
        """
        from podcast_mcp.services.record import (
            keep_session_bed,
            parse_participant_id,
            parse_session_id,
        )

        sid = parse_session_id(session_id)
        pid = parse_participant_id(participant_id)
        why = keep_session_bed(self.ws.project, session_id=sid, participant_id=pid)
        base: RoomToneBedReply = {"session_id": sid, "participant_id": pid}
        return {**base, "kept": True} if why is None else {**base, "kept": False, "reason": why}

    def _bed_target(
        self, sid: str, pid: str, track_id: str | None
    ) -> tuple[Track | None, str, str | None]:
        from podcast_mcp.services.record import session_bed_target

        target = session_bed_target(self.ws.project, sid, pid, track_id)
        if target.track_id is None:
            return None, pid, "no_track"
        track = self.ws.project.track_by_id(target.track_id)
        return track, target.label, _blocked_bed_target(track)


def _blocked_bed_target(track: Track | None) -> str | None:
    if track is None:
        return "missing_track"
    if track.role != TrackRole.DIALOGUE:
        return "not_dialogue_track"
    return None


def _place_session_bed(
    project: EpisodeProject, *, rel: str, tid: str, label: str
) -> RoomToneBedReply:
    from podcast_mcp.services.record import prior_bed_path, session_bed_audio

    why = _blocked_bed_target(project.track_by_id(tid))
    if why is not None:
        raise CodedValueError(f"cannot place a room-tone bed: {why}", code=why)
    previous = prior_bed_path(project, track_id=tid, rel=rel)
    duration, sample_rate, channels = session_bed_audio(project, rel)
    place_room_tone(
        project,
        track_id=tid,
        label=label,
        rel=rel,
        duration_s=duration,
        sample_rate=sample_rate,
        channels=channels,
    )
    record_invalidation(project, track_ids=[tid], reason="other")
    return {
        "replaced": True,
        "path": rel,
        "previous_path": previous,
    }
