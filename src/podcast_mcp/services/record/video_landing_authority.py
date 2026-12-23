from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.service import RecordSessionService, _store_for
from podcast_mcp.services.record.sessions import load_session_recovery_state
from podcast_mcp.services.record.state import (
    RECORDED_ROLES,
    ParticipantState,
    RecordSnapshot,
    TakeState,
    find_participant,
    recording_ms_at,
    take_consent_bounds,
    take_recording_duration_ms,
)
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.video_segment_probe import VideoSegmentFacts
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentReason,
    VideoSegmentRow,
)

log = logging.getLogger(__name__)

LIVE_STATES = ("recording", "paused")
ROUNDING_MS = 1
#: How far a file's measured length may run past the declared one.
OVERRUN_TOLERANCE_SEC = 0.5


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

    @property
    def removed(self) -> bool:
        return self.person is not None and self.person.removed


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


def _declined_spans(take: TakeState, participant_id: str) -> list[tuple[int, int | None]]:
    lead_ms, declined = take_consent_bounds(take, participant_id, None)
    spans: list[tuple[int, int | None]] = [(0, lead_ms)] if lead_ms else []
    spans += [(start, start + length) for start, length in declined]
    left = take.consent_windows[participant_id][-1].end_wall_ms
    if left is not None and (take.stopped_wall_ms is None or left < take.stopped_wall_ms):
        # Open-ended also once the take stopped: a start past its end is not agreed time either.
        spans.append((recording_ms_at(take, wall_ms=left), None))
    return spans


def outside_consent(
    take: TakeState, participant_id: str, start_sec: float, duration_sec: float | None
) -> bool:
    """Whether a video segment holds time the person had not agreed to be recorded.

    A guest who declines mid-take, or whom the host removes, keeps the video from
    the spans they had agreed to, like audio; only what overlaps the rest is
    dropped. ``duration_sec`` is None while only the start is known. A take stored
    before consent windows existed falls back to its roster.
    """
    if not take.consent_windows:
        return participant_id not in take.consented_participant_ids
    if not take.consent_windows.get(participant_id):
        return True
    start_ms = start_sec * 1000
    end_ms = start_ms if duration_sec is None else start_ms + duration_sec * 1000
    stopped = take.stopped_wall_ms is not None
    for begin, end in _declined_spans(take, participant_id):
        if end is not None and start_ms >= end - ROUNDING_MS:
            continue
        # Someone who left in the final pause agreed to all that was recorded, so their last
        # segment may run over the take's end by as much as anyone's.
        whole = stopped and end is None and begin >= take_recording_duration_ms(take)
        slack = OVERRUN_TOLERANCE_SEC * 1000 if whole else ROUNDING_MS
        if start_ms >= begin or end_ms > begin + slack:
            return True
    return False


def _outside_consent(take: TakeState, row: VideoSegmentRow) -> bool:
    probed = row.probe_json
    length = None if probed is None else VideoSegmentFacts.from_json(probed).duration_sec
    return outside_consent(take, row.participant_id, row.start_session_sec, length)


def decide(project: EpisodeProject, row: VideoSegmentRow) -> Verdict:
    wait = Verdict(VerdictKind.WAIT)
    try:
        if row.take_index in RecordUploadService(project).tombstoned_takes(row.session_id):
            return Verdict(VerdictKind.DISCARDED)
        if take_live(project):
            return Verdict(VerdictKind.LIVE)
        snap = _roster(project, row.session_id)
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
    if _outside_consent(take, row):
        return Verdict(VerdictKind.REFUSED, VideoSegmentReason.CONSENT_WITHDRAWN)
    return Verdict(VerdictKind.GO, take=take, person=person)


__all__ = [
    "OVERRUN_TOLERANCE_SEC",
    "Verdict",
    "VerdictKind",
    "decide",
    "outside_consent",
    "take_live",
]
