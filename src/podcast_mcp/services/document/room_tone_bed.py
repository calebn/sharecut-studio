"""Cut and register a room-tone bed for a track that has none (#1216)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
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
from podcast_mcp.engines.room_tone import SampleAbsent, room_tone_source_id
from podcast_mcp.engines.room_tone_extract import plan_extracted_bed
from podcast_mcp.models import EpisodeProject, Track, TrackRole
from podcast_mcp.services.document.service_base import WorkspaceService
from podcast_mcp.util.atomic_json import copy_file_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.workspace_admission import operation, project_ref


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
        from podcast_mcp.services.record.landing import room_land_lock
        from podcast_mcp.services.record.landing_room_tone import (
            is_session_bed,
            room_tone_bed_rel,
            room_tone_raw_rel,
        )
        from podcast_mcp.services.record.upload import (
            ROOM_TONE_SEGMENT_INDEX,
            ROOM_TONE_TAKE_INDEX,
            RecordUploadService,
            parse_participant_id,
            parse_session_id,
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
        project = self.ws.project
        ws_dir = Path(project.workspace_dir)
        with operation(project_ref(project)), room_land_lock(project.workspace_path(), sid):
            uploads = RecordUploadService(project)
            row = next(
                (r for r in uploads.room_tone_status(session_id=sid, participant_id=pid)),
                None,
            )
            if row is None or not row.get("file_ack") or not row.get("file_sha256"):
                return refuse("no_bed")
            expected = str(row["file_sha256"])
            rel = room_tone_bed_rel(sid, pid, expected)

            def landed() -> None:
                uploads.mark_landed(
                    session_id=sid,
                    take_index=ROOM_TONE_TAKE_INDEX,
                    participant_id=pid,
                    segment_index=ROOM_TONE_SEGMENT_INDEX,
                    expected_sha256=expected,
                )

            acked = uploads.acked_wav(sid, ROOM_TONE_TAKE_INDEX, pid, ROOM_TONE_SEGMENT_INDEX)
            candidates = (acked, ws_dir / rel, ws_dir / room_tone_raw_rel(sid, pid))
            source = next((c for c in candidates if c.is_file()), None)
            if source is None:
                return refuse("bed_missing")
            if sha256_file(source) != expected:
                return refuse("bed_changed")
            held = track.room_tone
            if (
                held is not None
                and track.room_tone_origin is None
                and is_session_bed(held.path, sid, pid)
                and (ws_dir / held.path).is_file()
                and sha256_file(ws_dir / held.path) == expected
            ):
                landed()
                return refuse("already_current")
            created = not (ws_dir / rel).is_file()
            try:
                if created:
                    copy_file_atomic(source, ws_dir / rel)
                copied = sha256_file(ws_dir / rel)
            except FileNotFoundError:
                return refuse("bed_missing")
            if copied != expected:
                if created:
                    (ws_dir / rel).unlink(missing_ok=True)
                return refuse("bed_changed")
            try:
                reply = self._commit(
                    "replacing room tone",
                    "replace_room_tone_bed",
                    tid,
                    lambda p: _place_session_bed(p, rel=rel, tid=tid, label=label),
                    extra={"session_id": sid, "participant_id": pid},
                )
            except BaseException:
                if created and not _references(self.ws.project, rel):
                    (ws_dir / rel).unlink(missing_ok=True)
                raise
            landed()
            return {**base, **reply}

    def _bed_target(
        self, sid: str, pid: str, track_id: str | None
    ) -> tuple[Track | None, str, str | None]:
        from podcast_mcp.services.record.sessions import load_session_recovery_state
        from podcast_mcp.services.record.track_match import resolve_session_tracks

        project = self.ws.project
        state = load_session_recovery_state(project, sid)
        people = state[0].participants if state is not None else []
        person = next((p for p in people if p.participant_id == pid), None)
        tid = track_id
        if tid is None and state is not None:
            match = resolve_session_tracks(project, sid, people, state[1]).get(pid)
            tid = match.track_id if match is not None else None
        if tid is None:
            return None, pid, "no_track"
        track = project.track_by_id(tid)
        why = _blocked_bed_target(track)
        label = (track.label if track is not None else None) or (
            person.display_name if person is not None else None
        )
        return track, label or pid, why


def _blocked_bed_target(track: Track | None) -> str | None:
    if track is None:
        return "missing_track"
    if track.role != TrackRole.DIALOGUE:
        return "not_dialogue_track"
    return None


def _references(project: EpisodeProject, rel: str) -> bool:
    return any(src.path == rel for src in project.sources) or any(
        t.room_tone is not None and t.room_tone.path == rel for t in project.tracks
    )


def _place_session_bed(
    project: EpisodeProject, *, rel: str, tid: str, label: str
) -> RoomToneBedReply:
    from podcast_mcp.services.record.landing import wav_pcm_info
    from podcast_mcp.services.record.landing_math import duration_s
    from podcast_mcp.services.record.landing_rollback import capture_prior

    why = _blocked_bed_target(project.track_by_id(tid))
    if why is not None:
        raise CodedValueError(f"cannot place a room-tone bed: {why}", code=why)
    prior = capture_prior(
        project, track_id=tid, source_id=room_tone_source_id(tid), rel=rel, room_tone=True
    )
    sample_rate, channels, samples = wav_pcm_info(Path(project.workspace_dir) / rel)
    place_room_tone(
        project,
        track_id=tid,
        label=label,
        rel=rel,
        duration_s=duration_s(samples, sample_rate),
        sample_rate=sample_rate,
        channels=channels,
    )
    record_invalidation(project, track_ids=[tid], reason="other")
    return {
        "replaced": True,
        "path": rel,
        "previous_path": prior.media.path if prior.media is not None else None,
    }
