from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.landing_math import OVERRUN_TOLERANCE_SEC
from podcast_mcp.services.record.service import RecordSessionService, _store_for
from podcast_mcp.services.record.sessions import load_session_recovery_state
from podcast_mcp.services.record.state import (
    RECORDED_ROLES,
    REMOVED_SEND_MS,
    REMOVED_SEND_SLACK_MS,
    ParticipantState,
    RecordSnapshot,
    RemovedCut,
    TakeState,
    find_participant,
    recording_ms_at,
    removed_clock_ms,
    removed_send_limits,
    take_consent_bounds,
    take_recording_duration_ms,
)
from podcast_mcp.services.record.take_wall import clock_sec, starts_in_take
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.upload_verified import refused_people
from podcast_mcp.services.record.video_segment_probe import VideoSegmentFacts
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentKey,
    VideoSegmentReason,
    VideoSegmentRow,
    cached_video_segment_store,
)
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.workspace_admission import project_ref

log = logging.getLogger(__name__)

LIVE_STATES = ("recording", "paused")
ROUNDING_MS = 1


class VerdictKind(StrEnum):
    GO = "go"
    WAIT = "wait"
    LIVE = "live"
    DISCARDED = "discarded"
    REFUSED = "refused"


@dataclass(frozen=True)
class Verdict:
    kind: VerdictKind
    reason: VideoSegmentReason | None = None
    take: TakeState | None = None
    person: ParticipantState | None = None
    #: When a removed person's send of this take closes; None when they have none.
    send_until_wall_ms: int | None = None
    #: Where the file is put, in seconds since Start with the pauses in them (``take_wall``).
    start_sec: float = 0.0

    def send_closed(self, now_ns: int) -> bool:
        """Whether the host removed this person and they can no longer send this take."""
        if self.person is None or not self.person.removed:
            return False
        until = self.send_until_wall_ms
        return until is None or now_ns >= until * 1_000_000


def take_live(project: EpisodeProject) -> bool:
    try:
        raw = _store_for(project).get_snapshot()
        if not raw:
            return False
        sid = str(raw.get("session_id") or "")
        if not sid:
            return False
        state = RecordSessionService(project, session_id=sid).snapshot().get("state")
        return state in LIVE_STATES
    except Exception as exc:
        log.warning("take liveness unreadable (%s)", type(exc).__name__)
        return True


def _roster(project: EpisodeProject, session_id: str) -> RecordSnapshot | None:
    raw = _store_for(project).get_snapshot()
    if raw and str(raw.get("session_id") or "") == session_id:
        return RecordSnapshot.model_validate(
            RecordSessionService(project, session_id=session_id).snapshot()
        )
    recovered = load_session_recovery_state(project, session_id)
    return None if recovered is None else recovered[0]


def _declined_spans(
    take: TakeState, participant_id: str, cut: RemovedCut | None
) -> list[tuple[int, int | None]]:
    lead_ms, declined = take_consent_bounds(take, participant_id, None)
    spans: list[tuple[int, int | None]] = [(0, lead_ms)] if lead_ms else []
    spans += [(start, start + length) for start, length in declined]
    left = take.consent_windows[participant_id][-1].end_wall_ms
    if left is None:
        return spans
    left_ms = recording_ms_at(take, wall_ms=left)
    if cut is not None:
        return [span for span in spans if span[0] < left_ms]
    if take.stopped_wall_ms is None or left < take.stopped_wall_ms:
        # Open-ended also once the take stopped: a start past its end is not agreed time either.
        spans.append((left_ms, None))
    return spans


def segment_start_sec(
    project: EpisodeProject,
    take: TakeState,
    key: VideoSegmentKey,
    start_session_sec: float,
    *,
    apart: bool = False,
) -> float:
    """Where a segment starts, in seconds since Start, by what its page said of it and of those
    before it. With *apart*, where it is put on the timeline, clear of those."""
    store = cached_video_segment_store(sync_db_path(project), workspace_ref=project_ref(project))
    before = [
        (row.start_session_sec, row.duration_sec)
        for row in store.rows_for_participant(key.session_id, key.participant_id)
        if row.take_index == key.take_index and row.segment_index < key.segment_index
    ]
    return starts_in_take(take, [*before, (start_session_sec, 0.0)], apart=apart)[-1]


def _runs_into_a_decline(
    take: TakeState, participant_id: str, start_ms: float, end_ms: float, slack_ms: int
) -> bool:
    """Whether a file goes on after a Decline or a removal, also one in a pause it missed."""
    windows = take.consent_windows[participant_id]
    for index, window in enumerate(windows):
        left = window.end_wall_ms
        if left is None or (take.stopped_wall_ms is not None and left >= take.stopped_wall_ms):
            continue
        back = windows[index + 1].start_wall_ms if index + 1 < len(windows) else None
        began = take.session_start_wall_ms
        if end_ms > left - began + slack_ms and (
            back is None or start_ms < back - began - ROUNDING_MS
        ):
            return True
    return False


