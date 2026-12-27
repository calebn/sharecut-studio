"""Whether a crop that took a while to work out still replaces the one it was worked out over."""

from __future__ import annotations

from podcast_mcp.models.video import FrameBox
from podcast_mcp.util.coded_error import CodedValueError

#: The app shows and sends a crop rounded, its center to 3 places and its zoom to 2, up to 4.
_CENTER_OFF = 0.0006
_ZOOM_OFF = 0.006
_MAX_SHOWN_ZOOM = 4.0


def _same_crop(a: FrameBox, b: FrameBox) -> bool:
    if a.whole or b.whole:
        return a.whole == b.whole
    zooms = min(a.zoom, _MAX_SHOWN_ZOOM), min(b.zoom, _MAX_SHOWN_ZOOM)
    return (
        abs(a.cx - b.cx) <= _CENTER_OFF
        and abs(a.cy - b.cy) <= _CENTER_OFF
        and abs(zooms[0] - zooms[1]) <= _ZOOM_OFF
    )


def keep_newer_crop(shown: FrameBox | None, instead_of: FrameBox | None) -> None:
    """Refuse a crop that was worked out over *instead_of* when another one shows by now."""
    if instead_of is None:
        return
    if not _same_crop(shown or FrameBox(aspect=instead_of.aspect), instead_of):
        raise CodedValueError(
            "The crop was changed after this one was worked out, so the newer one stays.",
            code="crop_changed",
        )
