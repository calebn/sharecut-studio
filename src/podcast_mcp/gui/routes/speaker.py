"""Host Split speakers HTTP adapter over ``SpeakerService`` (as a pipeline-slot job)."""

from __future__ import annotations

from fastapi import APIRouter, Request

from podcast_mcp.gui.response_schemas import (
    SpeakerDoctorResponse,
    SpeakerMoveLaneSpanResponse,
    SpeakerSplitResponse,
)
from podcast_mcp.gui.routes.deps import (
    coded_exception_error,
    coded_http_error,
    resolve_project,
)
from podcast_mcp.gui.schemas import SpeakerMoveLaneSpanRequest, SpeakerSplitRequest
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.media import SpeakerService
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.model_missing import ModelMissing

router = APIRouter()


@router.get("/api/speaker/doctor", response_model=SpeakerDoctorResponse)
def speaker_doctor(
    request: Request,
) -> SpeakerDoctorResponse:
    """Report whether this host can import a speaker recognition backend."""
    return SpeakerDoctorResponse.model_validate(SpeakerService.doctor_static())


def _jobs(request: Request) -> JobManager:
    return request.app.state.jobs


@router.post("/api/speaker/split", response_model=SpeakerSplitResponse)
def speaker_split(
    body: SpeakerSplitRequest,
    request: Request,
) -> SpeakerSplitResponse:
    """Start a ``kind=split_speakers`` job; its result is ``SpeakerService.split_speakers``'s."""
    project_path = resolve_project(body.path, request)
    try:
        job = _jobs(request).start_split_speakers(
            project_path,
            track_id=body.track_id,
            speaker_count=body.speaker_count,
            names=body.names,
            enrollment=body.enrollment,
            dry_run=body.dry_run,
        )
    except ModelMissing:
        raise
    except CodedValueError as exc:
        if exc.code != "speaker_backend_unavailable":
            raise coded_http_error(400, str(exc), code=exc.code) from exc
        raise coded_http_error(409, str(exc), code=exc.code) from exc
    except (RuntimeError, ImportError) as exc:
        raise coded_exception_error(409, exc, code="speaker_split_unavailable") from exc
    except (ValueError, FileNotFoundError) as exc:
        raise coded_exception_error(400, exc, code="speaker_split_invalid") from exc
    return SpeakerSplitResponse(job=job.snapshot())


@router.post("/api/speaker/move-lane-span", response_model=SpeakerMoveLaneSpanResponse)
def speaker_move_lane_span(
    body: SpeakerMoveLaneSpanRequest,
    request: Request,
) -> SpeakerMoveLaneSpanResponse:
    """Move a timeline range from one speaker-split lane to a sibling lane."""
    project_path = resolve_project(body.path, request)
    ws = ProjectWorkspace.open(project_path)
    try:
        return SpeakerMoveLaneSpanResponse.model_validate(
            SpeakerService(ws).move_lane_span(
                body.from_lane,
                body.to_lane,
                timeline_start=body.timeline_start,
                timeline_end=body.timeline_end,
            )
        )
    except CodedValueError as exc:
        raise coded_http_error(400, str(exc), code=exc.code) from exc
