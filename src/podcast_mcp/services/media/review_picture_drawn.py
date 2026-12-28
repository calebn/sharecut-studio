"""The pictures that a review link lays over its cameras (#6044)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.video_plan_layers import Rect
from podcast_mcp.services.media.review_picture_kept import kept_picture
from podcast_mcp.services.media.review_picture_over import (
    PictureLayer,
    PictureOver,
    cue_key,
    file_now,
)
from podcast_mcp.services.media.review_picture_plan import PicturePlan, clip_played_at
from podcast_mcp.services.media.see_through_clip import CLIP_SIZES, draw_see_through_clip
from podcast_mcp.services.media.shown_frame import draw_tiles, preview_tile, whole_previews
from podcast_mcp.services.media.video_caption_pictures import (
    ProgramCaptionCue,
    draw_caption_picture,
)
from podcast_mcp.services.media.video_overlay_pictures import draw_overlay_picture
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp


@dataclass(frozen=True, slots=True)
class DrawnPicture:
    data: bytes
    media_type: str


def draw_layer_picture(
    plan: PicturePlan, over: PictureOver, root: Path, key: str, into_sec: float
) -> DrawnPicture:
    """The overlay *key* as an export lays it over the show, b-roll *into_sec* into it."""
    layer = next((layer for layer in over.layers(plan.shape) if layer.key == key), None)
    if layer is None:
        raise _nothing_here()
    if layer.see_through:
        return DrawnPicture(draw_see_through_clip(plan, over, layer, root, into_sec), "image/png")
    if layer.overlay.kind == "broll":
        return _draw_clip(plan, layer, root, into_sec)

    def draw() -> bytes:
        overlay = layer.overlay
        if overlay.kind == "still":
            source = over.scene.source_by_id(overlay.ref)
            if source is None or file_now(root, source) != over.stills[overlay.ref]:
                raise _nothing_here()
        return draw_overlay_picture(over.scene, root, overlay.id, plan.shape)

    return DrawnPicture(kept_picture(plan, root, [layer.key, layer.look], draw), "image/png")


def _draw_clip(plan: PicturePlan, layer: PictureLayer, root: Path, into_sec: float) -> DrawnPicture:
    """A frame of b-roll from its previews, which are quick to read while the show plays here."""
    moment = clip_played_at(plan, layer, into_sec)
    if moment is None:
        raise _nothing_here()
    width, height = CLIP_SIZES[plan.shape]
    whole = Rect(0, 0, width, height)
    tile = preview_tile(whole_previews(root), moment, whole, ("proxy_540p", "proxy_360p"))
    if tile is None:
        raise _nothing_here()
    preview = tile.clip_path
    made = [*preview.parts[-4:], *file_stamp(preview).content]
    what = [layer.look, *made, round(tile.at_sec, 3)]
    return DrawnPicture(
        kept_picture(plan, root, what, lambda: draw_tiles([tile], width, height)), "image/jpeg"
    )


def draw_cue_picture(
    plan: PicturePlan, over: PictureOver, cues: Sequence[ProgramCaptionCue], root: Path, key: str
) -> DrawnPicture:
    """The caption *key*, one of *cues*."""
    cue = next((cue for cue in cues if cue_key(cue) == key), None)
    if cue is None:
        raise _nothing_here()
    data = kept_picture(
        plan,
        root,
        [key, over.caption_look(), plan.shape],
        lambda: draw_caption_picture(over.scene, plan.shape, cue.lines, margin_v=cue.margin_v),
    )
    return DrawnPicture(data, "image/png")


def _nothing_here() -> CodedValueError:
    return CodedValueError("There is no picture here.", code="not_found")
