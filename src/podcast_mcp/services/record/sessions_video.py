"""What a record session's list says about each person's camera video, and who left a take early."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence, Set
from dataclasses import dataclass, field, replace
from typing import Any, Literal, NotRequired, cast, get_args

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record import room_clock
from podcast_mcp.services.record.runtime import record_hub_key
from podcast_mcp.services.record.state import (
    HOST_PARTICIPANT_ID,
    RecordSnapshot,
    recording_ms_at,
    take_recording_duration_ms,
)
from podcast_mcp.services.record.video_segment_states import RETRYABLE_REFUSALS, VideoRefusal
from podcast_mcp.services.record.video_segment_store import (
    VideoRefusalTotal,
    VideoSegmentReason,
    VideoSegmentRow,
    VideoSegmentState,
    VideoSegmentTotal,
    cached_video_segment_store,
)
from podcast_mcp.services.record.video_unused import (
    UnusedSegments,
    UnusedVideo,
    unused_segments,
)
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.video_gate import video_enabled
from podcast_mcp.util.workspace_admission import project_ref

log = logging.getLogger(__name__)

_RESIDUE_SEC = 1e-6

_S = VideoSegmentState

#: Why video is held back, what the host can act on first.
VideoHold = Literal[
    "disk_full", "probe_tool_missing", "store_unreachable", "probe_unreadable", "waiting_audio"
]
_HOLDS: tuple[VideoHold, ...] = get_args(VideoHold)
_HOLD_REASONS: frozenset[str] = frozenset(_HOLDS)

#: Why video was refused, in the order the host is told. ``not_agreed`` is counted
#: with ``not_agreed_sec``.
ListedRefusal = Literal[
    "host_away",
    "store_unreachable",
    "session_full",
    "too_large",
    "rejected",
]
_LISTED: tuple[ListedRefusal, ...] = get_args(ListedRefusal)

#: Whether a session's video could be read; ``off`` while video is off on this host.
VideoStatus = Literal["off", "ok", "unreadable"]

_Bucket = Literal["saved_sec", "arriving_sec", "not_agreed_sec", "unfinished_sec", "failed_sec"]


@dataclass(frozen=True)
class SessionVideos:
    status: VideoStatus
    by_person: Mapping[str, SessionVideo] = field(default_factory=dict)


class HeldVideo(TypedDict):
    reason: VideoHold
    sec: float


class RefusedVideo(TypedDict):
    reason: ListedRefusal
    #: From the lengths the guest's page declared. For ``host_away`` and
    #: ``store_unreachable`` it is only what was offered, so more may be missing.
    sec: float
    #: Take indexes.
    takes: list[int]
    #: A later try by their page may get through. False once the room has ended,
    #: and for ``host_away`` once the host removed them.
    may_arrive: bool


class SessionVideo(TypedDict):
    """One person's camera video in a session, in seconds.

    A discarded take is left out of every sum; its files are still listed in ``unused``.
    """

    saved_sec: float
    arriving_sec: float
    #: The part of ``arriving_sec`` in ``open`` rows. Never the host's own, which
    #: is on this computer already.
    sending_sec: float
    #: Reached the host's side but waits, one entry a reason.
    held: list[HeldVideo]
    #: Dropped because it holds time the person had not agreed to be recorded.
    not_agreed_sec: float
    #: Did not finish uploading, and nothing can send it now: the room has ended or
    #: the person was removed.
    unfinished_sec: float
    #: Arrived but could not be added to the project.
    failed_sec: float
    #: Refused before it was sent, one entry a reason.
    refused: list[RefusedVideo]
    #: Held on this computer and not used by the project. Not counted in ``saved_sec``
    #: or ``failed_sec``.
    unused: list[UnusedVideo]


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


def _bucket(
    total: VideoSegmentTotal, *, ended: bool, refused: bool, removed: bool
) -> _Bucket | None:
    match total.state:
        case _S.LANDED:
            return "saved_sec"
        case _S.OPEN:
            # Nobody can ask for new part URLs once the room has ended or they were refused.
            # A removed guest's page cannot signal, so it cannot send to the host's page.
            # The host's own has no part URLs to lose: the worker moves it on by itself.
            own = total.participant_id == HOST_PARTICIPANT_ID
            stuck = refused or (removed and total.to_host) or (ended and total.lapsed and not own)
            return "unfinished_sec" if stuck else "arriving_sec"
        case _S.COMPLETING | _S.UPLOADED:
            return "arriving_sec"
        case _S.STAGED:
            # "Saved" is on this computer; in an ended session it is still owed to the timeline.
            return "arriving_sec" if ended or total.reason in _HOLD_REASONS else "saved_sec"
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


def _no_video() -> SessionVideo:
    return {
        "saved_sec": 0.0,
        "arriving_sec": 0.0,
        "sending_sec": 0.0,
        "held": [],
        "not_agreed_sec": 0.0,
        "unfinished_sec": 0.0,
        "failed_sec": 0.0,
        "refused": [],
        "unused": [],
    }


def _within_takes(
    refusals: Sequence[VideoRefusalTotal], recorded: Mapping[int, float] | None
) -> Iterator[VideoRefusalTotal]:
    """A person's refused time in a take, cut off at what was recorded in it."""
    left: dict[tuple[str, int], float] = {}
    order = list(VideoRefusal)
    for total in sorted(refusals, key=lambda item: (order.index(item.reason), item.take_index)):
        sec = total.duration_sec
        if recorded is not None:
            key = (total.participant_id, total.take_index)
            room = left.setdefault(key, recorded.get(total.take_index, 0.0))
            sec = min(sec, room)
            left[key] = room - sec
        if sec > 0:
            yield replace(total, duration_sec=sec)


