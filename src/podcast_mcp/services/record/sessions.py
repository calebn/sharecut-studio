"""Read model and persisted recovery metadata of record sessions, open and ended."""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from podcast_mcp.edits.session_suggestions import session_suggestion_for
from podcast_mcp.models import EpisodeProject, workspace_artifacts_dir
from podcast_mcp.services.collaboration import (
    SHARE_KIND_RECORD,
    hidden_from_caller,
    is_live_record_role,
    is_recovery_record_role,
    list_shares,
    share_is_usable,
)
from podcast_mcp.services.record.inbox.private_json import inbox_keys_present
from podcast_mcp.services.record.landing_base import STAGED_TARGET_KINDS
from podcast_mcp.services.record.landing_math import (
    record_session_number,
    record_source_prefix,
    session_landed_before,
)
from podcast_mcp.services.record.names import named_wall, removed_labels, with_labels
from podcast_mcp.services.record.recovery_results import RecoveryLinkSummary
from podcast_mcp.services.record.service import RecordSessionService
from podcast_mcp.services.record.sessions_inbox import InboxFactsBuilder, refusable_people
from podcast_mcp.services.record.sessions_room_tone import (
    session_refused_people,
    session_upload_facts,
    with_room_tone,
)
from podcast_mcp.services.record.sessions_uploads import (
    classify_upload_rows,
    recovery_status,
    sort_takes,
)
from podcast_mcp.services.record.sessions_video import removed_people, session_videos, with_video
from podcast_mcp.services.record.state import (
    MAX_KEEPER_SEGMENTS,
    RECORDED_ROLES,
    ParticipantState,
    PauseEntry,
    RecordRole,
    RecordSnapshot,
    TakeState,
    find_participant,
    owed_segments,
    parse_session_target,
    paused_ms_at,
    recording_ms_at,
)
from podcast_mcp.services.record.undone_takes import undone_segments
from podcast_mcp.services.record.upload import (
    RecordUploadService,
    parse_participant_id,
    parse_session_id,
)
from podcast_mcp.services.record.upload_marks import ROOM_TONE_TAKE_INDEX
from podcast_mcp.util.atomic_file import read_text_shared, retry_windows_sharing
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.coded_error import CodedKeyError, CodedPermissionError
from podcast_mcp.util.project_state import record_session_summaries_lock

log = logging.getLogger(__name__)
_SUMMARIES_NAME = "record_session_summaries.json"
_DEFAULT_SHARE_ORIGIN = "http://127.0.0.1:8765"

_SESSION_ID = re.compile(r"^rec-([0-9a-f]{12})-")


def _session_rows(project: EpisodeProject) -> Mapping[str, list[dict[str, Any]]]:
    rows: dict[str, list[dict[str, Any]]] = {}
    for row in list_shares(project):
        sid = str(row.get("session_id") or "")
        if sid and str(row.get("kind") or "") == SHARE_KIND_RECORD:
            rows.setdefault(sid, []).append(row)
    return rows


def _landed_ids(project: EpisodeProject) -> set[str]:
    ids = {row.session_id for row in project.editorial.record_sessions}
    for clip in project.clips:
        found = _SESSION_ID.match(clip.source_id or "")
        if found:
            ids.add(found.group(1))
    return ids


def _snapshot(
    project: EpisodeProject, session_id: str
) -> tuple[Mapping[str, Any], Mapping[str, str]]:
    """The session's snapshot and track choices; empty when the store holds another session."""
    try:
        service = RecordSessionService(project, session_id=session_id)
        snap = service.snapshot()
        choices = service.track_choices()
    except Exception:
        log.debug("Could not load record session snapshot for %s", session_id, exc_info=True)
        return {}, {}
    return (snap, choices) if snap.get("session_id") == session_id else ({}, {})


def _landed_tracks(project: EpisodeProject, session_id: str, participant_id: str) -> set[str]:
    prefix = record_source_prefix(session_id)
    return {
        clip.track_id
        for clip in project.clips
        if (clip.source_id or "").startswith(prefix)
        and re.match(rf"\d+-{re.escape(participant_id)}-", (clip.source_id or "")[len(prefix) :])
    }


