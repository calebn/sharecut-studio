from __future__ import annotations

from fractions import Fraction
from typing import Literal, NamedTuple, get_args

from typing_extensions import TypedDict

from podcast_mcp.engines.video_reframe import NormalizedRect, fit_inside
from podcast_mcp.models import Camera, Shot
from podcast_mcp.models.video import Aspect, FrameBox, ProgramOutput, VideoStreamInfo, crop_for
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.contracts import load_contract

Layout = Literal[
    "single",
    "split_2up",
    "grid_3up",
    "grid_4up",
    "grid_5up",
    "grid_6up",
    "grid_7up",
    "grid_8up",
    "grid_9up",
]
LAYOUTS: tuple[Layout, ...] = get_args(Layout)
MAX_SHOT_CAMERAS = 9
assert len(LAYOUTS) == MAX_SHOT_CAMERAS, "one layout per camera count"


class LayoutGrid(TypedDict):
    """A layout's cells as ``[x, y, w, h]`` in whole units of a ``units`` = ``[cols, rows]`` grid."""

    units: list[int]
    cells: list[list[int]]


_SLOTS: dict[str, dict[str, LayoutGrid]] = load_contract("video-plan.json")["layouts"]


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


def layout_grid(layout: Layout, *, portrait: bool) -> LayoutGrid:
    """Return the contract grid for ``layout``; a square frame uses the landscape grid."""
    return _SLOTS[layout]["portrait" if portrait else "landscape"]


def slot_rects(layout: Layout, out_w: int, out_h: int) -> tuple[Rect, ...]:
    grid = layout_grid(layout, portrait=out_h > out_w)
    cols, rows = grid["units"]
    xs = [out_w * i // cols for i in range(cols + 1)]
    ys = [out_h * j // rows for j in range(rows + 1)]
    return tuple(
        Rect(xs[x], ys[y], xs[x + w] - xs[x], ys[y + h] - ys[y]) for x, y, w, h in grid["cells"]
    )


def framing_for(
    aspect: Aspect, camera: Camera, shot: Shot | None, output: ProgramOutput
) -> FrameBox | None:
    own = shot.framing if shot is not None and shot.cam == camera.id else None
    return crop_for(own, aspect) or camera.crop_for(aspect) or output.framing_default


def picture_place(stream: VideoStreamInfo, slot: Rect, box: FrameBox | None) -> tuple[Rect, Rect]:
    """The part of a picture that shows, and where it goes in *slot*."""
    if box is None or not box.whole:
        return pixel_crop(stream, slot, box), slot
    w, h = stream.shown_size
    x, y, fit_w, fit_h = fit_inside((w, h), slot.w - slot.w % 2, slot.h - slot.h % 2)
    return Rect(0, 0, w, h), Rect(slot.x + x, slot.y + y, fit_w, fit_h)


def pixel_crop(stream: VideoStreamInfo, dest: Rect, box: FrameBox | None) -> Rect:
    w, h = stream.shown_size
    crop = crop_shown((w, h), (dest.w, dest.h), box).to_pixel_crop(w, h, align=2)
    return Rect(crop.x, crop.y, crop.width, crop.height)


def crop_shown(
    size: tuple[int, int], dest: tuple[int, int], box: FrameBox | None
) -> NormalizedRect:
    """The part of a picture of *size* that fills *dest*."""
    cx, cy, zoom = (0.5, 0.5, 1.0) if box is None else (box.cx, box.cy, box.zoom)
    target = Fraction(*dest)
    source = Fraction(*size)
    nw = min(Fraction(1), target / source) / Fraction(zoom)
    nh = min(Fraction(1), source / target) / Fraction(zoom)
    x = min(max(Fraction(cx) - nw / 2, Fraction(0)), 1 - nw)
    y = min(max(Fraction(cy) - nh / 2, Fraction(0)), 1 - nh)
    return NormalizedRect(float(x), float(y), float(nw), float(nh))