def summarize_video(
    totals: Sequence[VideoSegmentTotal],
    refusals: Sequence[VideoRefusalTotal] = (),
    *,
    ended: bool,
    refused: Set[str] = frozenset(),
    removed: Set[str] = frozenset(),
    recorded: Mapping[int, float] | None = None,
    unused: UnusedSegments | None = None,
) -> Mapping[str, SessionVideo]:
    out: dict[str, SessionVideo] = {}
    held: dict[str, dict[str, float]] = {}
    for total in totals:
        pid = total.participant_id
        bucket = _bucket(total, ended=ended, refused=pid in refused, removed=pid in removed)
        if bucket is None:
            continue
        video = out.setdefault(total.participant_id, _no_video())
        if bucket == "arriving_sec" and total.reason in _HOLDS:
            waits = held.setdefault(total.participant_id, {})
            waits[total.reason] = waits.get(total.reason, 0.0) + total.duration_sec
            continue
        video[bucket] += total.duration_sec
        if bucket == "arriving_sec" and total.state is _S.OPEN and pid != HOST_PARTICIPANT_ID:
            video["sending_sec"] += total.duration_sec
    for pid, waits in held.items():
        out[pid]["held"] = [
            {"reason": hold, "sec": waits[hold]} for hold in _HOLDS if hold in waits
        ]
    said: dict[str, dict[str, RefusedVideo]] = {}
    for item in _within_takes(refusals, recorded):
        video = out.setdefault(item.participant_id, _no_video())
        if item.reason is VideoRefusal.NOT_AGREED:
            video["not_agreed_sec"] += item.duration_sec
            continue
        line = said.setdefault(item.participant_id, {}).setdefault(
            item.reason.value,
            {
                "reason": cast(ListedRefusal, item.reason.value),
                "sec": 0.0,
                "takes": [],
                "may_arrive": item.reason in RETRYABLE_REFUSALS
                and not ended
                and item.participant_id not in refused
                # A removed guest may still send through a bucket, not to the host's page.
                and not (item.participant_id in removed and item.reason is VideoRefusal.HOST_AWAY),
            },
        )
        line["sec"] += item.duration_sec
        line["takes"].append(item.take_index)
    for pid, lines in said.items():
        out[pid]["refused"] = [lines[reason] for reason in _LISTED if reason in lines]
    if unused is not None:
        _list_unused(out, unused)
    return {pid: video for pid, video in out.items() if video != _no_video()}


def _list_unused(out: dict[str, SessionVideo], unused: UnusedSegments) -> None:
    """List each held file, and take what is not on the timeline out of the sum it was in."""
    for segment in unused.held:
        video = out.setdefault(segment.row.participant_id, _no_video())
        video["unused"].append(segment.listed())
        if segment.counted:
            _uncount(video, segment.row)
    for row in unused.gone:
        if row.participant_id in out:
            _uncount(out[row.participant_id], row)


def _uncount(video: SessionVideo, row: VideoSegmentRow) -> None:
    bucket: _Bucket = "saved_sec" if row.state is _S.LANDED else "failed_sec"
    left = video[bucket] - row.duration_sec
    video[bucket] = left if left > _RESIDUE_SEC else 0.0


def _recorded_sec(
    project: EpisodeProject, snap: RecordSnapshot | None
) -> Mapping[int, float] | None:
    """How long each take is, an open one so far."""
    if snap is None:
        return None
    now_ms = room_clock.now_ms(record_hub_key(project))
    return {
        take.take_index: recording_ms_at(
            take,
            wall_ms=now_ms if take.stopped_wall_ms is None else take.stopped_wall_ms,
        )
        / 1000
        for take in snap.takes
    }


def session_videos(
    project: EpisodeProject,
    session_id: str,
    snap: RecordSnapshot | None,
    *,
    ended: bool,
    tombstoned: Set[int],
    refused: Set[str] = frozenset(),
) -> SessionVideos:
    """Camera video by participant, and whether it could be read."""
    if not video_enabled():
        return SessionVideos("off")
    try:
        store = cached_video_segment_store(
            sync_db_path(project), workspace_ref=project_ref(project)
        )
        totals = store.session_totals(session_id, ended=ended)
        by_person = summarize_video(
            [total for total in totals.segments if total.take_index not in tombstoned],
            [total for total in totals.refusals if total.take_index not in tombstoned],
            ended=ended,
            refused=refused,
            removed={p.participant_id for p in snap.participants if p.removed} if snap else set(),
            recorded=_recorded_sec(project, snap),
            unused=unused_segments(project, store.rows_for_session(session_id), tombstoned),
        )
        return SessionVideos("ok", by_person)
    except Exception:
        log.warning("Could not read video for record session %s", session_id, exc_info=True)
        return SessionVideos("unreadable")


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
