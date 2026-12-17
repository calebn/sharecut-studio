"""Host and live-review-guest HTTP routes for episode live approval state."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Literal

from fastapi import APIRouter, Body, Query, Request
from pydantic import BaseModel, Field

from podcast_mcp.gui.routes.deps import require_authz, resolve_project
from podcast_mcp.gui.routes.guest_errors import guest_boundary
from podcast_mcp.gui.routes.share_common import check_share_token, rate_limit_share
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import GuestRequest, LiveApprovalService

log = logging.getLogger(__name__)

host_router = APIRouter()
guest_router = APIRouter()

ApprovalStatus = Literal["none", "approved", "changed_since_approved"]


class LiveApprovalChangedBand(BaseModel):
    track_id: str
    track_label: str
    kind: Literal["audio", "level_fx", "timing"]
    source_id: str | None = None
    source: str | None = None
    source_intervals: list[list[float]] = Field(default_factory=list)
    summary: str


class LiveApprovalEntry(BaseModel):
    share_id: str
    reviewer_label: str
    reviewer_role: str
    status: Literal["approved", "changed_since_approved"]
    approved_edit_head_id: str
    approved_at: str
    pinned: bool = False
    version_id: str | None = None
    version_label: str | None = None
    changed_bands: list[LiveApprovalChangedBand] = Field(default_factory=list)


class HostLiveApprovalResponse(BaseModel):
    status: ApprovalStatus
    current_edit_head_id: str
    approved_count: int
    changed_count: int
    changed_bands: list[LiveApprovalChangedBand] = Field(default_factory=list)
    approvals: list[LiveApprovalEntry]
    cleared: int | None = None


class GuestLiveApprovalRequest(GuestRequest):
    reviewer_name: str = Field(default="", max_length=200)


class GuestLiveApprovalResponse(BaseModel):
    status: ApprovalStatus
    can_approve: bool
    reviewer_role: str
    reviewer_label: str | None = None
    approved_edit_head_id: str | None = None
    approved_at: str | None = None
    current_edit_head_id: str
    pinned: bool = False
    version_id: str | None = None
    version_label: str | None = None
    changed_bands: list[LiveApprovalChangedBand] = Field(default_factory=list)


@host_router.get("/api/review-approvals", response_model=HostLiveApprovalResponse)
def get_host_review_approvals(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
) -> Mapping[str, object]:
    require_authz(request)
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    return LiveApprovalService.host_status(ws)


@host_router.delete("/api/review-approvals", response_model=HostLiveApprovalResponse)
def delete_host_review_approvals(
    request: Request,
    path: str = Query(..., description="Path to episode.sharecut"),
    share_id: str | None = Query(
        default=None,
        description="Optional share id to clear; omit to clear all live approvals.",
    ),
) -> Mapping[str, object]:
    require_authz(request)
    project_path = resolve_project(path, request)
    ws = ProjectWorkspace.open(project_path)
    return LiveApprovalService.host_clear(ws, share_id=share_id)


@guest_router.get("/api/review/{token}/approval", response_model=GuestLiveApprovalResponse)
def get_guest_review_approval(token: str) -> Mapping[str, object]:
    rate_limit_share(token, "read")
    with guest_boundary(log, "guest review approval status"):
        check_share_token(token)
        return LiveApprovalService.guest_status(token)


@guest_router.post("/api/review/{token}/approval", response_model=GuestLiveApprovalResponse)
def post_guest_review_approval(
    token: str,
    body: GuestLiveApprovalRequest = Body(default_factory=GuestLiveApprovalRequest),
) -> Mapping[str, object]:
    rate_limit_share(token, "mutate")
    with guest_boundary(log, "guest review approval set"):
        check_share_token(token)
        return LiveApprovalService.guest_approve(token, reviewer_name=body.reviewer_name)


@guest_router.delete("/api/review/{token}/approval", response_model=GuestLiveApprovalResponse)
def delete_guest_review_approval(token: str) -> Mapping[str, object]:
    rate_limit_share(token, "mutate")
    with guest_boundary(log, "guest review approval clear"):
        check_share_token(token)
        return LiveApprovalService.guest_clear(token)
