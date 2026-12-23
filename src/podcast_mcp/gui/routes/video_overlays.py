"""Host-only HTTP adapter that lists video overlays and plans their layout.

Overlays change through the document commands (``AddOverlay`` and its siblings).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Literal, TypeVar, cast

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr

from podcast_mcp.gui.routes.deps import coded_http_error, resolve_project
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    BrandTemplate,
    OverlayPlanOptions,
    draw_overlay_picture,
    list_project_overlays,
    plan_project_overlay_layout,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.video_gate import video_enabled

router = APIRouter()
_T = TypeVar("_T")

_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")

WireAspect = Literal["16:9", "9:16", "1:1"]
CanvasAspect = Literal["16:9", "9:16", "1:1", "4:5"]
OverlayKindLiteral = Literal["broll", "still", "lower_third"]
ImageFitMode = Literal["contain", "cover"]
LowerThirdAlign = Literal["left", "center", "right"]


class _FromAttr(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class _StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BrandTemplatePayload(_StrictInput):
    name: StrictStr = "Default Brand"
    font_family: StrictStr = "Inter"
    primary_color: StrictStr = "#1D4ED8"
    secondary_color: StrictStr = "#0F172A"
    text_color: StrictStr = "#FFFFFF"
    background_color: StrictStr = "#0F172AE6"
    background_opacity: StrictFloat | StrictInt = Field(default=0.9, allow_inf_nan=False)
    caption_style_preset: StrictStr = "clean"
    corner_radius_px: StrictInt = 12
    lower_third_duration_sec: StrictFloat | StrictInt = Field(default=4.0, allow_inf_nan=False)


class OverlayLayoutRequest(_StrictInput):
    t_sec: StrictFloat | StrictInt = Field(default=0.0, allow_inf_nan=False)
    aspect: CanvasAspect = "16:9"
    width: StrictInt = Field(default=1920, ge=1)
    height: StrictInt = Field(default=1080, ge=1)
    phone_single_row: StrictBool = False
    drop_phone_conflicts: StrictBool = False
    fit_mode: ImageFitMode = "cover"
    alignment: LowerThirdAlign = "left"
    display_names: dict[StrictStr, StrictStr] | None = None
    subtitles: dict[StrictStr, StrictStr] | None = None
    template: BrandTemplatePayload | None = None


class OverlayFrameBoxResponse(BaseModel):
    aspect: WireAspect
    cx: float
    cy: float
    zoom: float


class OverlayEntryResponse(_FromAttr):
    id: str
    kind: OverlayKindLiteral
    start_sec: float
    end_sec: float
    duration_sec: float
    ref: str
    z: int
    framing: dict[WireAspect, OverlayFrameBoxResponse] | None = None
    media_path: str | None = None


class BrandTemplateResponse(BaseModel):
    name: str
    font_family: str
    primary_color: str
    secondary_color: str
    text_color: str
    background_color: str
    background_opacity: float
    caption_style_preset: str
    corner_radius_px: int
    lower_third_duration_sec: float


class OverlayListResponse(_FromAttr):
    visible: bool = False
    overlays: list[OverlayEntryResponse] = Field(default_factory=list)
    total_count: int = 0
    counts_by_kind: dict[str, int] = Field(default_factory=dict)
    aspect: CanvasAspect = "16:9"
    width: int = 1920
    height: int = 1080
    overlays_digest: str = ""
    brand_template: BrandTemplateResponse | None = None


class OverlayRectResponse(_FromAttr):
    x: int
    y: int
    width: int
    height: int


class OverlayLayoutItemResponse(_FromAttr):
    overlay_id: str
    kind: OverlayKindLiteral
    ref: str
    row: int
    start_sec: float
    end_sec: float
    z_index: int
    alpha: float
    rect: OverlayRectResponse
    display_name: str | None = None
    subtitle: str | None = None


class OverlayLayoutPlanResponse(_FromAttr):
    t_sec: float
    aspect: CanvasAspect
    width: int
    height: int
    phone_single_row: bool
    active_count: int
    items: list[OverlayLayoutItemResponse]
    overlays_digest: str
    brand_template: BrandTemplateResponse


def _coded_error(exc: CodedValueError) -> HTTPException:
    raw = str(exc)
    detail = "Request failed" if mentions_host_path(raw) else raw
    return coded_http_error(400, detail, code=exc.code)


def _call(fn: Callable[[], _T]) -> _T:
    try:
        return fn()
    except CodedValueError as exc:
        raise _coded_error(exc) from exc


def _active_project_path(request: Request, path: str | None) -> Path | None:
    if path is not None:
        return resolve_project(path, request)
    served = getattr(request.app.state, "served_project", None)
    return resolve_project(str(served), request) if served is not None else None


def _require_video_workspace(request: Request, path: str | None) -> ProjectWorkspace:
    if not video_enabled():
        raise coded_http_error(403, "Video editing is disabled", code="video_disabled")
    project_path = _active_project_path(request, path)
    if project_path is None:
        raise coded_http_error(400, "No active project is open.", code="no_active_project")
    project = load_project(project_path)
    if not project.timeline.cameras:
        raise coded_http_error(409, "This project has no video.", code="no_video")
    return ProjectWorkspace.open(project_path)


def _scrub_relpath(raw: str, workspace: Path) -> str:
    if not raw:
        return ""
    normalized = raw.replace("\\", "/")
    if normalized.startswith(("/", "~")) or _DRIVE_PREFIX_RE.match(normalized):
        if Path(raw).is_absolute():
            try:
                return Path(raw).resolve().relative_to(workspace.expanduser().resolve()).as_posix()
            except ValueError:
                pass
        return PurePosixPath(normalized).name
    posix = PurePosixPath(normalized)
    if ".." in posix.parts:
        return posix.name
    return posix.as_posix()


def _scrub_entry(entry: OverlayEntryResponse, workspace: Path) -> OverlayEntryResponse:
    if entry.media_path is None:
        return entry
    return entry.model_copy(update={"media_path": _scrub_relpath(entry.media_path, workspace)})


def _scrub_entries(
    entries: list[OverlayEntryResponse], workspace: Path
) -> list[OverlayEntryResponse]:
    return [_scrub_entry(item, workspace) for item in entries]


def _to_brand_template(payload: BrandTemplatePayload | None) -> BrandTemplate | None:
    if payload is None:
        return None
    return BrandTemplate(
        name=payload.name,
        font_family=payload.font_family,
        primary_color=payload.primary_color,
        secondary_color=payload.secondary_color,
        text_color=payload.text_color,
        background_color=payload.background_color,
        background_opacity=float(payload.background_opacity),
        caption_style_preset=payload.caption_style_preset,
        corner_radius_px=int(payload.corner_radius_px),
        lower_third_duration_sec=float(payload.lower_third_duration_sec),
    )


@router.get("/api/video/overlays", response_model=OverlayListResponse)
def video_overlays_list(
    request: Request,
    path: str | None = Query(None),
    aspect: CanvasAspect = Query("16:9"),
    width: int = Query(1920, ge=1),
    height: int = Query(1080, ge=1),
) -> OverlayListResponse:
    if not video_enabled():
        return OverlayListResponse(visible=False)
    project_path = _active_project_path(request, path)
    if project_path is None:
        return OverlayListResponse(visible=False)
    project = load_project(project_path)
    if not project.timeline.cameras:
        return OverlayListResponse(visible=False)
    ws = ProjectWorkspace.open(project_path)
    result = _call(
        lambda: list_project_overlays(
            ws, aspect=cast(WireAspect, aspect), width=width, height=height
        )
    )
    model = OverlayListResponse.model_validate(result)
    return model.model_copy(
        update={"visible": True, "overlays": _scrub_entries(model.overlays, project_path.parent)}
    )


@router.get(
    "/api/video/overlays/{overlay_id}/picture",
    response_class=Response,
    responses={200: {"content": {"image/png": {}}}},
)
def video_overlays_picture(
    overlay_id: str,
    request: Request,
    path: str | None = Query(None),
    aspect: CanvasAspect = Query("16:9"),
    at_sec: float = Query(0.0, ge=0.0, allow_inf_nan=False),
) -> Response:
    """One overlay alone in the frame, as an export draws it, for the picture in the app."""
    ws = _require_video_workspace(request, path)
    png = _call(
        lambda: draw_overlay_picture(ws.project, ws.path.parent, overlay_id, aspect, at_sec=at_sec)
    )
    return Response(png, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/api/video/overlays/layout", response_model=OverlayLayoutPlanResponse)
def video_overlays_layout(
    body: OverlayLayoutRequest,
    request: Request,
    path: str | None = Query(None),
) -> OverlayLayoutPlanResponse:
    ws = _require_video_workspace(request, path)

    def _run() -> OverlayLayoutPlanResponse:
        opts = OverlayPlanOptions(
            phone_single_row=body.phone_single_row,
            drop_phone_conflicts=body.drop_phone_conflicts,
            fit_mode=body.fit_mode,
            alignment=body.alignment,
            display_names=body.display_names,
            subtitles=body.subtitles,
            template=_to_brand_template(body.template),
        )
        res = plan_project_overlay_layout(
            ws,
            t_sec=float(body.t_sec),
            aspect=cast(WireAspect, body.aspect),
            width=int(body.width),
            height=int(body.height),
            options=opts,
        )
        return OverlayLayoutPlanResponse.model_validate(res)

    return _call(_run)
