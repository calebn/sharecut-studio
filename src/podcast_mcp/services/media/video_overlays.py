"""Video overlays, lower thirds, layout planning, and ripple service (VID-18, #6194).

All project mutations go atomically through ``submit_system_mutation`` and preserve
audio-only sovereignty (refusing empty ``project.timeline.cameras`` with ``code="no_video"``).
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.engines import video_overlays as _vo
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_image_probe import probe_image_file
from podcast_mcp.engines.video_overlays import BrandTemplate, TimelineCut, TimelineInsert
from podcast_mcp.engines.video_probe_parser import (
    effective_display_dimensions,
    parse_video_probe_payload,
    video_stream_info_from_probe,
)
from podcast_mcp.engines.video_reframe import AspectRatio, parse_aspect_ratio
from podcast_mcp.models import EpisodeProject, SourceRecording, VideoStreamInfo
from podcast_mcp.models.video import Aspect, FrameBox, Overlay, OverlayKind
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.video_export import _resolve_contained_path
from podcast_mcp.services.media.video_reframe import _parse_frame_box
from podcast_mcp.util.coded_error import CodedValueError

_CLIENT_ID = "system:video_overlays"
_KINDS: dict[str, OverlayKind] = {"broll": "broll", "still": "still", "lower_third": "lower_third"}
_WIRE: dict[str, Aspect] = {"16:9": "16:9", "9:16": "9:16", "1:1": "1:1"}
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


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
class OverlayAddOptions:
    overlay_id: str | None = None
    z: int = 0
    framing: FrameBox | Mapping[Any, Any] | None = None
    media_path: Path | str | None = None
    phone_single_row: bool = False
    display_name: str | None = None
    subtitle: str = ""
    alignment: _vo.LowerThirdAlign = "left"
    fade_sec: float = 0.25
    template: BrandTemplate | None = None
    aspect: Aspect = "16:9"
    width: int = 1920
    height: int = 1080


@dataclass(frozen=True)
class OverlayUpdateSpec:
    start_sec: float | None = None
    end_sec: float | None = None
    move_to_sec: float | None = None
    z: int | None = None
    ref: str | None = None
    media_path: Path | str | None = None
    framing: FrameBox | Mapping[Any, Any] | None = None
    clear_framing: bool = False
    phone_single_row: bool = False
    min_duration_sec: float = _vo.DEFAULT_MIN_OVERLAY_DURATION_SEC
    template: BrandTemplate | None = None
    aspect: Aspect = "16:9"
    width: int = 1920
    height: int = 1080


@dataclass(frozen=True)
class OverlayPlanOptions:
    phone_single_row: bool = False
    drop_phone_conflicts: bool = False
    fit_mode: _vo.ImageFitMode = "cover"
    alignment: _vo.LowerThirdAlign = "left"
    display_names: Mapping[str, str] | None = None
    subtitles: Mapping[str, str] | None = None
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
class OverlayMutationResult(_DictResult):
    operation: Literal["add", "update", "remove"]
    overlay_id: str
    overlay: OverlayEntryView | None
    overlays: tuple[OverlayEntryView, ...]
    total_count: int
    overlays_digest: str
    registered_source_id: str | None = None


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


@dataclass(frozen=True)
class OverlayRippleResult(_DictResult):
    coordinate_space: _vo.RippleCoordSpace
    edit_count: int
    removed_ids: tuple[str, ...]
    remaining_count: int
    overlays: tuple[OverlayEntryView, ...]
    overlays_digest: str


def _err(msg: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(msg, code=code)


def _require_video(project: EpisodeProject) -> None:
    if not project.timeline.cameras:
        raise _err("This project has no video.", "no_video")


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


def _merge_framing(
    existing: Mapping[Aspect, FrameBox] | None, framing: FrameBox | Mapping[Any, Any]
) -> Mapping[Aspect, FrameBox]:
    cur = {k: v.model_copy() for k, v in existing.items()} if existing else {}
    if isinstance(framing, FrameBox) or (isinstance(framing, Mapping) and "aspect" in framing):
        box = _parse_frame_box(framing)
        cur[box.aspect] = box
        return cur
    if not isinstance(framing, Mapping) or not framing:
        raise _err("framing map must be non-empty.")
    out: dict[Aspect, FrameBox] = {}
    for key, val in framing.items():
        if not isinstance(key, str) or key.strip() not in _WIRE:
            raise _err("aspect must be one of 16:9, 9:16, or 1:1.", "invalid_aspect_ratio")
        wk, box = _WIRE[key.strip()], _parse_frame_box(val)
        if box.aspect != wk:
            raise _err(f"framing key {wk!r} does not match box.aspect {box.aspect!r}.")
        out[wk] = box
    return out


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


def _speaker_name(project: EpisodeProject, ref: str) -> str:
    for trk in project.timeline.tracks:
        cand = (trk.speaker or trk.label or "").strip()
        if (trk.id == ref or trk.speaker == ref) and cand and not _CTRL_RE.search(cand):
            return cand
    return ref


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
    return OverlayEntryView(*head, fr, src.path if src else None)


def _to_engine(
    project: EpisodeProject, overlays: Sequence[Overlay], opts: OverlayPlanOptions | None = None
) -> tuple[_vo.VideoOverlay, ...]:
    cfg = opts if opts is not None else OverlayPlanOptions()
    dn, sn = cfg.display_names, cfg.subtitles
    out: list[_vo.VideoOverlay] = []
    for ov in sorted(overlays, key=_sort_key):
        if ov.kind == "lower_third":
            name = dn[ov.ref] if dn is not None and ov.ref in dn else _speaker_name(project, ov.ref)
            sub = sn[ov.ref] if sn is not None and ov.ref in sn else ""
            c: _vo.MediaOverlayContent | _vo.LowerThirdContent = _vo.LowerThirdContent(
                ov.ref, name, sub, cfg.alignment
            )
        else:
            c = _vo.MediaOverlayContent(ov.ref, 0.0, cfg.fit_mode)
        out.append(_vo.VideoOverlay(ov.id, ov.kind, ov.z, ov.start, ov.end, c))
    return tuple(out)


def _to_models(
    overlays: Sequence[_vo.VideoOverlay], f_map: Mapping[str, Mapping[Aspect, FrameBox]]
) -> tuple[Overlay, ...]:
    rows: list[Overlay] = []
    for o in overlays:
        c = o.content
        ref = c.speaker_id if isinstance(c, _vo.LowerThirdContent) else c.asset_id
        raw = f_map.get(o.overlay_id)
        fr = {k: v.model_copy() for k, v in raw.items()} if raw else None
        rows.append(
            Overlay(
                id=o.overlay_id,
                kind=o.kind,
                start=o.start_sec,
                end=o.end_sec,
                ref=ref,
                z=o.row,
                framing=fr,
            )
        )
    return tuple(sorted(rows, key=_sort_key))


def _persist(
    ws: ProjectWorkspace,
    next_models: Sequence[Overlay],
    labels: tuple[str, str, str],
    new_source: SourceRecording | None = None,
) -> tuple[OverlayEntryView, ...]:
    from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

    before, after, op = labels

    def apply(project: EpisodeProject) -> tuple[OverlayEntryView, ...]:
        _require_video(project)
        if new_source is not None and project.source_by_id(new_source.id) is None:
            project.sources.append(new_source.model_copy(deep=True))
        project.timeline.program.overlays = [o.model_copy(deep=True) for o in next_models]
        ordered = sorted(project.timeline.program.overlays, key=_sort_key)
        return tuple(_entry_view(project, o) for o in ordered)

    spec = SystemHistorySpec(before=before, after=after, operation=op)
    return submit_system_mutation(
        ws, after, apply, mode="mutate", client_id=_CLIENT_ID, projection="full", history=spec
    )


def _commit_mutation(
    ws: ProjectWorkspace,
    op: Literal["add", "update", "remove"],
    oid: str,
    eng: Sequence[_vo.VideoOverlay],
    fr: Mapping[str, Mapping[Aspect, FrameBox]],
    tail: tuple[str, SourceRecording | None],
) -> OverlayMutationResult:
    dig, new_src = tail
    past = {"add": "added", "update": "updated", "remove": "removed"}[op]
    lbl = (f"{op} overlay {oid}", f"{past} overlay {oid}", f"{op}_project_overlay")
    views = _persist(ws, _to_models(eng, fr), lbl, new_src)
    hit = None if op == "remove" else next(v for v in views if v.id == oid)
    reg = new_src.id if new_src else None
    return OverlayMutationResult(op, oid, hit, views, len(views), dig, reg)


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


def _build_added(
    ws: ProjectWorkspace,
    kind: OverlayKind,
    ref: str,
    span: tuple[float, float],
    o: OverlayAddOptions,
) -> tuple[_vo.VideoOverlay, SourceRecording | None]:
    s0, s1 = span
    if isinstance(o.z, bool) or not isinstance(o.z, int) or o.z < 0:
        raise _err("z must be an integer >= 0.")
    used = frozenset(x.id for x in ws.project.timeline.program.overlays)
    eid = None if o.overlay_id is None else _safe_id(o.overlay_id, "overlay_id")
    if kind == "lower_third":
        if o.media_path is not None:
            raise _err("lower_third overlays do not accept media_path.")
        nm = o.display_name if o.display_name is not None else _speaker_name(ws.project, ref)
        lt = _vo.build_speaker_lower_third(
            ref,
            nm,
            o.subtitle,
            start_sec=s0,
            template=o.template,
            duration_sec=s1 - s0,
            overlay_id=eid,
            row=o.z,
            alignment=o.alignment,
            fade_sec=o.fade_sec,
        )
        return (
            replace(lt, overlay_id=_unique_id(lt.overlay_id, used)) if eid is None else lt
        ), None
    new_src = _resolve_media(ws.project, ws.path.parent, kind, ref, o.media_path)
    slug = _SLUG_RE.sub("-", ref).strip("-") or kind
    oid = _unique_id(f"{kind}-{slug}-{round(s0 * 1000)}", used) if eid is None else eid
    return _vo.VideoOverlay(oid, kind, o.z, s0, s1, _vo.MediaOverlayContent(ref)), new_src


def add_project_overlay(
    ws: ProjectWorkspace,
    *,
    kind: OverlayKind,
    ref: str,
    start_sec: float,
    end_sec: float,
    options: OverlayAddOptions | None = None,
) -> OverlayMutationResult:
    """Validate and add a timed overlay to ``program.overlays`` atomically."""
    _require_video(ws.project)
    if options is not None and not isinstance(options, OverlayAddOptions):
        raise _err("options must be OverlayAddOptions or None.")
    o = options if options is not None else OverlayAddOptions()
    if not isinstance(kind, str) or kind not in _KINDS:
        raise _err(f"Unsupported overlay kind {kind!r}.")
    if not isinstance(o.phone_single_row, bool):
        raise _err("phone_single_row must be a bool.")
    ck, cr = _KINDS[kind], _safe_id(ref, "ref")
    s0, s1 = _finite_sec(start_sec, "start_sec"), _finite_sec(end_sec, "end_sec")
    if s1 <= s0:
        raise _err(f"end_sec ({s1}) must be > start_sec ({s0}).")
    tpl, asp = _tpl_aspect(o.template, o.aspect)
    pframe = None if o.framing is None else _merge_framing(None, o.framing)
    cand, new_src = _build_added(ws, ck, cr, (s0, s1), o)
    mr = _vo.PHONE_MAX_OVERLAY_ROWS if o.phone_single_row else None
    cur_ovs = ws.project.timeline.program.overlays
    eng = _vo.add_overlay(_to_engine(ws.project, cur_ovs), cand, max_rows=mr)
    dig = _vo.overlays_digest(eng, tpl, asp, o.width, o.height)
    fr: dict[str, Mapping[Aspect, FrameBox]] = {x.id: x.framing for x in cur_ovs if x.framing}
    if pframe is not None:
        fr[cand.overlay_id] = pframe
    return _commit_mutation(ws, "add", cand.overlay_id, eng, fr, (dig, new_src))


def _apply_timing_and_ref(
    ws: ProjectWorkspace, target: Overlay, u: OverlayUpdateSpec, tpl: BrandTemplate
) -> tuple[tuple[_vo.VideoOverlay, ...], SourceRecording | None]:
    ex = _to_engine(ws.project, ws.project.timeline.program.overlays)
    mr = _vo.PHONE_MAX_OVERLAY_ROWS if u.phone_single_row else None
    if u.z is not None and (isinstance(u.z, bool) or not isinstance(u.z, int) or u.z < 0):
        raise _err("z must be an integer >= 0.")
    tid = target.id
    if u.move_to_sec is not None:
        eng = _vo.move_overlay(ex, tid, new_start_sec=u.move_to_sec, new_row=u.z, max_rows=mr)
    elif u.start_sec is not None or u.end_sec is not None:
        eng = _vo.trim_overlay(
            ex,
            tid,
            new_start_sec=u.start_sec,
            new_end_sec=u.end_sec,
            min_duration_sec=u.min_duration_sec,
        )
        if u.z is not None or u.phone_single_row:
            s0 = next(o.start_sec for o in eng if o.overlay_id == tid)
            eng = _vo.move_overlay(eng, tid, new_start_sec=s0, new_row=u.z, max_rows=mr)
    elif u.z is not None or u.phone_single_row:
        eng = _vo.move_overlay(ex, tid, new_start_sec=target.start, new_row=u.z, max_rows=mr)
    else:
        eng = ex
    nref, new_src = (target.ref if u.ref is None else _safe_id(u.ref, "ref")), None
    if target.kind == "lower_third":
        if u.media_path is not None:
            raise _err("lower_third overlays do not accept media_path.")
        if u.ref is not None:
            cur = next(o for o in eng if o.overlay_id == tid)
            nm = _speaker_name(ws.project, nref)
            _vo.build_speaker_lower_third(
                nref,
                nm,
                start_sec=cur.start_sec,
                template=tpl,
                duration_sec=cur.duration_sec,
                overlay_id=tid,
                row=cur.row,
            )
    elif u.ref is not None or u.media_path is not None:
        new_src = _resolve_media(ws.project, ws.path.parent, target.kind, nref, u.media_path)
    if nref == target.ref:
        return eng, new_src
    nm = _speaker_name(ws.project, nref)
    out = [
        ov
        if ov.overlay_id != tid
        else replace(
            ov,
            content=replace(ov.content, speaker_id=nref, display_name=nm)
            if isinstance(ov.content, _vo.LowerThirdContent)
            else replace(ov.content, asset_id=nref),
        )
        for ov in eng
    ]
    return tuple(out), new_src


def update_project_overlay(
    ws: ProjectWorkspace, *, overlay_id: str, update: OverlayUpdateSpec
) -> OverlayMutationResult:
    """Update timing, row, ref/media, or framing of an existing overlay atomically."""
    _require_video(ws.project)
    if not isinstance(update, OverlayUpdateSpec):
        raise _err("update must be an OverlayUpdateSpec.")
    u = update
    if not isinstance(u.clear_framing, bool) or not isinstance(u.phone_single_row, bool):
        raise _err("clear_framing and phone_single_row must be bools.")
    if u.clear_framing and u.framing is not None:
        raise _err("Cannot set both clear_framing and framing.")
    if u.move_to_sec is not None and (u.start_sec is not None or u.end_sec is not None):
        raise _err("Cannot combine move_to_sec with start_sec or end_sec.")
    touched = (u.start_sec, u.end_sec, u.move_to_sec, u.z, u.ref, u.media_path, u.framing)
    if not any(v is not None for v in touched) and not (u.clear_framing or u.phone_single_row):
        raise _err("OverlayUpdateSpec must specify at least one change.")
    oid, cur_ovs = _safe_id(overlay_id, "overlay_id"), ws.project.timeline.program.overlays
    target = next((o for o in cur_ovs if o.id == oid), None)
    if target is None:
        raise _err(f"Overlay {oid!r} is absent from this project.", "overlay_absent")
    tpl, asp = _tpl_aspect(u.template, u.aspect)
    eng, new_src = _apply_timing_and_ref(ws, target, u, tpl)
    dig = _vo.overlays_digest(eng, tpl, asp, u.width, u.height)
    fr: dict[str, Mapping[Aspect, FrameBox]] = {x.id: x.framing for x in cur_ovs if x.framing}
    if u.clear_framing:
        fr.pop(oid, None)
    elif u.framing is not None:
        fr[oid] = _merge_framing(target.framing, u.framing)
    return _commit_mutation(ws, "update", oid, eng, fr, (dig, new_src))


def remove_project_overlay(
    ws: ProjectWorkspace, *, overlay_id: str, template: BrandTemplate | None = None
) -> OverlayMutationResult:
    """Remove an overlay from ``program.overlays`` atomically via ``remove_overlay``."""
    _require_video(ws.project)
    tpl, _ = _tpl_aspect(template, "16:9")
    oid, cur_ovs = _safe_id(overlay_id, "overlay_id"), ws.project.timeline.program.overlays
    if not any(o.id == oid for o in cur_ovs):
        raise _err(f"Overlay {oid!r} is absent from this project.", "overlay_absent")
    rem = _vo.remove_overlay(_to_engine(ws.project, cur_ovs), oid)
    dig = _vo.overlays_digest(rem, tpl, "16:9", 1920, 1080)
    fr: dict[str, Mapping[Aspect, FrameBox]] = {
        x.id: x.framing for x in cur_ovs if x.framing and x.id != oid
    }
    return _commit_mutation(ws, "remove", oid, rem, fr, (dig, None))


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
    if o.display_names is not None and not isinstance(o.display_names, Mapping):
        raise _err("display_names must be a mapping or None.")
    if o.subtitles is not None and not isinstance(o.subtitles, Mapping):
        raise _err("subtitles must be a mapping or None.")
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


def ripple_project_overlays(
    ws: ProjectWorkspace,
    *,
    edits: Sequence[_vo.TimelineEdit],
    coordinate_space: _vo.RippleCoordSpace = "sequential",
    min_duration_sec: float = _vo.DEFAULT_MIN_OVERLAY_DURATION_SEC,
    template: BrandTemplate | None = None,
) -> OverlayRippleResult:
    """Ripple ``program.overlays`` across audio timeline cuts/inserts atomically."""
    _require_video(ws.project)
    tpl, _ = _tpl_aspect(template, "16:9")
    if isinstance(edits, str | bytes | bytearray) or not isinstance(edits, Sequence):
        raise _err("edits must be a sequence of TimelineCut or TimelineInsert.")
    if any(not isinstance(ed, TimelineCut | TimelineInsert) for ed in edits):
        raise _err("edits entries must be TimelineCut or TimelineInsert instances.")
    cur_ovs = ws.project.timeline.program.overlays
    rip = _vo.ripple_overlays(
        _to_engine(ws.project, cur_ovs),
        edits,
        min_duration_sec=min_duration_sec,
        coordinate_space=coordinate_space,
    )
    dig = _vo.overlays_digest(rip.overlays, tpl, "16:9", 1920, 1080)
    fr: dict[str, Mapping[Aspect, FrameBox]] = {x.id: x.framing for x in cur_ovs if x.framing}
    lbl = ("ripple video overlays", "rippled video overlays", "ripple_project_overlays")
    views = _persist(ws, _to_models(rip.overlays, fr), lbl)
    return OverlayRippleResult(
        coordinate_space, len(edits), rip.removed_ids, len(views), views, dig
    )
