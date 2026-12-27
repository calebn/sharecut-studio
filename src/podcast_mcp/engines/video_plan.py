from __future__ import annotations

import hashlib
import json
import math
from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from itertools import accumulate
from typing import Any, Literal

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.video_captions import CaptionCue
from podcast_mcp.engines.video_export_presets import get_export_preset
from podcast_mcp.engines.video_plan_layers import (
    Layout,
    Rect,
    framing_for,
    layout_for,
    picture_place,
    slot_rects,
)
from podcast_mcp.engines.video_plan_pieces import (
    SOURCE_CHUNK_SEC,
    TICK_HZ,
    Frame,
    Slate,
    Tick,
    TimePiece,
    seam_frame,
    time_pieces,
    to_tick,
)
from podcast_mcp.models import EpisodeProject, SourceRecording
from podcast_mcp.models.video import Aspect, Overlay, OverlayKind, ProgramOutput, VideoStreamInfo
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.contracts import load_contract

_CONTRACT = load_contract("video-plan.json")
PLAN_FORMAT: str = _CONTRACT["constants"]["plan_format"]
PLAN_SEMANTICS_REV: int = _CONTRACT["constants"]["plan_semantics_rev"]
_CHUNK_TICKS = SOURCE_CHUNK_SEC * TICK_HZ
_WINDOW_SLACK = 1e-3
_ASPECT_SIDES: dict[Aspect, tuple[int, int]] = {"16:9": (16, 9), "9:16": (9, 16), "1:1": (1, 1)}


@dataclass(frozen=True)
class MediaRef:
    key: str
    #: With square pixels, before its rotation.
    w: int
    h: int
    fps: Fraction
    vfr: bool
    rotation: int


@dataclass(frozen=True)
class PictureLayer:
    media: int
    chunk: int
    s_in: Tick
    step: Fraction
    crop: Rect
    dest: Rect
    z: int


@dataclass(frozen=True)
class SlateLayer:
    slate: Literal["no_camera"]
    dest: Rect
    z: int


Layer = PictureLayer | SlateLayer


@dataclass(frozen=True)
class CaptionRow:
    rel: tuple[Tick, Tick]
    lines: tuple[str, ...]


@dataclass(frozen=True)
class OverlayRow:
    rel: tuple[Tick, Tick]
    kind: OverlayKind
    content: str
    dest: Rect
    z: int


@dataclass(frozen=True)
class Piece:
    f0: Frame
    take: int
    t_in: Tick
    t_out: Tick
    frames: int
    layout: Layout
    layers: tuple[Layer, ...]
    captions: tuple[CaptionRow, ...]
    overlays: tuple[OverlayRow, ...]
    key: str


@dataclass(frozen=True)
class RenderPlan:
    output_id: str
    aspect: Aspect
    out_w: int
    out_h: int
    fps: Fraction
    frames: int
    media: tuple[MediaRef, ...]
    pieces: tuple[Piece, ...]
    caption_style: str | None
    plan_hash: str


def _digest(document: Mapping[str, Any]) -> str:
    text = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def _ratio(value: Fraction) -> list[int]:
    return [value.numerator, value.denominator]


def _output(project: EpisodeProject, output_id: str) -> ProgramOutput:
    found = next((o for o in project.timeline.program.outputs if o.id == output_id), None)
    if found is None:
        raise CodedValueError(f"no Program output {output_id!r}", code="output_not_found")
    return found


def _video_sources(project: EpisodeProject) -> dict[str, SourceRecording]:
    found: dict[str, SourceRecording] = {}
    for camera in project.timeline.cameras:
        for media in camera.media:
            source = project.source_by_id(media.source_id)
            if source is not None and source.video is not None:
                found[media.id] = source
    return found


def _dominant_stream(
    project: EpisodeProject, sources: Mapping[str, SourceRecording]
) -> VideoStreamInfo:
    held = {c.id: 0.0 for c in project.timeline.cameras}
    for shot in project.timeline.program.shots:
        held[shot.cam] = held.get(shot.cam, 0.0) + shot.end - shot.start
    for camera in sorted(project.timeline.cameras, key=lambda c: -held[c.id]):
        for media in camera.media:
            if media.id in sources:
                stream = sources[media.id].video
                assert stream is not None
                return stream
    raise CodedValueError("no camera has a video file to plan from", code="plan_no_video")


def _size(output: ProgramOutput, stream: VideoStreamInfo) -> tuple[int, int]:
    if output.preset is not None:
        preset = get_export_preset(output.preset)
        if preset.aspect != output.aspect:
            raise CodedValueError(
                f"preset {preset.id} is {preset.aspect}, the output is {output.aspect}",
                code="plan_preset_aspect_mismatch",
            )
        return preset.width, preset.height
    short = 2160 if min(stream.shown_size) >= 2160 else 1080
    a, b = _ASPECT_SIDES[output.aspect]
    long = short * max(a, b) // min(a, b)
    return (long, short) if a >= b else (short, long)


