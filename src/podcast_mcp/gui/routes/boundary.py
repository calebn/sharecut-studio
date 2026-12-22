from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel

from podcast_mcp.gui.audio import audio_file_response
from podcast_mcp.gui.response_schemas import BoundaryAudition, BoundaryContext
from podcast_mcp.gui.routes.deps import (
    bad_request_error,
    coded_exception_error,
    host_gate,
    media_host_gate,
    resolve_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    BoundaryEdit,
    BoundaryTarget,
    ClipGeometry,
    EditService,
    PlayService,
)
from podcast_mcp.services.document_sync import DocumentConflictError
from podcast_mcp.services.media import restore_freed
from podcast_mcp.util.workspace_admission import operation, project_ref

router = APIRouter()
_HOST_GATE = [Depends(host_gate)]
_MEDIA_HOST_GATE = [Depends(media_host_gate)]


class BoundaryContextInput(BaseModel):
    target: BoundaryTarget
    expected_geometry: list[ClipGeometry]


class BoundaryContextRequest(BoundaryContextInput):
    path: str


class BoundaryAuditionRequest(BaseModel):
    path: str
    target: BoundaryTarget
    edit: BoundaryEdit
    expected_token: str
    pad_sec: float = 0.75


@router.post("/api/boundary/context", dependencies=_HOST_GATE, response_model=BoundaryContext)
def post_boundary_context(
    body: BoundaryContextRequest,
    request: Request,
) -> BoundaryContext:
    ws = ProjectWorkspace.open(resolve_project(body.path, request))
    try:
        with ws.transaction():
            context = EditService(ws).boundary_context(
                body.target, expected_geometry=body.expected_geometry
            )
        return context
    except DocumentConflictError as exc:
        raise coded_exception_error(409, exc, code="document_conflict") from exc
    except ValueError as exc:
        raise bad_request_error(exc) from exc


@router.post("/api/boundary/audition", dependencies=_HOST_GATE, response_model=BoundaryAudition)
def post_boundary_audition(
    body: BoundaryAuditionRequest,
    request: Request,
) -> BoundaryAudition:
    ws = ProjectWorkspace.open(resolve_project(body.path, request))
    restore_freed(ws, wait=False)
    with operation(project_ref(ws.project)):
        try:
            return PlayService(ws).audition_boundary(
                body.target, body.edit, body.expected_token, pad_sec=body.pad_sec
            )
        except DocumentConflictError as exc:
            raise coded_exception_error(409, exc, code="document_conflict") from exc
        except FileNotFoundError as exc:
            raise coded_exception_error(404, exc, code="boundary_audio_not_found") from exc
        except (ValueError, KeyError) as exc:
            raise coded_exception_error(400, exc, code="invalid_request") from exc


@router.get("/api/boundary/audition/{opaque_id}/{side}", dependencies=_MEDIA_HOST_GATE)
def get_boundary_audition_audio(
    opaque_id: str,
    side: str,
    request: Request,
    expected_token: str = Query(...),
) -> Response:
    try:
        project_path = PlayService.issued_boundary_project(opaque_id)
        ws = ProjectWorkspace.open(resolve_project(str(project_path), request))
        with operation(project_ref(ws.project)) as workspace:
            path = PlayService(ws).boundary_audio_path(opaque_id, side, expected_token)
            return audio_file_response(path, request=request, workspace=workspace)
    except DocumentConflictError as exc:
        raise coded_exception_error(409, exc, code="document_conflict") from exc
    except FileNotFoundError as exc:
        raise coded_exception_error(404, exc, code="boundary_audio_not_found") from exc
    except ValueError as exc:
        raise bad_request_error(exc) from exc
