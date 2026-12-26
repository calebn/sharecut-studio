"""What a record session's list says about each guest's camera video, and who left a take early."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence, Set
from typing import Any, Literal, NotRequired, get_args

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.state import (
    RecordSnapshot,
    recording_ms_at,
    take_recording_duration_ms,
)
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentReason,
    VideoSegmentState,
    VideoSegmentTotal,
    cached_video_segment_store,
)
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.video_gate import video_enabled
from podcast_mcp.util.workspace_admission import project_ref

log = logging.getLogger(__name__)

_S = VideoSegmentState

#: Why video is held back, what the host can act on first.
VideoHold = Literal[
    "disk_full", "probe_tool_missing", "store_unreachable", "probe_unreadable", "waiting_audio"
]
_HOLDS: tuple[VideoHold, ...] = get_args(VideoHold)

_Bucket = Literal["saved_sec", "arriving_sec", "not_agreed_sec", "unfinished_sec", "failed_sec"]


class HeldVideo(TypedDict):
    reason: VideoHold
    sec: float


class SessionVideo(TypedDict):
    """One person's camera video in a session, in seconds. A discarded take is left out."""

    saved_sec: float
    arriving_sec: float
    #: Reached the host's side but waits, one entry a reason.
    held: list[HeldVideo]
    #: Dropped because it holds time the person had not agreed to be recorded.
    not_agreed_sec: float
    #: Did not finish uploading, and the room has ended or the person was removed.
    unfinished_sec: float
    #: Arrived but could not be added to the project.
    failed_sec: float


class RecordedUntil(TypedDict):
    """A take someone stopped being recorded in before Stop, and when on its clock."""

    take_index: int
    recording_ms: int


class RemovedPerson(TypedDict):
    """Someone the host removed, who is not in ``participants``."""

    participant_id: str
    display_name: str
    display_label: NotRequired[str]
    recorded_until: list[RecordedUntil]
    video: SessionVideo | None


def _bucket(total: VideoSegmentTotal, *, ended: bool, refused: bool) -> _Bucket | None:
    match total.state:
        case _S.LANDED:
            return "saved_sec"
        case _S.OPEN:
            # Nobody can ask for new part URLs once the room has ended or they were refused.
            return "unfinished_sec" if refused or (ended and total.lapsed) else "arriving_sec"
        case _S.COMPLETING | _S.UPLOADED | _S.STAGED:
            return "arriving_sec"
        case _S.EXPIRED:
            return "unfinished_sec"
        case _S.FAILED | _S.LAND_FAILED:
            return "failed_sec"
        case _S.REFUSED:
            if total.reason == VideoSegmentReason.CONSENT_WITHDRAWN.value:
                return "not_agreed_sec"
            if total.reason == VideoSegmentReason.PERSON_REMOVED.value:
                return "unfinished_sec"
            return "failed_sec"
        case _S.DISCARDED:
            return None


def summarize_video(
    totals: Sequence[VideoSegmentTotal], *, ended: bool, refused: Set[str] = frozenset()
) -> Mapping[str, SessionVideo]:
    out: dict[str, SessionVideo] = {}
    held: dict[str, dict[str, float]] = {}
    for total in totals:
        bucket = _bucket(total, ended=ended, refused=total.participant_id in refused)
        if bucket is None:
            continue
        video = out.setdefault(
            total.participant_id,
            {
                "saved_sec": 0.0,
                "arriving_sec": 0.0,
                "held": [],
                "not_agreed_sec": 0.0,
                "unfinished_sec": 0.0,
                "failed_sec": 0.0,
            },
        )
        if bucket == "arriving_sec" and total.reason in _HOLDS:
            waits = held.setdefault(total.participant_id, {})
            waits[total.reason] = waits.get(total.reason, 0.0) + total.duration_sec
        else:
            video[bucket] += total.duration_sec
    for pid, waits in held.items():
        out[pid]["held"] = [
            {"reason": hold, "sec": waits[hold]} for hold in _HOLDS if hold in waits
        ]
    return out


def session_videos(
    project: EpisodeProject,
    session_id: str,
    *,
    ended: bool,
    tombstoned: Set[int],
    refused: Set[str] = frozenset(),
) -> Mapping[str, SessionVideo]:
    """Camera video by participant; empty while video is off or when the ledger can't be read."""
    if not video_enabled():
        return {}
    try:
        store = cached_video_segment_store(
            sync_db_path(project), workspace_ref=project_ref(project)
        )
        totals = [
            total
            for total in store.session_totals(session_id)
            if total.take_index not in tombstoned
        ]
        return summarize_video(totals, ended=ended, refused=refused)
    except Exception:
        log.debug("Could not read video for record session %s", session_id, exc_info=True)
        return {}


def recorded_until(
    snap: RecordSnapshot | None, participant_id: str, tombstoned: Set[int]
) -> list[RecordedUntil]:
    """The stopped takes this person declined or was removed in, without accepting again."""
    out: list[RecordedUntil] = []
    for take in snap.takes if snap is not None else ():
        windows = take.consent_windows.get(participant_id)
        left = windows[-1].end_wall_ms if windows else None
        if left is None or take.stopped_wall_ms is None or take.take_index in tombstoned:
            continue
        at = recording_ms_at(take, wall_ms=left)
        if at < take_recording_duration_ms(take):
            out.append({"take_index": take.take_index, "recording_ms": at})
    return out


def with_video(
    people: Sequence[dict[str, Any]],
    snap: RecordSnapshot | None,
    videos: Mapping[str, SessionVideo],
    tombstoned: Set[int],
) -> list[dict[str, Any]]:
    return [
        dict(
            person,
            recorded_until=recorded_until(snap, person["participant_id"], tombstoned),
            video=videos.get(person["participant_id"]),
        )
        for person in people
    ]


def removed_people(
    snap: RecordSnapshot | None, videos: Mapping[str, SessionVideo], tombstoned: Set[int]
) -> list[RemovedPerson]:
    """People the host removed whose recording stopped early or who sent camera video."""
    rows: list[RemovedPerson] = [
        {
            "participant_id": person.participant_id,
            "display_name": person.display_name,
            "recorded_until": recorded_until(snap, person.participant_id, tombstoned),
            "video": videos.get(person.participant_id),
        }
        for person in (snap.participants if snap is not None else ())
        if person.removed
    ]
    return [row for row in rows if row["recorded_until"] or row["video"]]