def _media_key(source: SourceRecording) -> str:
    storage = source.storage
    # First the one that every camera file has: a bucket copy adds a sha256 later.
    if storage is not None and storage.quick_fp:
        return f"qfp:{storage.quick_fp}"
    if storage is not None and storage.sha256:
        return f"sha256:{storage.sha256}"
    return f"src:{source.id}"


def _layer_key(layer: Layer, media: Sequence[MediaRef]) -> dict[str, Any]:
    if isinstance(layer, SlateLayer):
        return _layer_doc(layer)
    return {
        "media": media[layer.media].key,
        "chunk": layer.chunk,
        "in": layer.s_in - layer.chunk * _CHUNK_TICKS,
        "step": _ratio(layer.step),
        "crop": list(layer.crop),
        "dest": list(layer.dest),
        "z": layer.z,
    }


def _layer_doc(layer: Layer) -> dict[str, Any]:
    if isinstance(layer, SlateLayer):
        return {"slate": layer.slate, "dest": list(layer.dest), "z": layer.z}
    return {
        "media": layer.media,
        "chunk": layer.chunk,
        "s_in": layer.s_in,
        "step": _ratio(layer.step),
        "crop": list(layer.crop),
        "dest": list(layer.dest),
        "z": layer.z,
    }


def _caption_doc(row: CaptionRow) -> dict[str, Any]:
    return {"rel": list(row.rel), "lines": list(row.lines)}


def _overlay_look(overlay: Overlay) -> str:
    """What an overlay shows besides its media or speaker, or nothing for a plain one."""
    look = (overlay.source_start, overlay.name, overlay.subtitle, overlay.align)
    return "" if look == (0.0, None, None, "left") else f"\0{json.dumps(look)}"


def _overlay_doc(row: OverlayRow) -> dict[str, Any]:
    return {
        "rel": list(row.rel),
        "kind": row.kind,
        "content": row.content,
        "dest": list(row.dest),
        "z": row.z,
    }


def _clip(lo: float, hi: float, start_sec: float, limit: int) -> tuple[Tick, Tick] | None:
    start, end = to_tick(lo - start_sec), to_tick(hi - start_sec)
    if end <= 0 or start >= limit:
        return None
    return Tick(max(start, 0)), Tick(min(end, limit))


class _Window:
    def __init__(self, spans: Sequence[tuple[float, float]]) -> None:
        self.order = sorted(range(len(spans)), key=lambda i: spans[i][0])
        self.starts = [spans[i][0] for i in self.order]
        self.reach = list(accumulate((spans[i][1] for i in self.order), max))

    def near(self, lo: float, hi: float) -> list[int]:
        first = bisect_right(self.reach, lo - _WINDOW_SLACK)
        last = bisect_left(self.starts, hi + _WINDOW_SLACK)
        return sorted(self.order[first:last])


class _Builder:
    def __init__(
        self,
        project: EpisodeProject,
        output: ProgramOutput,
        size: tuple[int, int],
        fps: Fraction,
        cues: Sequence[CaptionCue],
        overlay_content: Mapping[str, str],
    ) -> None:
        self.output = output
        self.size = size
        self.fps = fps
        self.cameras = {c.id: c for c in project.timeline.cameras}
        self.sources = _video_sources(project)
        self.media: list[MediaRef] = []
        self.media_index: dict[str, int] = {}
        self.cues = [(c.start_sec, c.end_sec, c) for c in cues]
        full = Rect(0, 0, *size)
        self.overlays = [
            (o.start, o.end, o, overlay_content.get(o.ref, o.ref) + _overlay_look(o), full)
            for o in project.timeline.program.overlays
        ]
        self.cue_window = _Window([(lo, hi) for lo, hi, _ in self.cues])
        self.overlay_window = _Window([(lo, hi) for lo, hi, *_ in self.overlays])

    def _media(self, media_id: str) -> int:
        if media_id not in self.media_index:
            source = self.sources[media_id]
            stream = source.video
            assert stream is not None
            self.media_index[media_id] = len(self.media)
            self.media.append(
                MediaRef(
                    _media_key(source),
                    *stream.model_copy(update={"rotation": 0}).shown_size,
                    Fraction(stream.fps_num, stream.fps_den),
                    stream.vfr,
                    stream.rotation,
                )
            )
        return self.media_index[media_id]

    def layers(self, piece: TimePiece) -> tuple[Layout, tuple[Layer, ...]]:
        layout = layout_for(len(piece.sources))
        out: list[Layer] = []
        for z, (src, dest) in enumerate(
            zip(piece.sources, slot_rects(layout, *self.size), strict=True)
        ):
            if isinstance(src, Slate):
                out.append(SlateLayer("no_camera", dest, z))
                continue
            stream = self.sources[src.media_id].video
            assert stream is not None
            box = framing_for(
                self.output.aspect, self.cameras[src.camera_id], piece.shot, self.output
            )
            crop, place = picture_place(stream, dest, box)
            out.append(
                PictureLayer(
                    self._media(src.media_id),
                    src.s_in // _CHUNK_TICKS,
                    src.s_in,
                    src.step,
                    crop,
                    place,
                    z,
                )
            )
        return layout, tuple(out)

    def piece(self, piece: TimePiece, style: str | None) -> Piece:
        layout, layers = self.layers(piece)
        limit = math.ceil(piece.frames * TICK_HZ / self.fps)
        lo, hi = piece.start, piece.start + limit / TICK_HZ
        captions = tuple(
            CaptionRow(rel, tuple(line.text for line in cue.lines))
            for i in self.cue_window.near(lo, hi)
            for a, b, cue in (self.cues[i],)
            if (rel := _clip(a, b, piece.start, limit)) is not None
        )
        overlays = tuple(
            OverlayRow(rel, o.kind, content, dest, o.z)
            for i in self.overlay_window.near(lo, hi)
            for a, b, o, content, dest in (self.overlays[i],)
            if (rel := _clip(a, b, piece.start, limit)) is not None
        )
        key_doc: dict[str, Any] = {
            "rev": PLAN_SEMANTICS_REV,
            "fps": _ratio(self.fps),
            "out": list(self.size),
            "frames": piece.frames,
            "layout": layout,
            "layers": [_layer_key(layer, self.media) for layer in layers],
            "captions": [_caption_doc(row) for row in captions],
            "overlays": [_overlay_doc(row) for row in overlays],
        }
        if captions and style is not None:
            key_doc["caption_style"] = style
        return Piece(
            piece.f0,
            piece.take,
            piece.t_in,
            piece.t_out,
            piece.frames,
            layout,
            layers,
            captions,
            overlays,
            _digest(key_doc),
        )


