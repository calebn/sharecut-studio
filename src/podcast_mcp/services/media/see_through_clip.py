"""B-roll that lets the show through, as a review link has it (#6044)."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from podcast_mcp.services.media.review_picture_kept import kept_picture
from podcast_mcp.services.media.review_picture_over import PictureLayer, PictureOver, file_now
from podcast_mcp.services.media.review_picture_plan import PicturePlan, clip_played_at
from podcast_mcp.services.media.video_overlay_pictures import draw_overlay_picture
from podcast_mcp.services.media.video_review_picture import ReviewPictureAspectRatio
from podcast_mcp.util.coded_error import CodedValueError

#: B-roll is as sharp as the larger preview, which is more than the player of a link shows.
CLIP_SIZES: Mapping[ReviewPictureAspectRatio, tuple[int, int]] = {
    "16:9": (960, 540),
    "9:16": (540, 960),
}


def draw_see_through_clip(
    plan: PicturePlan, over: PictureOver, layer: PictureLayer, root: Path, into_sec: float
) -> bytes:
    """A PNG of the b-roll *layer* at *into_sec* into it, as an export lays it over the show.

    It is read from the original, since a preview can't be seen through.
    """
    moment = clip_played_at(plan, layer, into_sec)
    if moment is None:
        raise _nothing_here()
    overlay, at_sec = layer.overlay, moment.file_sec - layer.overlay.source_start

    def draw() -> bytes:
        source = over.scene.source_by_id(overlay.ref)
        clip = layer.clip
        if source is None or clip is None or file_now(root, source) != clip.quick_fp:
            raise _nothing_here()
        size = CLIP_SIZES[plan.shape]
        return draw_overlay_picture(
            over.scene, root, overlay.id, plan.shape, at_sec=at_sec, size=size
        )

    return kept_picture(plan, root, [layer.look, "see-through", round(moment.file_sec, 3)], draw)


def _nothing_here() -> CodedValueError:
    return CodedValueError("There is no picture here.", code="not_found")
