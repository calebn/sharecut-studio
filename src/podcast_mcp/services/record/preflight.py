"""Mint preflight: does the current room hold a stopped take that is not saved to the episode?"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from podcast_mcp.edits.session_suggestions import session_suggestion_for
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record import room_clock
from podcast_mcp.services.record.landing_base import STAGED_TARGET_KINDS
from podcast_mcp.services.record.preflight_results import UnsavedFields
from podcast_mcp.services.record.service import RecordSessionService, _store_for, record_hub_key
from podcast_mcp.services.record.state import (
    ParticipantState,
    RecordSnapshot,
    TakeState,
    owed_segments,
    removed_send_limits,
)
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.upload_verified import refused_people

#: How long an upload counts as "saving" after the latest trusted Stop, saved chunk (on any of
#: that person's segments) or rejoin of that person. Later than this it is "never finished":
#: reported, but it no longer blocks land-first.
UPLOAD_GRACE_MS = 10 * 60 * 1000
#: Timestamps further ahead than this are not trusted (see ``_quiet_ms``).
CLOCK_SKEW_MS = 60 * 1000


@dataclass(frozen=True)
class Unsaved:
    """Stopped takes of the active room whose recordings are not on the episode.

    ``takes``: every take with something unsaved. ``landable``: takes with a finished
    recording a land can save. ``saving``: takes with an upload still within the grace
    window. ``stalled``: recordings that never finished (a partial upload gone quiet,
    a removed guest's partial upload they can no longer send, or nothing arriving after the
    grace window); a land cannot save them. ``closed``: the room's staged session was already accepted or skipped,
    so landing refuses its newer takes (set only while something is landable or saving).
    """

    takes: int = 0
    landable: int = 0
    saving: int = 0
    stalled: int = 0
    closed: bool = False


def _owed_segments(take: TakeState, person: ParticipantState, have_max: int) -> int:
    return owed_segments(take, person, have_max)


def _quiet_ms(now: int, *stamps: int | None) -> int | None:
    latest = max(
        (stamp for stamp in stamps if stamp is not None and stamp <= now + CLOCK_SKEW_MS),
        default=None,
    )
    return max(0, now - latest) if latest is not None else None


def _now_ms(project: EpisodeProject) -> int:
    return room_clock.now_ms(record_hub_key(project))


def unsaved_takes(project: EpisodeProject, *, now_wall_ms: int | None = None) -> Unsaved:
    """Count the active room's stopped, not-discarded takes with a recording not on the episode."""
    session_id = RecordSessionService.active_session_id(project)
    raw = _store_for(project).get_snapshot() if session_id else None
    if not session_id or not raw:
        return Unsaved()
    snap = RecordSnapshot.model_validate(raw)
    room_clock.keep(record_hub_key(project), snap)
    now = _now_ms(project) if now_wall_ms is None else now_wall_ms
    uploads = RecordUploadService(project)
    exclusions = uploads.exclusions(session_id)
    for take in snap.takes:
        take.excluded_segments = exclusions.get(take.take_index, {})
    rows = uploads.status(session_id=session_id)["segments"]
    tombstoned = uploads.tombstoned_takes(session_id)
    refused = refused_people(uploads, session_id)
    by_pid = {p.participant_id: p for p in snap.participants}
    have = {(int(r["take_index"]), str(r["participant_id"]), int(r["segment_index"])) for r in rows}
    have_max: dict[tuple[int, str], int] = {}
    for take_index, pid, segment in have:
        have_max[(take_index, pid)] = max(have_max.get((take_index, pid), -1), segment)
    last_part_ms: dict[str, int] = {}
    ahead_ms = room_clock.ahead_ms(record_hub_key(project))
    for row in rows:
        if row.get("file_ack") or row.get("landed"):
            continue
        seen = uploads.segment_last_activity_ms(
            session_id,
            int(row["take_index"]),
            str(row["participant_id"]),
            int(row["segment_index"]),
        )
        if seen is not None:
            seen += ahead_ms
        if seen is not None and seen <= now + CLOCK_SKEW_MS:
            pid = str(row["participant_id"])
            last_part_ms[pid] = max(last_part_ms.get(pid, 0), seen)
    landable: set[int] = set()
    saving: set[int] = set()
    stalled: set[tuple[int, str, int]] = set()
    for take in snap.takes:
        if take.stopped_wall_ms is None or take.take_index in tombstoned:
            continue
        index = take.take_index
        for row in rows:
            if int(row["take_index"]) != index or row.get("landed"):
                continue
            pid, segment = str(row["participant_id"]), int(row["segment_index"])
            if row.get("file_ack"):
                landable.add(index)
                continue
            person = by_pid.get(pid)
            quiet = _quiet_ms(
                now,
                last_part_ms.get(pid),
                person.connected_wall_ms if person else None,
                person.removed_wall_ms if person else None,
                take.stopped_wall_ms,
            )
            cannot_send = (
                person is not None
                and person.removed
                and (pid in refused or index not in removed_send_limits(snap, pid, now_wall_ms=now))
            )
            if cannot_send or quiet is None or quiet > UPLOAD_GRACE_MS:
                stalled.add((index, pid, segment))
            else:
                saving.add(index)
        # Each consenting recorded person owes the segments they reported (a guest with no report,
        # the inferred count); none yet is "saving" for the grace window after Stop, then stalled.
        # A removed person with no upload at all is not known. A guest who reported and then
        # declined is no longer consented but still owes what they reported.
        for pid in dict.fromkeys([*take.consented_participant_ids, *take.segment_reports]):
            person = by_pid.get(pid)
            if person is None or person.removed:
                continue
            quiet = _quiet_ms(
                now,
                last_part_ms.get(pid),
                person.connected_wall_ms if person else None,
                take.stopped_wall_ms,
            )
            for segment in range(_owed_segments(take, person, have_max.get((index, pid), -1))):
                if (index, pid, segment) in have or segment in take.excluded_segments.get(pid, ()):
                    continue
                if quiet is None or quiet > UPLOAD_GRACE_MS:
                    stalled.add((index, pid, segment))
                else:
                    saving.add(index)
    landable -= saving
    all_takes = landable | saving | {index for index, _pid, _seg in stalled}
    if not all_takes:
        return Unsaved()
    held = (
        session_suggestion_for(project, session_id)
        if snap.target.kind in STAGED_TARGET_KINDS
        else None
    )
    return Unsaved(
        takes=len(all_takes),
        landable=len(landable),
        saving=len(saving),
        stalled=len(stalled),
        closed=bool(landable or saving) and held is not None and held.status != "pending",
    )