def plan_document(plan: RenderPlan) -> dict[str, Any]:
    document: dict[str, Any] = {
        "format": PLAN_FORMAT,
        "rev": PLAN_SEMANTICS_REV,
        "tick_hz": TICK_HZ,
        "aspect": plan.aspect,
        "out": [plan.out_w, plan.out_h],
        "fps": _ratio(plan.fps),
        "frames": plan.frames,
        "media": [
            {
                "key": m.key,
                "w": m.w,
                "h": m.h,
                "fps": _ratio(m.fps),
                "vfr": int(m.vfr),
                "rotation": m.rotation,
            }
            for m in plan.media
        ],
        "pieces": [
            {
                "f0": p.f0,
                "take": p.take,
                "t_in": p.t_in,
                "t_out": p.t_out,
                "frames": p.frames,
                "layout": p.layout,
                "layers": [_layer_doc(layer) for layer in p.layers],
                "captions": [_caption_doc(row) for row in p.captions],
                "overlays": [_overlay_doc(row) for row in p.overlays],
                "key": p.key,
            }
            for p in plan.pieces
        ],
    }
    if plan.caption_style is not None:
        document["caption_style"] = plan.caption_style
    if plan.plan_hash:
        document["plan_hash"] = plan.plan_hash
    return document


def build_render_plan(
    project: EpisodeProject,
    output_id: str,
    *,
    caption_cues: Sequence[CaptionCue] = (),
    caption_style: str | None = None,
    overlay_content: Mapping[str, str] | None = None,
) -> RenderPlan:
    output = _output(project, output_id)
    sources = _video_sources(project)
    stream = _dominant_stream(project, sources)
    fps = Fraction(output.fps_num, output.fps_den)
    size = _size(output, stream)
    end = to_tick(timeline_duration_sec(project))
    frames = seam_frame(end, fps)
    builder = _Builder(project, output, size, fps, caption_cues, overlay_content or {})
    shots = sorted(project.timeline.program.shots, key=lambda s: s.start)
    timeline = SessionTimeline(project, frozen=True)
    pieces = tuple(
        builder.piece(p, caption_style) for p in time_pieces(timeline, shots, fps, end, frames)
    )
    plan = RenderPlan(
        output_id,
        output.aspect,
        size[0],
        size[1],
        fps,
        frames,
        tuple(builder.media),
        pieces,
        caption_style,
        "",
    )
    return replace(plan, plan_hash=_digest(plan_document(plan)))


def sample_at(plan: RenderPlan, frame: int) -> dict[str, Any]:
    if not 0 <= frame < plan.frames:
        raise CodedValueError(
            f"frame {frame} is outside the plan's {plan.frames} frames",
            code="plan_frame_out_of_range",
        )
    piece = plan.pieces[bisect_right([p.f0 for p in plan.pieces], frame) - 1]
    j = frame - piece.f0
    local = Fraction(j * TICK_HZ) / plan.fps
    layers: list[dict[str, Any]] = []
    for layer in piece.layers:
        if isinstance(layer, SlateLayer):
            layers.append(_layer_doc(layer))
            continue
        layers.append(
            {
                "mediaKey": plan.media[layer.media].key,
                "sourceTick": layer.s_in + math.floor(j * layer.step),
                "crop": list(layer.crop),
                "dest": list(layer.dest),
                "z": layer.z,
            }
        )
    return {
        "layers": layers,
        "captions": [list(r.lines) for r in piece.captions if r.rel[0] <= local < r.rel[1]],
        "overlays": [
            {"kind": r.kind, "content": r.content, "dest": list(r.dest), "z": r.z}
            for r in piece.overlays
            if r.rel[0] <= local < r.rel[1]
        ],
    }
