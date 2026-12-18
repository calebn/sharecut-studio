from __future__ import annotations

import math
from bisect import bisect_left
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from itertools import pairwise
from typing import NewType

from podcast_mcp.engines.camera_frame import CameraSpan, HoleSpan, PictureSpan, hold_short_pieces
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Shot
from podcast_mcp.util.contracts import load_contract

_CONSTANTS = load_contract("video-plan.json")["constants"]
TICK_HZ: int = _CONSTANTS["tick_hz"]
SOURCE_CHUNK_SEC: int = _CONSTANTS["source_chunk_sec"]

Tick = NewType("Tick", int)
Frame = NewType("Frame", int)
_SAME = 1e-9


@dataclass(frozen=True)
class Source:
    camera_id: str
    media_id: str
    s_in: Tick
    step: Fraction


@dataclass(frozen=True)
class Slate:
    camera_id: str | None


@dataclass(frozen=True)
class TimePiece:
    start: float
    t_in: Tick
    t_out: Tick
    f0: Frame
    take: int
    frames: int
    shot: Shot | None
    sources: tuple[Source | Slate, ...]


def to_tick(seconds: float) -> Tick:
    return Tick(round(Fraction(seconds) * TICK_HZ))


def frame_round(t: Tick, fps: Fraction) -> Frame:
    return Frame(math.floor(t * fps / TICK_HZ + Fraction(1, 2)))


def _chunk_edges(span: CameraSpan) -> list[float]:
    if span.scale <= 0.0:
        return []
    lo = span.pts_at(span.timeline_start)
    hi = span.pts_at(span.timeline_end)
    first = math.floor(lo / SOURCE_CHUNK_SEC) + 1
    last = math.ceil(hi / SOURCE_CHUNK_SEC)
    return [span.timeline_at(k * SOURCE_CHUNK_SEC) for k in range(first, last)]


def _rolling(lane: Sequence[CameraSpan | HoleSpan]) -> list[CameraSpan | HoleSpan]:
    out: list[CameraSpan | HoleSpan] = []
    for span in lane:
        last = out[-1] if out else None
        if (
            isinstance(last, CameraSpan)
            and isinstance(span, CameraSpan)
            and span.seam_at is None
            and last.media_id == span.media_id
            and abs(last.scale - span.scale) <= _SAME
            and abs(last.pts_at(span.timeline_start) - span.pts_start) <= _SAME
        ):
            out[-1] = replace(last, timeline_end=span.timeline_end)
        else:
            out.append(span)
    return out


def _edges(lanes: Iterable[Sequence[CameraSpan | HoleSpan]]) -> tuple[set[float], set[float]]:
    spans: set[float] = set()
    chunks: set[float] = set()
    for lane in lanes:
        for span in lane:
            spans.update((span.timeline_start, span.timeline_end))
            if isinstance(span, CameraSpan):
                chunks.update(_chunk_edges(span))
    return spans, chunks


def _source(
    lane: Sequence[CameraSpan | HoleSpan], camera_id: str, lo: float, mid: float, fps: Fraction
) -> Source | Slate:
    span = next(s for s in lane if s.timeline_start <= mid < s.timeline_end)
    if isinstance(span, HoleSpan):
        return Slate(camera_id)
    step = Fraction(span.scale).limit_denominator(10**6) * TICK_HZ / fps
    return Source(camera_id, span.media_id, to_tick(span.pts_at(lo)), step)


def _shot_at(shots: Sequence[Shot], t: float) -> Shot | None:
    return next((s for s in shots if s.start <= t < s.end), None)


def _clear_of(sorted_points: Sequence[float], t: float, gap: float) -> bool:
    i = bisect_left(sorted_points, t)
    return all(abs(t - p) >= gap for p in sorted_points[max(i - 1, 0) : i + 1])


def _picture_pieces(
    timeline: SessionTimeline, pic: PictureSpan, shots: Sequence[Shot], fps: Fraction
) -> list[tuple[float, float, Shot | None, tuple[Source | Slate, ...]]]:
    cameras = [] if pic.camera_id is None else [pic.camera_id, *pic.also]
    lanes = [
        _rolling(
            hold_short_pieces(
                timeline.camera_spans(cam, pic.start, pic.end), *fps.as_integer_ratio()
            )
        )
        for cam in cameras
    ]
    spans, chunks = _edges(lanes)
    points = {pic.start, pic.end, *spans, *(p for s in shots for p in (s.start, s.end))}
    fixed = sorted(points)
    points.update(c for c in chunks if _clear_of(fixed, c, float(1 / fps)))
    inside = sorted(p for p in points if pic.start <= p <= pic.end)
    out = []
    for lo, hi in pairwise(inside):
        mid = (lo + hi) / 2.0
        sources = tuple(
            _source(lane, cam, lo, mid, fps) for lane, cam in zip(lanes, cameras, strict=True)
        )
        out.append((lo, hi, _shot_at(shots, mid), sources or (Slate(None),)))
    return out


def time_pieces(
    timeline: SessionTimeline, shots: Sequence[Shot], fps: Fraction, end: Tick, frames: int
) -> list[TimePiece]:
    pieces: list[TimePiece] = []
    for pic in timeline.picture_spans(0.0, end / TICK_HZ):
        for lo, hi, shot, sources in _picture_pieces(timeline, pic, shots, fps):
            t_in, t_out = to_tick(lo), to_tick(hi)
            last = t_out >= end
            f0 = frame_round(t_in, fps)
            f1 = frames if last else frame_round(t_out, fps)
            if f1 <= f0:
                continue
            nominal = math.ceil(to_tick(hi - lo) * fps / TICK_HZ)
            pieces.append(TimePiece(lo, t_in, t_out, f0, f1 - f0, nominal + 1, shot, sources))
    return pieces
