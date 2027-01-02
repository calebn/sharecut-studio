"""Account for a keeper file that lies wholly outside the recording, without an upload."""

from __future__ import annotations

from collections.abc import Callable

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record import room_clock
from podcast_mcp.services.record.service import RecordSessionService, record_hub_key
from podcast_mcp.services.record.sessions import validate_recovery_eligibility
from podcast_mcp.services.record.sessions_uploads import landed_segments_in_project
from podcast_mcp.services.record.state import MAX_KEEPER_SEGMENTS, RemovedCut, TakeState
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.upload_errors import RecordUploadError
from podcast_mcp.services.record.upload_params import UPLOAD_KIND_KEEPER
from podcast_mcp.util.workspace_admission import operation, project_ref


class RecordExclusionRequest(BaseModel):
    """One local index and its half-open capture interval on the room's clock."""

    model_config = ConfigDict(extra="forbid")
    session_id: str
    take_index: StrictInt = Field(ge=0)
    segment_index: StrictInt = Field(ge=0, lt=MAX_KEEPER_SEGMENTS)
    start_wall_ms: StrictInt = Field(ge=0, le=2**53 - 1)
    end_wall_ms: StrictInt = Field(ge=0, le=2**53 - 1)

    def off_record(self, take: TakeState, now: int) -> bool:
        start, end = self.start_wall_ms, self.end_wall_ms
        if not take.session_start_wall_ms <= start < end <= now:
            return False
        stop = take.stopped_wall_ms
        if stop is None:
            return False
        if start >= stop:
            return True
        return any(
            pause.pause_wall_ms <= start
            and pause.resume_wall_ms is not None
            and (end <= pause.resume_wall_ms or pause.resume_wall_ms == stop)
            for pause in take.pauses
        )


def exclude_segment(
    project: EpisodeProject,
    session_id: str,
    participant_id: str,
    body: RecordExclusionRequest,
    *,
    recheck: Callable[[], RemovedCut | None] | None = None,
) -> None:
    """Record no audio under the same index and authority as a keeper upload.

    Wait for Stop to fix the pause log before settling an index. Real upload
    rows win in both write orders.
    """
    if session_id != body.session_id:
        raise RecordUploadError("wrong recording session")
    uploader = RecordUploadService(project)
    with (
        operation(project_ref(project)),
        uploader.ingest_lock(session_id, UPLOAD_KIND_KEEPER, participant_id),
    ):
        now = room_clock.now_ms(record_hub_key(project))
        _, _, takes = validate_recovery_eligibility(project, session_id, participant_id)
        take = next((t for t in takes if t.take_index == body.take_index), None)
        if take is None or not body.off_record(take, now):
            raise RecordUploadError("unconfirmed off-record interval")
        if recheck and recheck() is not None:
            raise RecordUploadError("removed participant")
        index = body.segment_index
        if (body.take_index, index) in landed_segments_in_project(
            project, session_id, participant_id
        ):
            raise RecordUploadError("already landed")
        key = (session_id, body.take_index, participant_id, index)
        uploader.record_exclusion(key, body.start_wall_ms, body.end_wall_ms)
    if RecordSessionService.active_session_id(project) == session_id:
        RecordSessionService(project, session_id=session_id).publish_snapshot()
