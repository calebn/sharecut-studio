"""The pictures that a review link lays over its cameras, each drawn once for everybody (#6044).

They are kept in the preview cache beside a file that the link shows. So they stay for as long as
that file does, which is while a link needs it, and go when it is cleared.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from weakref import WeakValueDictionary

from podcast_mcp.engines.video_cache import ensure_cache_entry, resolve_cache_bucket_path
from podcast_mcp.engines.video_plan_layers import Rect
from podcast_mcp.services.media.review_picture_over import (
    PictureLayer,
    PictureOver,
    cue_key,
    file_now,
)
from podcast_mcp.services.media.review_picture_plan import PicturePlan, clip_played_at
from podcast_mcp.services.media.shown_frame import draw_tiles, preview_tile, whole_previews
from podcast_mcp.services.media.video_caption_pictures import (
    ProgramCaptionCue,
    draw_caption_picture,
)
from podcast_mcp.services.media.video_overlay_pictures import draw_overlay_picture
from podcast_mcp.services.media.video_proxies import VideoProxyService
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import short_digest

log = logging.getLogger(__name__)

#: Another one when the same show is drawn in another way, so that no older picture is served.
_DRAWN_REV = 1
#: B-roll is as sharp as the larger preview, which is more than the player of a link shows.
_CLIP_SIZES = {"16:9": (960, 540), "9:16": (540, 960)}
_KEPT_BYTES = 200 * 1024 * 1024
_FOLDER = "over"

_TURNS: WeakValueDictionary[str, threading.Lock] = WeakValueDictionary()
_TURNS_GUARD = threading.Lock()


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
    if layer.overlay.kind == "broll":
        return _draw_clip(plan, layer, root, into_sec)

    def draw() -> bytes:
        overlay = layer.overlay
        if overlay.kind == "still":
            source = over.scene.source_by_id(overlay.ref)
            if source is None or file_now(root, source) != over.stills[overlay.ref]:
                raise _nothing_here()
        return draw_overlay_picture(over.scene, root, overlay.id, plan.shape)

    return DrawnPicture(_once(plan, root, [layer.key, layer.look], draw), "image/png")


def _draw_clip(plan: PicturePlan, layer: PictureLayer, root: Path, into_sec: float) -> DrawnPicture:
    """A frame of b-roll from its previews, which are quick to read while the show plays here."""
    moment = clip_played_at(plan, layer, into_sec)
    if moment is None:
        raise _nothing_here()
    width, height = _CLIP_SIZES[plan.shape]
    whole = Rect(0, 0, width, height)
    tile = preview_tile(whole_previews(root), moment, whole, ("proxy_540p", "proxy_360p"))
    if tile is None:
        raise _nothing_here()
    preview = tile.clip_path
    made = [*preview.parts[-4:], *file_stamp(preview).content]
    what = [layer.look, *made, round(tile.at_sec, 3)]
    return DrawnPicture(
        _once(plan, root, what, lambda: draw_tiles([tile], width, height)), "image/jpeg"
    )


def draw_cue_picture(
    plan: PicturePlan, over: PictureOver, cues: Sequence[ProgramCaptionCue], root: Path, key: str
) -> DrawnPicture:
    """The caption *key*, one of *cues*."""
    cue = next((cue for cue in cues if cue_key(cue) == key), None)
    if cue is None:
        raise _nothing_here()
    data = _once(
        plan,
        root,
        [key, over.caption_look(), plan.shape],
        lambda: draw_caption_picture(over.scene, plan.shape, cue.lines, margin_v=cue.margin_v),
    )
    return DrawnPicture(data, "image/png")


def _once(
    plan: PicturePlan, root: Path, what: Sequence[object], draw: Callable[[], bytes]
) -> bytes:
    """What *draw* makes of *what*. Those who ask for the same at the same time wait for it."""
    kept = _kept_at(plan, root, short_digest(json.dumps([_DRAWN_REV, *what]), 32))
    if kept is None:
        return draw()
    with _TURNS_GUARD:
        turn = _TURNS.setdefault(str(kept), threading.Lock())
    with turn:
        with suppress(OSError):
            data = kept.read_bytes()
            os.utime(kept)  # The ones that nobody asks for go first.
            return data
        data = draw()
        try:
            _keep(plan, root, kept, data)
        except (CodedValueError, OSError) as exc:
            log.warning("Could not keep a picture of a review link: %s", exc)
        return data


def _kept_at(plan: PicturePlan, root: Path, name: str) -> Path | None:
    """Where the picture *name* is kept. None for a link that shows no file, so nothing is."""
    loc = VideoProxyService(root).cache_location()
    beside = min(plan.quick_fps(), default=None)
    if beside is None:
        return None
    try:
        folder = resolve_cache_bucket_path(
            loc.cache_root, beside, "stills", workspace_root=loc.workspace_root
        )
    except CodedValueError:
        return None
    kept = folder / _FOLDER / name
    return None if kept.parent.is_symlink() or kept.is_symlink() else kept


def _keep(plan: PicturePlan, root: Path, kept: Path, data: bytes) -> None:
    loc = VideoProxyService(root).cache_location()
    ensure_cache_entry(loc.cache_root, min(plan.quick_fps()), workspace_root=loc.workspace_root)
    atomic_write(kept, lambda out: out.write(data))
    files = []
    for path in kept.parent.iterdir():
        with suppress(OSError):
            stamp = file_stamp(path)
            files.append((stamp.mtime_ns, stamp.size, path))
    too_much = sum(size for _made, size, _path in files) - _KEPT_BYTES
    for _made, size, path in sorted(files):
        if too_much <= 0:
            break
        if path != kept:
            with suppress(OSError):
                path.unlink()
                too_much -= size


def _nothing_here() -> CodedValueError:
    return CodedValueError("There is no picture here.", code="not_found")
