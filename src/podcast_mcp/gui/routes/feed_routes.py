"""Podcast listing HTTP adapters over ``FeedService``."""

from __future__ import annotations

import logging
import re
from pathlib import PureWindowsPath
from typing import Any

from fastapi import APIRouter, Query, Request

from podcast_mcp.gui.response_schemas import (
    FeedServedResponse,
    GroundedCopyCheckResponse,
    GroundedCopyDecideResponse,
    GroundedCopyListResponse,
)
from podcast_mcp.gui.routes.deps import (
    coded_exception_error,
    document_conflict_error,
    resolve_project,
)
from podcast_mcp.gui.routes.project import pin_served_if_allowed
from podcast_mcp.gui.schemas import (
    FeedEditRequest,
    FeedWriteRequest,
    GroundedCopyCheckRequest,
    GroundedCopyDecideRequest,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    FeedService,
    GroundedCopyService,
    ProposalStatus,
    is_local_art,
)
from podcast_mcp.services.document_sync import DocumentConflictError
from podcast_mcp.util.coded_error import CodedValueError

router = APIRouter()
log = logging.getLogger(__name__)


def served(service: FeedService, *, guest: bool = False) -> dict[str, Any]:
    """The wire view and the item as the feed file will carry it, for the XML pane.

    A guest never learns the titles of shows its episode is not linked to, nor where on the
    host's machine a file lives.
    """
    view = service.present("facts")
    assert isinstance(view, dict)
    if guest and view["show"]["kind"] == "choose":
        view["show"]["shows"] = []
    if guest:
        _name_local_files_only(view)
    return {"view": view, "itemXml": service.present("item_xml")}


def _is_host_path(value: object) -> bool:
    return isinstance(value, str) and is_local_art(value) and bool(re.search(r"[/\\]|^~", value))


def _name_local_files_only(view: dict[str, Any]) -> None:
    """Replace a path on the host's machine with its file name in the art rows of a guest's view."""
    image = view.get("channel", {}).get("channel.image")
    if image is not None and _is_host_path(image.get("value")):
        image["value"] = PureWindowsPath(image["value"]).name
    art = view.get("sections", {}).get("art", {}).get("value")
    if art is not None and _is_host_path(art.get("src")):
        art["src"] = PureWindowsPath(art["src"]).name


@router.get(
    "/api/feed",
    response_model=FeedServedResponse,
    response_model_exclude_unset=True,
)
def get_feed(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> dict[str, Any]:
    project_path = resolve_project(path, request)
    pin_served_if_allowed(request, project_path)
    return served(FeedService(ProjectWorkspace.open(project_path)))


@router.post(
    "/api/feed/edit",
    response_model=FeedServedResponse,
    response_model_exclude_unset=True,
)
def edit_feed(
    body: FeedEditRequest,
    request: Request,
) -> dict[str, Any]:
    """Pin or unpin one listing value as the host. It undoes like any episode edit."""
    project_path = resolve_project(body.path, request)
    pin_served_if_allowed(request, project_path)
    service = FeedService(ProjectWorkspace.open(project_path))
    try:
        expected = None if body.expected is None else body.expected.model_dump()
        service.apply(body.edit, body.by, expected)
    except DocumentConflictError as exc:
        raise document_conflict_error(exc) from exc
    except CodedValueError as exc:
        raise coded_exception_error(400, exc, code="feed_edit_invalid") from exc
    return served(FeedService(ProjectWorkspace.open(project_path)))


@router.post(
    "/api/feed/write",
    response_model=FeedServedResponse,
    response_model_exclude_unset=True,
)
def write_feed_file(
    body: FeedWriteRequest,
    request: Request,
) -> dict[str, Any]:
    """Write the episode's feed file as the host. Refused with 400 while a blocker stands."""
    project_path = resolve_project(body.path, request)
    pin_served_if_allowed(request, project_path)
    service = FeedService(ProjectWorkspace.open(project_path))
    try:
        service.write()
    except CodedValueError as exc:
        status = 500 if exc.code == "feed_write_failed" else 400
        raise coded_exception_error(status, exc, code="feed_write_refused") from exc
    return served(FeedService(ProjectWorkspace.open(project_path)))


@router.get(
    "/api/feed/grounded-copy",
    response_model=GroundedCopyListResponse,
)
def get_grounded_copy(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
    status: ProposalStatus | None = Query(None, description="Optional status filter"),
    detect_callouts: bool = Query(True, description="Include detected link callouts"),
) -> dict[str, Any]:
    """List pending and decided grounded show-note bullets and approved-clip copy."""
    project_path = resolve_project(path, request)
    pin_served_if_allowed(request, project_path)
    service = GroundedCopyService(ProjectWorkspace.open(project_path))
    try:
        return dict(service.list_proposals(status=status, detect_callouts=detect_callouts))
    except CodedValueError as exc:
        raise coded_exception_error(400, exc, code="grounded_copy_invalid") from exc


@router.post(
    "/api/feed/grounded-copy/decide",
    response_model=GroundedCopyDecideResponse,
    response_model_exclude_unset=True,
)
def decide_grounded_copy(
    body: GroundedCopyDecideRequest,
    request: Request,
) -> dict[str, Any]:
    """Accept or reject grounded show-note or clip-copy proposals as the host."""
    project_path = resolve_project(body.path, request)
    pin_served_if_allowed(request, project_path)
    ws = ProjectWorkspace.open(project_path)
    service = GroundedCopyService(ws)
    try:
        decision = service.decide(
            accept_ids=body.accept_ids,
            reject_ids=body.reject_ids,
            allow_ungrounded=body.allow_ungrounded,
            keep_rejected=True,
        )
    except CodedValueError as exc:
        status = 404 if exc.code in {"proposal_not_found", "social_clip_not_found"} else 400
        raise coded_exception_error(status, exc, code="grounded_copy_decide_refused") from exc
    return {
        "decision": dict(decision),
        "groundedCopy": dict(service.list_proposals()),
        "feed": served(FeedService(ProjectWorkspace.open(project_path))),
    }


@router.post(
    "/api/feed/grounded-copy/check",
    response_model=GroundedCopyCheckResponse,
)
def check_grounded_copy(
    body: GroundedCopyCheckRequest,
    request: Request,
) -> dict[str, Any]:
    """Re-verify stored grounded show-note and clip-copy proposals against the transcript."""
    project_path = resolve_project(body.path, request)
    pin_served_if_allowed(request, project_path)
    ws = ProjectWorkspace.open(project_path)
    service = GroundedCopyService(ws)
    try:
        checked = service.check(ids=body.ids)
    except CodedValueError as exc:
        raise coded_exception_error(400, exc, code="grounded_copy_check_failed") from exc
    return {
        "checked": dict(checked),
        "groundedCopy": dict(service.list_proposals()),
    }