def _landed_segments_in_project(
    project: EpisodeProject, session_id: str, participant_id: str
) -> set[tuple[int, int]]:
    """``(take_index, segment_index)`` pairs present as clips or staged takes for this participant."""
    prefix = record_source_prefix(session_id)
    pat = re.compile(rf"^(\d+)-{re.escape(participant_id)}-(\d+)(?:-|$)")
    found: set[tuple[int, int]] = set()
    for clip in project.clips:
        src = clip.source_id or ""
        if src.startswith(prefix) and (match := pat.match(src[len(prefix) :])):
            found.add((int(match.group(1)), int(match.group(2))))
    suggestion = session_suggestion_for(project, session_id)
    if suggestion is not None:
        for staged in suggestion.takes:
            src = staged.source_id or ""
            if src.startswith(prefix) and (match := pat.match(src[len(prefix) :])):
                found.add((int(match.group(1)), int(match.group(2))))
    return found


def _track_of(
    project: EpisodeProject, session_id: str, participant_id: str, fallback: str | None
) -> str | None:
    """Where the participant's landed clips are; the fallback only when none have landed.

    Clips can be moved after landing, so a track choice or a saved summary is never
    preferred over them. Clips on several tracks report None.
    """
    tracks = _landed_tracks(project, session_id, participant_id)
    if tracks:
        return next(iter(tracks)) if len(tracks) == 1 else None
    return fallback


def _summaries_path(workspace: Path) -> Path:
    return workspace_artifacts_dir(workspace) / _SUMMARIES_NAME