def land_first_would_work(unsaved: Unsaved) -> bool:
    """True when a land can save something now: a finished recording, nothing still saving."""
    return unsaved.landable > 0 and not unsaved.saving and not unsaved.closed


def unsaved_fields(unsaved: Unsaved) -> UnsavedFields:
    return {
        "unlanded_take": unsaved.takes > 0,
        "unlanded_takes": unsaved.takes,
        "unlanded_saving": unsaved.saving,
        "unlanded_stalled": unsaved.stalled,
        "land_first_possible": land_first_would_work(unsaved),
    }


def with_unsaved_takes(project: EpisodeProject, snapshot: Mapping[str, Any]) -> Mapping[str, Any]:
    """The host record snapshot plus the mint preflight fields."""
    return {**snapshot, **unsaved_fields(unsaved_takes(project))}


def _takes(count: int) -> str:
    return "1 stopped take" if count == 1 else f"{count} stopped takes"


def _recordings(count: int) -> str:
    return "1 recording" if count == 1 else f"{count} recordings"


def describe_unsaved_takes(unsaved: Unsaved) -> str:
    """Plain sentences for CLI, MCP and HTTP callers; the same words everywhere."""
    parts: list[str] = []
    if unsaved.landable:
        it = "it" if unsaved.landable == 1 else "them"
        parts.append(
            f"{_takes(unsaved.landable)} in this room "
            f"{'is' if unsaved.landable == 1 else 'are'} not saved to the episode yet, "
            f"and a new room leaves {it} behind."
        )
    if unsaved.saving:
        parts.append(f"{_takes(unsaved.saving)} still saving.")
    if unsaved.stalled:
        parts.append(
            f"{_recordings(unsaved.stalled)} never finished uploading and cannot be saved."
        )
    if unsaved.closed:
        parts.append(
            "This room's session was already accepted or skipped, so its newer takes "
            "cannot be saved."
        )
    if land_first_would_work(unsaved):
        parts.append("Save before starting a new room, or start anyway.")
    elif unsaved.landable or unsaved.saving:
        many = unsaved.landable + unsaved.saving > 1
        parts.append(f"Start anyway to leave {'them' if many else 'it'} behind.")
    return " ".join(parts)


def refuse_land_first(unsaved: Unsaved, *, after_land: bool) -> str | None:
    """Why land-first cannot go ahead (None when it can)."""
    if not (unsaved.landable or unsaved.saving):
        return None
    if unsaved.saving:
        return (
            f"{_takes(unsaved.saving)} still saving. A recording counts as saving until 10 "
            "minutes pass with nothing new from that person (no upload and no rejoin since "
            "Stop). Wait for them to finish, or start anyway. No new room was started."
        )
    if unsaved.closed:
        return (
            "This room's session was already accepted or skipped, so its newer takes "
            "cannot be saved. No new room was started; start anyway to leave them behind."
        )
    if after_land:
        return (
            f"{_takes(unsaved.landable)} could not be saved. No new room was started; "
            "land the room and read what it says, or start anyway."
        )
    return None


def left_behind_message(unsaved: Unsaved) -> str | None:
    """What a mint left behind that no land could have saved (None when nothing)."""
    if not unsaved.stalled:
        return None
    many = unsaved.stalled > 1
    return (
        f"{_recordings(unsaved.stalled)} never finished uploading and "
        f"{'were' if many else 'was'} left behind."
    )
