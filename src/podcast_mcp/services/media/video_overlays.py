"""Video overlay edits, listing and layout planning (VID-18, #6194, #6045).

The ``apply_*`` functions change one project in place; the document command handlers wrap them
in a single undo step. A project with no cameras is refused with ``project_has_no_video``.
Overlays move with cuts and inserts in ``edits/program_remap.py``.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any

from podcast_mcp.engines import video_overlays as _vo
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_image_probe import probe_image_file
from podcast_mcp.engines.video_overlays import BrandTemplate
from podcast_mcp.engines.video_probe_parser import (
    effective_display_dimensions,
    parse_video_probe_payload,
    video_stream_info_from_probe,
)
from podcast_mcp.engines.video_reframe import AspectRatio, parse_aspect_ratio
from podcast_mcp.models import EpisodeProject, SourceRecording, VideoStreamInfo
from podcast_mcp.models.video import Aspect, Overlay, OverlayKind
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._lower_third_name import lower_third_name
from podcast_mcp.services.media.video_export import _resolve_contained_path
from podcast_mcp.util.coded_error import CodedValueError

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SAME_LENGTH_SEC = 1e-6
_TEXT_FIELDS = ("name", "subtitle", "align")


class _DictResult:
    def to_dict(self: Any) -> Mapping[str, Any]:
        def p(v: Any) -> Any:
            if hasattr(v, "to_dict"):
                return v.to_dict()
            if isinstance(v, Mapping):
                return {str(k): p(x) for k, x in v.items()}
            if isinstance(v, tuple):
                return [p(x) for x in v]
            return asdict(v) if isinstance(v, _vo.OverlayRect) else v

        return {f.name: p(getattr(self, f.name)) for f in fields(self)}


@dataclass(frozen=True)
class OverlayPlanOptions:
    phone_single_row: bool = False
    drop_phone_conflicts: bool = False
    fit_mode: _vo.ImageFitMode = "cover"
    template: BrandTemplate | None = None


@dataclass(frozen=True)
class OverlayEntryView(_DictResult):
    id: str
    kind: OverlayKind
    start_sec: float
    end_sec: float
    duration_sec: float
    ref: str
    z: int
    framing: Mapping[Aspect, Mapping[str, Any]] | None = None
    media_path: str | None = None
    name: str | None = None
    subtitle: str | None = None
    align: _vo.LowerThirdAlign = "left"
    source_start: float = 0.0


@dataclass(frozen=True)
class OverlayListResult(_DictResult):
    overlays: tuple[OverlayEntryView, ...]
    total_count: int
    counts_by_kind: Mapping[str, int]
    aspect: AspectRatio
    width: int
    height: int
    overlays_digest: str
    brand_template: Mapping[str, Any]


@dataclass(frozen=True)
class OverlayEditOutcome:
    """What one overlay edit did; ``source_id`` names a media source the edit registered."""

    overlay_id: str
    changed: bool = True
    source_id: str | None = None


@dataclass(frozen=True)
class OverlayLayoutItemView(_DictResult):
    overlay_id: str
    kind: OverlayKind
    ref: str
    row: int
    start_sec: float
    end_sec: float
    z_index: int
    alpha: float
    rect: _vo.OverlayRect
    display_name: str | None = None
    subtitle: str | None = None


@dataclass(frozen=True)
class OverlayLayoutPlanResult(_DictResult):
    t_sec: float
    aspect: AspectRatio
    width: int
    height: int
    phone_single_row: bool
    active_count: int
    items: tuple[OverlayLayoutItemView, ...]
    overlays_digest: str
    brand_template: Mapping[str, Any]


def _err(msg: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(msg, code=code)


def _require_video(project: EpisodeProject) -> None:
    if not project.timeline.cameras:
        raise _err("This project has no video.", "project_has_no_video")


def _safe_id(value: object, name: str) -> str:
    if not isinstance(value, str) or _CTRL_RE.search(value) or not value.strip():
        raise _err(f"{name} must be a non-empty string without control characters.")
    return value.strip()


def _finite_sec(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise _err(f"{name} must be a finite number >= 0.")
    if (out := float(value)) < 0.0:
        raise _err(f"{name} must be a finite number >= 0.")
    return 0.0 if out == 0.0 else out


def _tpl_aspect(
    template: BrandTemplate | None, aspect: object
) -> tuple[BrandTemplate, AspectRatio]:
    if template is not None and not isinstance(template, BrandTemplate):
        raise _err("template must be a BrandTemplate or None.")
    if not isinstance(aspect, str):
        raise _err("aspect must be a string.", "invalid_aspect_ratio")
    return (template if template is not None else BrandTemplate()), parse_aspect_ratio(aspect)


def _probe_overlay_source_video(kind: OverlayKind, media_file: Path) -> VideoStreamInfo | None:
    if kind == "still":
        info = probe_image_file(media_file)
        if info is None or info.codec not in ("png", "jpeg", "webp"):
            return None
        return VideoStreamInfo(
            codec=info.codec,
            width=info.width,
            height=info.height,
            fps_num=1,
            fps_den=1,
            duration_sec=0.0,
        )
    if kind == "broll":
        try:
            payload = FFmpegEngine().probe_video_json(media_file)
            return video_stream_info_from_probe(parse_video_probe_payload(payload))
        except (CodedValueError, OSError, RuntimeError, ValueError):
            return None
    return None


def _resolve_media(
    project: EpisodeProject,
    ws_root: Path,
    kind: OverlayKind,
    ref: str,
    media_path: Path | str | None,
) -> SourceRecording | None:
    existing = project.source_by_id(ref)
    if media_path is not None:
        res = _resolve_contained_path(ws_root, media_path, label="media_path")
        if not res.is_file():
            raise _err("Overlay media file is absent on disk.", "missing_media")
        if existing is not None:
            if _resolve_contained_path(ws_root, existing.path, label=f"source {ref!r}") != res:
                raise _err(f"Source {ref!r} is already bound to a different media path.")
            return None
        rel = res.relative_to(ws_root.expanduser().resolve()).as_posix()
        video = _probe_overlay_source_video(kind, res)
        dur = (
            video.duration_sec
            if (kind == "broll" and video is not None and video.duration_sec > 0)
            else None
        )
        return SourceRecording(id=ref, path=rel, duration_sec=dur, video=video)
    if existing is None:
        raise _err(f"Overlay media source {ref!r} is absent from project sources.", "missing_media")
    if not _resolve_contained_path(ws_root, existing.path, label=f"source {ref!r}").is_file():
        raise _err(f"Overlay media file for source {ref!r} is absent on disk.", "missing_media")
    return None


def _set_text(row: Overlay, given: Mapping[str, Any], now: Overlay | None = None) -> None:
    """Give a lower third its name, line and side. An empty one goes back to its default."""
    if row.kind != "lower_third" and any(given.get(k) is not None for k in _TEXT_FIELDS):
        raise _err("Only a lower third has a name, a subtitle and a side.")

    def wanted(key: str) -> Any:
        value = given.get(key)
        return getattr(now, key, None) if value is None else value

    row.name, row.subtitle = wanted("name") or None, wanted("subtitle") or None
    row.align = wanted("align") or "left"


def _set_source_start(
    project: EpisodeProject, row: Overlay, seconds: float | None, added: SourceRecording | None
) -> None:
    if not seconds:
        return
    if row.kind != "broll":
        raise _err("Only b-roll starts at a moment of its clip.")
    source = added or project.source_by_id(row.ref)
    length = source.duration_sec if source is not None else None
    if length and seconds >= length:
        raise _err(f"The clip is only {length:.1f} s long, so it can't start at {seconds:.1f} s.")
    row.source_start = seconds


def _sort_key(ov: Overlay) -> tuple[int, float, float, str]:
    return (ov.z, ov.start, ov.end, ov.id)


def _entry_view(project: EpisodeProject, ov: Overlay) -> OverlayEntryView:
    fr = (
        {
            k: {"aspect": b.aspect, "cx": b.cx, "cy": b.cy, "zoom": b.zoom}
            for k, b in ov.framing.items()
        }
        if ov.framing
        else None
    )
    src = project.source_by_id(ov.ref) if ov.kind in ("broll", "still") else None
    head = (ov.id, ov.kind, ov.start, ov.end, ov.end - ov.start, ov.ref, ov.z)
    text = (ov.name, ov.subtitle, ov.align, ov.source_start)
    return OverlayEntryView(*head, fr, src.path if src else None, *text)


def _to_engine(
    project: EpisodeProject, overlays: Sequence[Overlay], opts: OverlayPlanOptions | None = None
) -> tuple[_vo.VideoOverlay, ...]:
    cfg = opts if opts is not None else OverlayPlanOptions()
    out: list[_vo.VideoOverlay] = []
    for ov in sorted(overlays, key=_sort_key):
        if ov.kind == "lower_third":
            c: _vo.MediaOverlayContent | _vo.LowerThirdContent = _vo.LowerThirdContent(
                ov.ref, lower_third_name(project, ov), ov.subtitle or "", ov.align
            )
        else:
            c = _vo.MediaOverlayContent(ov.ref, ov.source_start, cfg.fit_mode)
        out.append(_vo.VideoOverlay(ov.id, ov.kind, ov.z, ov.start, ov.end, c))
    return tuple(out)


def list_project_overlays(
    ws: ProjectWorkspace,
    *,
    aspect: Aspect = "16:9",
    width: int = 1920,
    height: int = 1080,
    template: BrandTemplate | None = None,
) -> OverlayListResult:
    """List ``program.overlays`` deterministically with counts, brand summary, and digest."""
    _require_video(ws.project)
    tpl, asp = _tpl_aspect(template, aspect)
    ordered = sorted(ws.project.timeline.program.overlays, key=_sort_key)
    dig = _vo.overlays_digest(_to_engine(ws.project, ordered), tpl, asp, width, height)
    views = tuple(_entry_view(ws.project, ov) for ov in ordered)
    counts = {k: sum(1 for o in ordered if o.kind == k) for k in ("broll", "still", "lower_third")}
    return OverlayListResult(views, len(views), counts, asp, width, height, dig, asdict(tpl))


def _unique_id(base: str, used: frozenset[str]) -> str:
    n, cand = 2, base
    while cand in used:
        cand, n = f"{base}-{n}", n + 1
    return cand


def _find_overlay(project: EpisodeProject, overlay_id: str) -> Overlay:
    _require_video(project)
    for overlay in project.timeline.program.overlays:
        if overlay.id == overlay_id:
            return overlay
    raise _err(f"No overlay {overlay_id!r}.", "overlay_not_found")


def _store(
    project: EpisodeProject, overlays: Sequence[Overlay], source: SourceRecording | None = None
) -> None:
    if source is not None:
        project.sources.append(source)
    project.timeline.program.overlays = sorted(overlays, key=_sort_key)


def apply_add_overlay(
    project: EpisodeProject, ws_root: Path, payload: Mapping[str, Any]
) -> OverlayEditOutcome:
    """Add an overlay, registering ``media_path`` as source ``ref`` when the project lacks it."""
    _require_video(project)
    kind, ref = payload["kind"], _safe_id(payload["ref"], "ref")
    start, end, z = payload["start"], payload["end"], payload.get("z", 0)
    media_path = payload.get("media_path")
    source: SourceRecording | None = None
    if kind == "lower_third":
        if media_path is not None:
            raise _err("lower_third overlays do not accept media_path.")
        added = _vo.build_speaker_lower_third(
            ref, payload.get("name") or ref, start_sec=start, duration_sec=end - start, row=z
        )
    else:
        source = _resolve_media(project, ws_root, kind, ref, media_path)
        slug = _SLUG_RE.sub("-", ref).strip("-") or kind
        added = _vo.VideoOverlay(
            f"{kind}-{slug}-{round(start * 1000)}",
            kind,
            z,
            start,
            end,
            _vo.MediaOverlayContent(ref),
        )
    overlays = project.timeline.program.overlays
    overlay_id = _unique_id(added.overlay_id, frozenset(o.id for o in overlays))
    _vo.add_overlay(_to_engine(project, overlays), replace(added, overlay_id=overlay_id))
    row = Overlay(
        id=overlay_id,
        kind=kind,
        start=start,
        end=end,
        ref=ref,
        z=z,
        framing=payload.get("framing") or None,
    )
    _set_text(row, payload)
    _set_source_start(project, row, payload.get("source_start"), source)
    _store(project, [*overlays, row], source)
    return OverlayEditOutcome(overlay_id, source_id=source.id if source else None)


def _check_place(
    project: EpisodeProject, target: Overlay, start: float, end: float, z: int
) -> float:
    """Move ``target`` when its length is kept, else trim it, then check its row is free there.

    Returns where in its clip b-roll starts then: a trimmed start takes that along.
    """
    others = tuple(
        o
        for o in _to_engine(project, project.timeline.program.overlays)
        if o.overlay_id != target.id
    )
    current = _to_engine(project, [target])
    if abs((end - start) - (target.end - target.start)) <= _SAME_LENGTH_SEC:
        (placed,) = _vo.move_overlay(current, target.id, new_start_sec=start, new_row=z)
    elif start >= target.end or end <= target.start:
        # Somewhere else altogether, so its clip starts where it did.
        elsewhere = replace(current[0], start_sec=start, end_sec=end)
        (placed,) = _vo.trim_overlay([elsewhere], target.id)
    else:
        (placed,) = _vo.trim_overlay(current, target.id, new_start_sec=start, new_end_sec=end)
    placed = replace(placed, row=z)
    _vo.add_overlay(others, placed)
    content = placed.content
    return content.source_start_sec if isinstance(content, _vo.MediaOverlayContent) else 0.0


def apply_update_overlay(
    project: EpisodeProject, ws_root: Path, payload: Mapping[str, Any]
) -> OverlayEditOutcome:
    """Change what ``payload`` names on one overlay; an empty ``framing`` clears it."""
    target = _find_overlay(project, payload["overlay_id"])

    def wanted(key: str) -> Any:
        value = payload.get(key)
        return getattr(target, key) if value is None else value

    ref, media_path = _safe_id(wanted("ref"), "ref"), payload.get("media_path")
    source: SourceRecording | None = None
    if target.kind == "lower_third":
        if media_path is not None:
            raise _err("lower_third overlays do not accept media_path.")
    elif ref != target.ref or media_path is not None:
        source = _resolve_media(project, ws_root, target.kind, ref, media_path)
    start, end, z = wanted("start"), wanted("end"), wanted("z")
    source_start = payload.get("source_start")
    if source_start is None and ref != target.ref:
        source_start = 0.0
    checked = target
    if source_start is not None and target.kind == "broll":
        # Where it starts is named, so an earlier start needs no earlier picture.
        checked = target.model_copy(update={"source_start": max(0.0, target.start - start)})
    trimmed = _check_place(project, checked, start, end, z)
    row = Overlay(
        id=target.id,
        kind=target.kind,
        start=start,
        end=end,
        ref=ref,
        z=z,
        framing=wanted("framing") or None,
    )
    _set_text(row, payload, target)
    if source_start is None:
        row.source_start = trimmed
    else:
        _set_source_start(project, row, source_start, source)
    if row == target and source is None:
        return OverlayEditOutcome(target.id, changed=False)
    others = [o for o in project.timeline.program.overlays if o.id != target.id]
    _store(project, [*others, row], source)
    return OverlayEditOutcome(target.id, source_id=source.id if source else None)


def apply_move_overlay(
    project: EpisodeProject, ws_root: Path, payload: Mapping[str, Any]
) -> OverlayEditOutcome:
    """Start an overlay at another time, and optionally on another row, keeping its length."""
    target = _find_overlay(project, payload["overlay_id"])
    start = payload["start"]
    end = target.end if start == target.start else start + (target.end - target.start)
    return apply_update_overlay(project, ws_root, {**payload, "end": end})


def apply_remove_overlay(
    project: EpisodeProject, _ws_root: Path, payload: Mapping[str, Any]
) -> OverlayEditOutcome:
    target = _find_overlay(project, payload["overlay_id"])
    _store(project, [o for o in project.timeline.program.overlays if o.id != target.id])
    return OverlayEditOutcome(target.id)


def _overlay_source_dims(
    project: EpisodeProject, ws_root: Path, overlays: Sequence[_vo.VideoOverlay]
) -> Mapping[str, tuple[int, int]]:
    sdims: dict[str, tuple[int, int]] = {
        s.id: effective_display_dimensions(s.video.width, s.video.height, s.video.rotation)
        for s in project.sources
        if s.video is not None
    }
    for ov in overlays:
        if ov.kind != "still" or not isinstance(ov.content, _vo.MediaOverlayContent):
            continue
        aid = ov.content.asset_id
        if aid in sdims:
            continue
        src = project.source_by_id(aid)
        if src is None:
            continue
        try:
            contained = _resolve_contained_path(ws_root, src.path, label=f"source {src.id!r}")
        except CodedValueError:
            continue
        info = probe_image_file(contained)
        if info is not None and info.codec in ("png", "jpeg", "webp"):
            sdims[aid] = (info.width, info.height)
    return sdims


def plan_project_overlay_layout(
    ws: ProjectWorkspace,
    *,
    t_sec: float = 0.0,
    aspect: Aspect = "16:9",
    width: int = 1920,
    height: int = 1080,
    options: OverlayPlanOptions | None = None,
) -> OverlayLayoutPlanResult:
    """Plan active overlay render rectangles, alpha, and z-order at ``t_sec``."""
    _require_video(ws.project)
    if options is not None and not isinstance(options, OverlayPlanOptions):
        raise _err("options must be OverlayPlanOptions or None.")
    o = options if options is not None else OverlayPlanOptions()
    if not isinstance(o.phone_single_row, bool) or not isinstance(o.drop_phone_conflicts, bool):
        raise _err("phone_single_row and drop_phone_conflicts must be bools.")
    tpl, asp = _tpl_aspect(o.template, aspect)
    ct = _finite_sec(t_sec, "t_sec")
    eng = _to_engine(ws.project, ws.project.timeline.program.overlays, o)
    if o.phone_single_row:
        eng = _vo.enforce_phone_single_row(eng, drop_conflicts=o.drop_phone_conflicts)
    sdims = _overlay_source_dims(ws.project, ws.path.parent, eng)
    renders = _vo.plan_overlay_frame(
        eng, ct, aspect=asp, canvas_width=width, canvas_height=height, source_dims=sdims
    )
    dig = _vo.overlays_digest(eng, tpl, asp, width, height)
    items: list[OverlayLayoutItemView] = []
    for r in renders:
        ov, c = r.overlay, r.overlay.content
        if isinstance(c, _vo.LowerThirdContent):
            ref, dn, sub = c.speaker_id, c.display_name, c.subtitle
        else:
            ref, dn, sub = c.asset_id, None, None
        head = (ov.overlay_id, ov.kind, ref, ov.row, ov.start_sec, ov.end_sec, r.z_index)
        items.append(OverlayLayoutItemView(*head, r.alpha, r.rect, dn, sub))
    return OverlayLayoutPlanResult(
        ct, asp, width, height, o.phone_single_row, len(items), tuple(items), dig, asdict(tpl)
    )