def _read_summaries(workspace: Path) -> Mapping[str, dict[str, Any]] | None:
    """The saved summaries; empty when absent, None when corrupt. Raises OSError on I/O error."""
    path = _summaries_path(workspace)
    try:
        data = json.loads(read_text_shared(path))
    except FileNotFoundError:
        return {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return {sid: row for sid, row in data.items() if isinstance(row, dict)}


def session_summaries_readable(project: EpisodeProject) -> bool:
    """False when the saved summaries exist and cannot be read."""
    try:
        return _read_summaries(project.workspace_path()) is not None
    except OSError:
        return False


def _load_summaries(workspace: Path) -> Mapping[str, dict[str, Any]]:
    try:
        return _read_summaries(workspace) or {}
    except OSError:
        return {}


def _landed_origin_s(row: Mapping[str, Any] | None) -> float | None:
    if not isinstance(row, Mapping):
        return None
    val = row.get("landed_origin_s")
    return float(val) if isinstance(val, int | float) and not isinstance(val, bool) else None


def _mutate_summaries(
    workspace: Path,
    session_id: str,
    merge: Callable[[Mapping[str, Any] | None], Mapping[str, Any] | None],
) -> None:
    """Read-modify-write one session's entry in ``record_session_summaries.json`` under lock."""
    with record_session_summaries_lock(workspace):
        saved = _read_summaries(workspace)
        if saved is None:
            path = _summaries_path(workspace)
            aside = path.with_name(f"{path.name}.corrupt-{time.time_ns()}")
            retry_windows_sharing(lambda: path.replace(aside))
            log.warning("unreadable record session summaries kept at %s", aside)
            saved = {}
        updated = merge(saved.get(session_id))
        if updated is None:
            return
        rows = dict(saved)
        rows[session_id] = dict(updated)
        write_json_atomic(_summaries_path(workspace), rows, ensure_ascii=False)


def _persisted_takes(snap: Mapping[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw in snap.get("takes") or []:
        take = TakeState.model_validate(raw)
        wall = take.stopped_wall_ms or int(snap.get("server_time_ns") or 0) // 1_000_000
        consented = list(take.consented_participant_ids)
        out.append(
            {
                "take_index": take.take_index,
                "recording_ms": recording_ms_at(take, wall_ms=wall),
                "started_wall_ms": take.session_start_wall_ms,
                "session_start_wall_ms": take.session_start_wall_ms,
                "session_start_iso": take.session_start_iso,
                "stopped_wall_ms": take.stopped_wall_ms,
                "paused_ms": paused_ms_at(take, wall_ms=wall),
                "pauses": [entry.model_dump() for entry in take.pauses],
                "consented_participants": consented,
                "consented_participant_ids": consented,
                "segment_reports": dict(take.segment_reports),
                "consent_windows": take.model_dump(mode="json")["consent_windows"],
            }
        )
    return out


def _persisted_participants(
    project: EpisodeProject,
    session_id: str,
    snap: Mapping[str, Any],
    choices: Mapping[str, str],
    persisted_takes: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for person in snap.get("participants") or []:
        pid = str(person["participant_id"])
        consented_takes = sorted(
            int(take["take_index"])
            for take in persisted_takes
            if pid in (take.get("consented_participants") or ())
        )
        consented_wall = person.get("consented_wall_ms")
        removed_at = {
            key: int(person[key])
            for key in ("removed_wall_ms", "removed_clock_ms")
            if person.get(key) is not None
        }
        out.append(
            {
                "participant_id": pid,
                "display_name": str(person["display_name"]),
                "role": str(person["role"]),
                "track_id": _track_of(project, session_id, pid, choices.get(pid)),
                "removed": bool(person.get("removed", False)),
                **removed_at,
                "consented": person.get("consented"),
                "consented_wall_ms": None if consented_wall is None else int(consented_wall),
                "consented_takes": consented_takes,
                "joined_wall_ms": int(person.get("joined_wall_ms") or 0),
                **named_wall(person),
            }
        )
    return out


def persist_session_summary(project: EpisodeProject, session_id: str) -> None:
    """Keep a session's takes, participants, consent, target and track choices across store resets.

    Nothing is saved for a session the store holds no takes or participants for, nor while its
    take is still running (a later save, once it stops, has the whole take). Updates an existing
    summary when the live session gains stopped takes or changes participant/consent/removal/track
    state, and never overwrites a non-empty summary with an empty or shrunken snapshot. A corrupt
    sidecar is renamed aside, never overwritten; transient I/O errors leave it untouched. Never
    raises.
    """
    try:
        snap, choices = _snapshot(project, session_id)
        if not snap or not (snap.get("takes") or snap.get("participants")):
            return
        if snap.get("state") in ("recording", "paused"):
            return
        takes = _persisted_takes(snap)
        participants = _persisted_participants(project, session_id, snap, choices, takes)
        entry: dict[str, Any] = {
            "session_id": session_id,
            "target": parse_session_target(snap.get("target")).model_dump(),
            "takes": takes,
            "participants": participants,
            "track_choices": dict(choices),
        }

        def _merge(existing: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
            merged = dict(entry)
            if existing is not None:
                prev_origin = _landed_origin_s(existing)
                if prev_origin is not None:
                    merged["landed_origin_s"] = prev_origin
                if existing == merged or len(takes) < len(existing.get("takes") or []):
                    return None
            return merged

        _mutate_summaries(project.workspace_path(), session_id, _merge)
    except Exception:
        log.exception("could not persist the summary of record session %s", session_id)


def load_session_landed_origin_s(project: EpisodeProject, session_id: str) -> float | None:
    """Return the persisted ``end``-target landing origin for ``session_id``, if recorded."""
    return _landed_origin_s(_load_summaries(project.workspace_path()).get(session_id))


def record_session_landed_origin_s(
    project: EpisodeProject, session_id: str, origin_s: float
) -> None:
    """Persist an ``end``-target session's landing origin in ``record_session_summaries.json``."""
    try:
        origin = float(origin_s)

        def _merge(existing: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
            if existing is not None:
                if _landed_origin_s(existing) == origin:
                    return None
                return {**existing, "landed_origin_s": origin}
            return {
                "session_id": session_id,
                "takes": [],
                "participants": [],
                "landed_origin_s": origin,
            }

        _mutate_summaries(project.workspace_path(), session_id, _merge)
    except Exception:
        log.exception("could not persist landed origin for record session %s", session_id)


def _snapshot_from_summary(
    session_id: str, saved: Mapping[str, Any]
) -> tuple[RecordSnapshot, dict[str, str]]:
    takes: list[TakeState] = []
    for raw in saved.get("takes") or []:
        if not isinstance(raw, Mapping):
            continue
        start_wall = int(raw.get("session_start_wall_ms") or raw.get("started_wall_ms") or 0)
        stopped_wall = raw.get("stopped_wall_ms")
        if stopped_wall is None and raw.get("recording_ms") is not None:
            stopped_wall = start_wall + int(raw["recording_ms"]) + int(raw.get("paused_ms") or 0)
        raw_pauses = raw.get("pauses") or []
        pauses = [PauseEntry.model_validate(p) for p in raw_pauses if isinstance(p, Mapping)]
        consented = raw.get("consented_participant_ids") or raw.get("consented_participants") or []
        takes.append(
            TakeState(
                take_index=int(raw["take_index"]),
                session_start_wall_ms=start_wall,
                session_start_iso=str(raw.get("session_start_iso") or ""),
                stopped_wall_ms=None if stopped_wall is None else int(stopped_wall),
                pauses=pauses,
                consented_participant_ids=[str(pid) for pid in consented],
                segment_reports={
                    str(k): int(v) for k, v in dict(raw.get("segment_reports") or {}).items()
                },
                consent_windows=raw.get("consent_windows") or {},
            )
        )
    participants: list[ParticipantState] = []
    for raw in saved.get("participants") or []:
        if not isinstance(raw, Mapping) or not raw.get("participant_id"):
            continue
        role_raw = str(raw.get("role") or "guest")
        role: RecordRole
        if role_raw == "host":
            role = "host"
        elif role_raw == "producer":
            role = "producer"
        else:
            role = "guest"
        consented_val = raw.get("consented")
        if consented_val is None and raw.get("consented_takes"):
            consented_val = True
        consented_wall = raw.get("consented_wall_ms")
        participants.append(
            ParticipantState(
                participant_id=str(raw["participant_id"]),
                role=role,
                display_name=str(raw.get("display_name") or raw["participant_id"]),
                connected=False,
                consented=None if consented_val is None else bool(consented_val),
                consented_wall_ms=None if consented_wall is None else int(consented_wall),
                joined_wall_ms=int(raw.get("joined_wall_ms") or 0),
                named_wall_ms=raw.get("named_wall_ms"),
                removed=bool(raw.get("removed", False)),
                removed_wall_ms=raw.get("removed_wall_ms"),
                removed_clock_ms=raw.get("removed_clock_ms"),
            )
        )
    snap = RecordSnapshot(
        session_id=session_id,
        state="stopped",
        take_index=takes[-1].take_index if takes else -1,
        takes=takes,
        participants=participants,
        target=parse_session_target(saved.get("target")),
    )
    choices = {str(k): str(v) for k, v in dict(saved.get("track_choices") or {}).items() if k and v}
    return snap, choices


def load_session_recovery_state(
    project: EpisodeProject, session_id: str
) -> tuple[RecordSnapshot, dict[str, str]] | None:
    """Load a session's snapshot and track choices from live sync.db or persisted summaries."""
    sid = parse_session_id(session_id)
    snap, choices = _snapshot(project, sid)
    if snap and snap.get("session_id") == sid:
        return RecordSnapshot.model_validate(snap), dict(choices)
    saved = _load_summaries(project.workspace_path()).get(sid)
    if saved is None:
        return None
    return _snapshot_from_summary(sid, saved)


def saved_session_snapshot(project: EpisodeProject, session_id: str) -> RecordSnapshot | None:
    """The saved summary's snapshot of an ended session, or None."""
    sid = parse_session_id(session_id)
    saved = _load_summaries(project.workspace_path()).get(sid)
    return None if saved is None else _snapshot_from_summary(sid, saved)[0]


def validate_recovery_eligibility(
    project: EpisodeProject, session_id: str, participant_id: str
) -> tuple[RecordSnapshot, ParticipantState, list[TakeState]]:
    """Fail-closed eligibility check for recovery link creation and guest recovery bootstrap."""
    sid = parse_session_id(session_id)
    pid = parse_participant_id(participant_id)
    state = load_session_recovery_state(project, sid)
    if state is None:
        raise CodedKeyError(f"record session not found: {sid}", code="record_session_not_found")
    snap, _choices = state
    person = find_participant(snap, pid)
    if person is None:
        raise CodedPermissionError(
            "participant not found in this recording session",
            code="record_recovery_forbidden",
        )
    if person.removed:
        raise CodedPermissionError(
            "removed participant cannot recover audio",
            code="record_recovery_forbidden",
        )
    if person.role not in RECORDED_ROLES:
        raise CodedPermissionError(
            "only recorded participants can recover audio",
            code="record_recovery_forbidden",
        )
    tombstoned = RecordUploadService(project).tombstoned_takes(sid)
    consented_takes = [
        take
        for take in snap.takes
        if take.take_index not in tombstoned and pid in take.consented_participant_ids
    ]
    if not consented_takes:
        raise CodedPermissionError(
            "participant has no consented recorded takes",
            code="record_recovery_forbidden",
        )
    return snap, person, consented_takes


def _takes(snap: Mapping[str, Any]) -> list[dict[str, int]]:
    out = []
    for raw in snap.get("takes") or []:
        take = TakeState.model_validate(raw)
        wall = take.stopped_wall_ms or int(snap.get("server_time_ns") or 0) // 1_000_000
        out.append(
            {"take_index": take.take_index, "recording_ms": recording_ms_at(take, wall_ms=wall)}
        )
    return out


def _read_model_takes(saved: Mapping[str, Any]) -> list[dict[str, int]]:
    return [
        {
            "take_index": int(raw["take_index"]),
            "recording_ms": int(raw["recording_ms"]),
        }
        for raw in saved.get("takes") or []
        if isinstance(raw, Mapping) and "take_index" in raw and "recording_ms" in raw
    ]


def _participants(
    project: EpisodeProject, session_id: str, snap: Mapping[str, Any], choices: Mapping[str, str]
) -> list[dict[str, Any]]:
    return [
        {
            "participant_id": person["participant_id"],
            "display_name": person["display_name"],
            "role": person["role"],
            "track_id": _track_of(
                project, session_id, person["participant_id"], choices.get(person["participant_id"])
            ),
        }
        for person in snap.get("participants") or []
        if not person.get("removed")
    ]


def _consented_takes_by_participant(
    snap: Mapping[str, Any],
    saved: Mapping[str, Any],
    tombstoned: set[int],
) -> Mapping[str, list[int]]:
    by_pid: dict[str, set[int]] = {}
    if snap:
        for raw in snap.get("takes") or []:
            if not isinstance(raw, Mapping) or "take_index" not in raw:
                continue
            take_idx = int(raw["take_index"])
            if take_idx in tombstoned:
                continue
            for pid in raw.get("consented_participant_ids") or ():
                by_pid.setdefault(str(pid), set()).add(take_idx)
        return {pid: sorted(takes) for pid, takes in by_pid.items()}
    for raw in saved.get("takes") or []:
        if not isinstance(raw, Mapping) or "take_index" not in raw:
            continue
        take_idx = int(raw["take_index"])
        if take_idx in tombstoned:
            continue
        for pid in raw.get("consented_participant_ids") or raw.get("consented_participants") or ():
            by_pid.setdefault(str(pid), set()).add(take_idx)
    for person in saved.get("participants") or []:
        if not isinstance(person, Mapping) or not person.get("participant_id"):
            continue
        pid = str(person["participant_id"])
        for take_idx in person.get("consented_takes") or ():
            idx = int(take_idx)
            if idx not in tombstoned:
                by_pid.setdefault(pid, set()).add(idx)
    return {pid: sorted(takes) for pid, takes in by_pid.items()}


def _active_recovery_link(
    recovery_rows: Sequence[Mapping[str, Any]],
    participant_id: str,
    *,
    public_base_url: str | None,
) -> RecoveryLinkSummary | None:
    base = (public_base_url or _DEFAULT_SHARE_ORIGIN).rstrip("/")
    for row in reversed(recovery_rows):
        if (
            str(row.get("participant_id") or "") == participant_id
            and row.get("token")
            and share_is_usable(dict(row))
            and not hidden_from_caller(row)
        ):
            token = str(row["token"])
            return {
                "id": str(row.get("id") or ""),
                "token": token,
                "url": f"{base}/rec/{token}",
                "expires_at": None if row.get("expires_at") is None else str(row["expires_at"]),
            }
    return None


def _attach_recovery_fields(
    project: EpisodeProject,
    session_id: str,
    people: list[dict[str, Any]],
    *,
    typed_snap: RecordSnapshot | None,
    consented_by_pid: Mapping[str, list[int]],
    upload_segments: Sequence[Mapping[str, Any]],
    inbox: InboxFactsBuilder,
    recovery_rows: Sequence[Mapping[str, Any]],
    tombstoned: set[int],
    public_base_url: str | None,
) -> list[dict[str, Any]]:
    by_pid_rows: dict[str, list[Mapping[str, Any]]] = {}
    for seg in upload_segments:
        if int(seg["take_index"]) in tombstoned:
            continue
        by_pid_rows.setdefault(str(seg["participant_id"]), []).append(seg)

    takes_by_index = (
        {t.take_index: t for t in typed_snap.takes if t.take_index not in tombstoned}
        if typed_snap is not None
        else {}
    )
    people_by_pid = (
        {p.participant_id: p for p in typed_snap.participants} if typed_snap is not None else {}
    )

    enriched: list[dict[str, Any]] = []
    for person in people:
        pid = str(person["participant_id"])
        role = str(person.get("role") or "guest")
        person_state = people_by_pid.get(pid)
        consented = list(consented_by_pid.get(pid, ())) if role in RECORDED_ROLES else []
        rows = by_pid_rows.get(pid, [])
        project_landed_segs = {
            (t_idx, s_idx)
            for t_idx, s_idx in _landed_segments_in_project(project, session_id, pid)
            if t_idx not in tombstoned
        }

        rowset = classify_upload_rows(rows)
        land_failed_segs = rowset.land_failed
        sending_segs = rowset.sending
        have_max_by_take = rowset.have_max_by_take
        conflict_reason = rowset.conflict_reason

        # A segment pickup saw is owed like any other, though nothing of it is stored.
        noted_segs = {
            (n.take_index, n.segment_index)
            for n in inbox.noted
            if n.participant_id == pid
            and n.take_index != ROOM_TONE_TAKE_INDEX
            and n.take_index not in tombstoned
        }
        for take_idx, seg_idx in project_landed_segs | noted_segs:
            have_max_by_take[take_idx] = max(have_max_by_take.get(take_idx, -1), seg_idx)

        # Held beats a clip: pickup can place a file and die before marking it.
        landed_segs = (
            (rowset.landed | project_landed_segs) - land_failed_segs - sending_segs - rowset.held
        )
        owed: dict[int, int] = {}
        reported_none: set[int] = set()
        for take_idx in consented:
            take_state = takes_by_index.get(take_idx)
            if take_state is not None and take_state.segment_reports.get(pid) == 0:
                reported_none.add(take_idx)
            if take_state is not None and person_state is not None:
                owed[take_idx] = owed_segments(
                    take_state, person_state, have_max_by_take.get(take_idx, -1)
                )
            elif role == "guest":
                owed[take_idx] = min(
                    max(1, have_max_by_take.get(take_idx, -1) + 1), MAX_KEEPER_SEGMENTS
                )
        undone = {
            take_idx
            for _, take_idx, seg_idx in (
                undone_segments(project, session_id, rows, {pid: role}, typed_snap.takes)
                if typed_snap is not None and typed_snap.target.kind not in STAGED_TARGET_KINDS
                else ()
            )
            if (take_idx, seg_idx) in rowset.landed
        }
        takes = sort_takes(rowset, landed_segs, consented, owed, reported_none, undone)
        inbox.person(pid, rows, landed_segs, rowset.held | land_failed_segs | sending_segs, owed)

        status = recovery_status(
            takes.land_failed, takes.sending, takes.missing, takes.undone, takes.not_recorded
        )
        enriched.append(
            {
                **person,
                "recovery_status": status,
                "missing_takes": takes.missing,
                "landed_takes": takes.landed,
                "land_failed_takes": takes.land_failed,
                "not_recorded_takes": takes.not_recorded,
                "undone_takes": takes.undone,
                "held_takes": sorted({t for t, _ in rowset.held}),
                "conflict_reason": conflict_reason,
                "recovery_link": _active_recovery_link(
                    recovery_rows, pid, public_base_url=public_base_url
                ),
            }
        )
    return enriched


def _ended_at(rows: list[dict[str, Any]]) -> str | None:
    stamps = [str(row["revoked_at"]) for row in rows if row.get("revoked_at")]
    return max(stamps) if stamps and not any(share_is_usable(row) for row in rows) else None


def list_record_sessions(
    project: EpisodeProject, *, public_base_url: str | None = None
) -> list[dict[str, Any]]:
    """Every record session with a room or a landing, oldest to newest. Never writes.

    Ordered by the first link's creation time; a session with no link row sorts first, by number.
    """
    rows = _session_rows(project)
    landed_ids = _landed_ids(project)
    summaries = _load_summaries(project.workspace_path())
    numbers = {row.session_id: row for row in project.editorial.record_sessions}
    uploader = RecordUploadService(project)
    keyed, now_ms = inbox_keys_present(), time.time_ns() // 1_000_000
    out: list[tuple[tuple[str, int], dict[str, Any]]] = []
    for sid in rows.keys() | landed_ids:
        snap, choices = _snapshot(project, sid)
        saved = summaries.get(sid) or {}
        takes = _takes(snap) if snap else _read_model_takes(saved)
        base_people = (
            _participants(project, sid, snap, choices)
            if snap
            else [
                {
                    "participant_id": p["participant_id"],
                    "display_name": p["display_name"],
                    "role": p["role"],
                    "track_id": _track_of(project, sid, p["participant_id"], p.get("track_id")),
                }
                for p in saved.get("participants") or []
                if isinstance(p, Mapping) and not p.get("removed")
            ]
        )
        stored = numbers.get(sid)
        share_rows = rows.get(sid, [])
        live_rows = [row for row in share_rows if is_live_record_role(row.get("role"))]
        recovery_rows = [row for row in share_rows if is_recovery_record_role(row.get("role"))]
        tombstoned, upload_segments, room_tone_rows, noted = session_upload_facts(uploader, sid)
        typed_snap: RecordSnapshot | None = None
        if snap:
            typed_snap = RecordSnapshot.model_validate(
                snap if "session_id" in snap else {**snap, "session_id": sid}
            )
        elif saved:
            typed_snap, _ = _snapshot_from_summary(sid, saved)
        base_people = with_labels(base_people, typed_snap)
        consented_by_pid = _consented_takes_by_participant(snap, saved, tombstoned)
        refused = session_refused_people(uploader, sid)
        inbox = InboxFactsBuilder(
            noted,
            tombstoned,
            removed_labels(typed_snap),
            room_tone_rows,
            refused=refused,
            refusable=refusable_people(typed_snap, tombstoned, now_ms) if keyed else frozenset(),
        )
        people = with_room_tone(
            _attach_recovery_fields(
                project,
                sid,
                base_people,
                typed_snap=typed_snap,
                consented_by_pid=consented_by_pid,
                upload_segments=upload_segments,
                inbox=inbox,
                recovery_rows=recovery_rows,
                tombstoned=tombstoned,
                public_base_url=public_base_url,
            ),
            room_tone_rows,
            project,
            sid,
        )
        ended = not any(share_is_usable(row) for row in live_rows)
        video = session_videos(
            project, sid, typed_snap, ended=ended, tombstoned=tombstoned, refused=refused
        )
        videos = video.by_person
        target = (
            stored.target_kind
            if stored
            else (snap.get("target") or saved.get("target") or {}).get("kind")
        )
        item = {
            "session_id": sid,
            "number": stored.number if stored else None,
            "planned_number": stored.number if stored else record_session_number(project, sid),
            "name": stored.name if stored else None,
            "state": "ended" if ended else "open",
            "video_status": video.status,
            "target_kind": target,
            "takes": takes,
            "inbox_facts": inbox.facts(),
            "participants": with_video(people, typed_snap, videos, tombstoned),
            "removed_people": with_labels(
                removed_people(typed_snap, videos, tombstoned), typed_snap
            ),
            "landed": sid in landed_ids or session_landed_before(project, sid),
            "ended_at": _ended_at(live_rows),
        }
        created = min(
            (str(row.get("created_at") or "") for row in (live_rows or share_rows)),
            default="",
        )
        out.append(((created, stored.number if stored else 0), item))
    return [item for _key, item in sorted(out, key=lambda pair: (*pair[0], pair[1]["session_id"]))]