def outside_consent(
    take: TakeState,
    participant_id: str,
    start_sec: float,
    duration_sec: float | None,
    *,
    cut: RemovedCut | None = None,
) -> bool:
    """Whether a video segment holds time the person had not agreed to be recorded.

    A guest who declines mid-take, or whom the host removes, keeps the video from
    the spans they had agreed to, like audio; only what overlaps the rest is
    dropped. ``start_sec`` is since Start with the pauses in it, so one that its page missed
    is no time they were recorded. ``duration_sec`` is None while only the start is known. A
    take stored before consent windows existed falls back to its roster.
    """
    if not take.consent_windows:
        return participant_id not in take.consented_participant_ids
    if not take.consent_windows.get(participant_id):
        return True
    end_sec = start_sec + (duration_sec or 0.0)
    slack_ms = ROUNDING_MS if cut is None or cut.cut_running else REMOVED_SEND_SLACK_MS
    if _runs_into_a_decline(take, participant_id, start_sec * 1000, end_sec * 1000, slack_ms):
        return True
    start_ms, end_ms = (clock_sec(take, at) * 1000 for at in (start_sec, end_sec))
    stopped = take.stopped_wall_ms is not None
    for begin, end in _declined_spans(take, participant_id, cut):
        if end is not None and start_ms >= end - ROUNDING_MS:
            continue
        # Someone who left in the final pause agreed to all that was recorded, so their last
        # segment may run over the take's end by as much as anyone's.
        whole = stopped and end is None and begin >= take_recording_duration_ms(take)
        slack = OVERRUN_TOLERANCE_SEC * 1000 if whole else ROUNDING_MS
        if start_ms >= begin or end_ms > begin + slack:
            return True
    return False


def removed_cut(
    snap: RecordSnapshot, person: ParticipantState, take_index: int
) -> RemovedCut | None:
    """Where the removal ends ``take_index`` for this person, also once their send has closed."""
    if person.removed_wall_ms is None:
        return None
    limits = removed_send_limits(snap, person.participant_id, now_wall_ms=person.removed_wall_ms)
    return limits.get(take_index)


def _past_cut(
    take: TakeState, cut: RemovedCut, start_sec: float, duration_sec: float | None
) -> bool:
    end_sec = clock_sec(take, start_sec + (duration_sec or 0))
    return end_sec * 1000 > cut.end_ms + ROUNDING_MS


def segment_agreed(
    snap: RecordSnapshot,
    person: ParticipantState,
    take: TakeState,
    start_sec: float,
    duration_sec: float | None,
    *,
    reserved_ns: int | None,
) -> bool:
    """Whether a segment is agreed time, and from before the removal if there was one.

    ``start_sec`` is what ``segment_start_sec`` says.

    ``reserved_ns`` is the ledger row's ``resumed_ns``, None when there is no row. A row
    reserved before the removal answers to the consent windows only.

    A Decline is dated when the server receives it, so a segment the page cut only on
    hearing of it ends late and is refused whole (#6521).
    """
    pid = person.participant_id
    removed_at = removed_clock_ms(person)
    before_removal = not person.removed or (
        reserved_ns is not None and (removed_at is None or reserved_ns < removed_at * 1_000_000)
    )
    if before_removal and not outside_consent(take, pid, start_sec, duration_sec):
        return True
    cut = removed_cut(snap, person, take.take_index)
    return (
        cut is not None
        and not _past_cut(take, cut, start_sec, duration_sec)
        and not outside_consent(take, pid, start_sec, duration_sec, cut=cut)
    )


def decide(project: EpisodeProject, row: VideoSegmentRow) -> Verdict:
    wait = Verdict(VerdictKind.WAIT)
    try:
        uploads = RecordUploadService(project)
        if row.take_index in uploads.tombstoned_takes(row.session_id):
            return Verdict(VerdictKind.DISCARDED)
        if take_live(project):
            return Verdict(VerdictKind.LIVE)
        snap = _roster(project, row.session_id)
        refused = row.participant_id in refused_people(uploads, row.session_id)
    except Exception as exc:
        log.warning("video authority unreadable (%s)", type(exc).__name__)
        return wait
    if snap is None:
        return wait
    take = next((item for item in snap.takes if item.take_index == row.take_index), None)
    if take is None or take.stopped_wall_ms is None:
        return wait
    person = find_participant(snap, row.participant_id)
    if person is None:
        return wait
    if person.role not in RECORDED_ROLES:
        return Verdict(VerdictKind.REFUSED, VideoSegmentReason.NOT_RECORDED_ROLE)
    probed = row.probe_json
    length = None if probed is None else VideoSegmentFacts.from_json(probed).duration_sec
    start_sec = segment_start_sec(project, take, row.key, row.start_session_sec)
    if not segment_agreed(snap, person, take, start_sec, length, reserved_ns=row.resumed_ns):
        return Verdict(VerdictKind.REFUSED, VideoSegmentReason.CONSENT_WITHDRAWN)
    until = None
    cut = removed_cut(snap, person, take.take_index)
    # Someone the host accepts no more from can send nothing: only what is all stored lands.
    if cut is not None and person.removed_wall_ms is not None and not refused:
        until = (removed_clock_ms(person) or 0) + REMOVED_SEND_MS
    placed = segment_start_sec(project, take, row.key, row.start_session_sec, apart=True)
    return Verdict(
        VerdictKind.GO, take=take, person=person, send_until_wall_ms=until, start_sec=placed
    )


__all__ = [
    "OVERRUN_TOLERANCE_SEC",
    "Verdict",
    "VerdictKind",
    "decide",
    "outside_consent",
    "removed_cut",
    "segment_agreed",
    "segment_start_sec",
    "take_live",
]
