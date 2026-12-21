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
)
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentReason,
    VideoSegmentRow,
)

log = logging.getLogger(__name__)

LIVE_STATES = ("recording", "paused")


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
    if row.participant_id not in take.consented_participant_ids:
        return Verdict(VerdictKind.REFUSED, VideoSegmentReason.CONSENT_WITHDRAWN)
    return Verdict(VerdictKind.GO, take=take, person=person)


__all__ = ["Verdict", "VerdictKind", "decide", "take_live"]
