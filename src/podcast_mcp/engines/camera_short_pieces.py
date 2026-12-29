"""Hold the picture before over a piece of a camera that is too short to see."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from fractions import Fraction

from podcast_mcp.engines.camera_frame import CameraSpan, HoleSpan

MIN_PIECE_FRAMES = 2
_EDGE = 1e-9


def output_frame_time(fps_num: int, fps_den: int, n: int) -> Fraction:
    return Fraction(n * fps_den, fps_num)


def hold_short_pieces(
    spans: Sequence[CameraSpan | HoleSpan],
    fps_num: int,
    fps_den: int = 1,
    min_frames: int = MIN_PIECE_FRAMES,
) -> list[CameraSpan | HoleSpan]:
    floor = float(output_frame_time(fps_num, fps_den, min_frames)) - _EDGE
    out: list[CameraSpan | HoleSpan] = []
    for span in spans:
        previous = out[-1] if out else None
        short = span.timeline_end - span.timeline_start < floor
        if isinstance(span, CameraSpan) and isinstance(previous, CameraSpan) and short:
            last = previous.pts_at(previous.timeline_end)
            span = replace(
                span,
                media_id=previous.media_id,
                pts_start=last,
                scale=0.0,
                how="hold",
                seam_at=None,
            )
        out.append(span)
    return out
