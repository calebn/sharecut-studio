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
    take_consent_bounds,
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


def _overlaps_declined(take: TakeState, row: VideoSegmentRow) -> bool:
    lead_ms, declined = take_consent_bounds(take, row.participant_id, None)
    spans = [(0, lead_ms)] if lead_ms else []
    spans += [(start, start + length) for start, length in declined]
    if not spans:
        return False
    start_ms = row.start_session_sec * 1000
    if any(begin <= start_ms < end - ROUNDING_MS for begin, end in spans):
        return True
    if row.probe_json is None:
        return False
    end_ms = start_ms + VideoSegmentFacts.from_json(row.probe_json).duration_sec * 1000
    return any(
        start_ms < end - ROUNDING_MS and end_ms > begin + ROUNDING_MS for begin, end in spans
    )


def _outside_consent(take: TakeState, row: VideoSegmentRow) -> bool:
    """Whether the segment holds time the person had not agreed to be recorded.

    A guest who declines mid-take, or whom the host removes, keeps the video from
    the spans they had agreed to, like audio; only what overlaps the rest is
    dropped. A take stored before consent windows existed falls back to the
    roster at Stop.
    """
    if not take.consent_windows:
        return row.participant_id not in take.consented_participant_ids
    if not take.consent_windows.get(row.participant_id):
        return True
    return _overlaps_declined(take, row)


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


__all__ = ["Verdict", "VerdictKind", "decide", "take_live"]
