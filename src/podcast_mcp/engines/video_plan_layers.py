from __future__ import annotations

from fractions import Fraction
from typing import Literal, NamedTuple, get_args

from podcast_mcp.engines.video_reframe import NormalizedRect
from podcast_mcp.models import Camera, Shot
from podcast_mcp.models.video import Aspect, FrameBox, ProgramOutput, VideoStreamInfo
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.contracts import load_contract

Layout = Literal["single", "split_2up", "grid_3up", "grid_4up"]
LAYOUTS: tuple[Layout, ...] = get_args(Layout)
_SLOTS: dict[str, dict[str, list[list[int]]]] = load_contract("video-plan.json")["layouts"]


class Rect(NamedTuple):
    x: int
    y: int
    w: int
    h: int


def layout_for(count: int) -> Layout:
    if count > len(LAYOUTS):
        raise CodedValueError(
            f"a shot shows {count} cameras; a plan holds at most {len(LAYOUTS)}",
            code="plan_too_many_layers",
        )
    return LAYOUTS[count - 1]


def slot_rects(layout: Layout, out_w: int, out_h: int) -> tuple[Rect, ...]:
    xs = (0, out_w // 2, out_w)
    ys = (0, out_h // 2, out_h)
    cells = _SLOTS[layout]["portrait" if out_h > out_w else "landscape"]
    return tuple(Rect(xs[x], ys[y], xs[x + w] - xs[x], ys[y + h] - ys[y]) for x, y, w, h in cells)


def framing_for(
    aspect: Aspect, camera: Camera, shot: Shot | None, output: ProgramOutput
) -> FrameBox | None:
    own = shot.framing if shot is not None and shot.cam == camera.id else None
    return (own or {}).get(aspect) or camera.framing_default or output.framing_default


def pixel_crop(stream: VideoStreamInfo, dest: Rect, box: FrameBox | None) -> Rect:
    w, h = (
        (stream.height, stream.width)
        if stream.rotation in (90, 270)
        else (stream.width, stream.height)
    )
    cx, cy, zoom = (0.5, 0.5, 1.0) if box is None else (box.cx, box.cy, box.zoom)
    target = Fraction(dest.w, dest.h)
    source = Fraction(w, h)
    nw = min(Fraction(1), target / source) / Fraction(zoom)
    nh = min(Fraction(1), source / target) / Fraction(zoom)
    x = min(max(Fraction(cx) - nw / 2, Fraction(0)), 1 - nw)
    y = min(max(Fraction(cy) - nh / 2, Fraction(0)), 1 - nh)
    crop = NormalizedRect(float(x), float(y), float(nw), float(nh)).to_pixel_crop(w, h, align=2)
    return Rect(crop.x, crop.y, crop.width, crop.height)
