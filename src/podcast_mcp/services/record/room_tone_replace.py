"""The record side of giving a track the room-tone bed a session kept (#1216)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Generic, TypeVar

from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
from podcast_mcp.models import EpisodeProject, Track
from podcast_mcp.services.record.landing_drift import wav_pcm_info
from podcast_mcp.services.record.landing_lock import room_land_lock
from podcast_mcp.services.record.landing_math import duration_s
from podcast_mcp.services.record.landing_rollback import capture_prior
from podcast_mcp.services.record.landing_room_tone import (
    bed_sha_prefix,
    is_session_bed,
    room_tone_bed_owner,
    room_tone_bed_rel,
    room_tone_raw_rel,
    session_bed_asks,
)
from podcast_mcp.services.record.names import display_labels
from podcast_mcp.services.record.sessions import load_session_recovery_state
from podcast_mcp.services.record.track_match import resolve_session_tracks
from podcast_mcp.services.record.upload import (
    ROOM_TONE_HELD_REASON,
    ROOM_TONE_KEPT_REASON,
    ROOM_TONE_SEGMENT_INDEX,
    ROOM_TONE_TAKE_INDEX,
    RecordUploadService,
)
from podcast_mcp.util.atomic_json import copy_file_atomic
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.workspace_admission import operation, project_ref

T = TypeVar("T")


@dataclass(frozen=True)
class SessionBedTarget:
    track_id: str | None
    label: str


@dataclass(frozen=True)
class SessionBedReplace(Generic[T]):
    reason: str | None = None
    committed: T | None = None


def session_bed_target(
    project: EpisodeProject, session_id: str, participant_id: str, track_id: str | None
) -> SessionBedTarget:
    state = load_session_recovery_state(project, session_id)
    people = state[0].participants if state is not None else []
    person = next((p for p in people if p.participant_id == participant_id), None)
    tid = track_id
    if tid is None and state is not None:
        match = resolve_session_tracks(project, session_id, people, state[1]).get(participant_id)
        tid = match.track_id if match is not None else None
    track = project.track_by_id(tid) if tid is not None else None
    label = (track.label if track is not None else None) or (
        display_labels(people)[person.participant_id] if person is not None else None
    )
    return SessionBedTarget(tid, label or participant_id)


def replace_session_bed(
    project: EpisodeProject,
    *,
    session_id: str,
    participant_id: str,
    track: Track,
    commit: Callable[[str], T],
    current_project: Callable[[], EpisodeProject],
) -> SessionBedReplace[T]:
    sid, pid = session_id, participant_id
    ws_dir = Path(project.workspace_dir)
    with operation(project_ref(project)), room_land_lock(project.workspace_path(), sid):
        uploads = RecordUploadService(project)
        row = next(iter(uploads.room_tone_status(session_id=sid, participant_id=pid)), None)
        if row is None or not row.get("file_ack") or not row.get("file_sha256"):
            return SessionBedReplace("no_bed")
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
            return SessionBedReplace("bed_missing")
        if sha256_file(source) != expected:
            return SessionBedReplace("bed_changed")
        held = track.room_tone
        if (
            held is not None
            and track.room_tone_origin is None
            and is_session_bed(held.path, sid, pid)
            and (ws_dir / held.path).is_file()
            and sha256_file(ws_dir / held.path) == expected
        ):
            landed()
            return SessionBedReplace("already_current")
        created = not (ws_dir / rel).is_file()
        try:
            if created:
                copy_file_atomic(source, ws_dir / rel)
            copied = sha256_file(ws_dir / rel)
        except FileNotFoundError:
            return SessionBedReplace("bed_missing")
        if copied != expected:
            if created:
                (ws_dir / rel).unlink(missing_ok=True)
            return SessionBedReplace("bed_changed")
        try:
            committed = commit(rel)
        except BaseException:
            if created and not _references(current_project(), rel):
                (ws_dir / rel).unlink(missing_ok=True)
            raise
        landed()
        return SessionBedReplace(None, committed)


def keep_session_bed(
    project: EpisodeProject, *, session_id: str, participant_id: str
) -> str | None:
    """Tell landing the host keeps the track's bed: the refusal reason, or None once it is kept."""
    sid, pid = session_id, participant_id
    with operation(project_ref(project)), room_land_lock(project.workspace_path(), sid):
        uploads = RecordUploadService(project)
        row = next(iter(uploads.room_tone_status(session_id=sid, participant_id=pid)), None)
        if row is None or not row.get("file_ack") or not row.get("file_sha256"):
            return "no_bed"
        reason = row.get("land_conflict_reason")
        if reason == ROOM_TONE_KEPT_REASON:
            return None
        if reason != ROOM_TONE_HELD_REASON:
            return "not_waiting"
        changed = uploads.mark_land_held(
            session_id=sid,
            participant_id=pid,
            file_sha256=str(row["file_sha256"]),
            reason=ROOM_TONE_KEPT_REASON,
        )
        return None if changed else "not_waiting"


def staged_bed_replace_ask(project: EpisodeProject, track_id: str, rel: str) -> bool:
    """Whether accepting a staged bed at ``rel`` would swap a bed the host did not give up."""
    owner = room_tone_bed_owner(rel)
    if owner is None:
        return False
    uploads = RecordUploadService(project)
    row = next(iter(uploads.room_tone_status(session_id=owner[0], participant_id=owner[1])), None)
    sid, pid = owner
    prefix = bed_sha_prefix(rel, sid, pid)
    device: str | None = None
    if prefix is not None:
        if row is not None and str(row.get("file_sha256") or "").startswith(prefix):
            device = row.get("input_device")
        else:
            device = uploads.landed_input_device(sid, pid, prefix)
    return session_bed_asks(
        project,
        uploads,
        track_id,
        sid,
        {"participant_id": pid, "file_sha256": prefix, "input_device": device},
    )


def hold_staged_beds(project: EpisodeProject, asked: Sequence[Mapping[str, str]]) -> None:
    """Mark the staged beds an Accept left off the track as waiting for the host."""
    uploads = RecordUploadService(project)
    ws_dir = Path(project.workspace_dir)
    for bed in asked:
        owner = room_tone_bed_owner(bed["path"])
        if owner is None:
            continue
        sid, pid = owner
        with room_land_lock(project.workspace_path(), sid):
            staged = ws_dir / bed["path"]
            if not staged.is_file():
                continue
            uploads.mark_land_held(
                session_id=sid,
                participant_id=pid,
                file_sha256=sha256_file(staged),
                reason=ROOM_TONE_HELD_REASON,
            )


def prior_bed_path(project: EpisodeProject, *, track_id: str, rel: str) -> str | None:
    prior = capture_prior(
        project, track_id=track_id, source_id=room_tone_source_id(track_id), rel=rel, room_tone=True
    )
    return prior.media.path if prior.media is not None else None


def session_bed_audio(project: EpisodeProject, rel: str) -> tuple[float, int, int]:
    sample_rate, channels, samples = wav_pcm_info(Path(project.workspace_dir) / rel)
    return duration_s(samples, sample_rate), sample_rate, channels


def _references(project: EpisodeProject, rel: str) -> bool:
    return any(src.path == rel for src in project.sources) or any(
        t.room_tone is not None and t.room_tone.path == rel for t in project.tracks
    )
