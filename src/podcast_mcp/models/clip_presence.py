"""Clip serialization helpers omitting default fields to keep project files compact."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import SerializerFunctionWrapHandler

if TYPE_CHECKING:
    from podcast_mcp.models.timeline import Clip, FadeCurve


def serialize_clip_presence(
    clip: Clip, handler: SerializerFunctionWrapHandler, linear_curve: FadeCurve
) -> dict[str, Any]:
    """Serialize a ``Clip``, omitting optional or default-valued fields."""
    data: dict[str, Any] = handler(clip)
    if clip.bleed_restore is None and "bleed_restore" not in clip.__pydantic_fields_set__:
        data.pop("bleed_restore", None)
    if clip.auto_reduction:
        data.pop("auto_reduction", None)
    if clip.gain_db == 0.0:
        data.pop("gain_db", None)
    if clip.fade_in_curve is linear_curve:
        data.pop("fade_in_curve", None)
    if clip.fade_out_curve is linear_curve:
        data.pop("fade_out_curve", None)
    if clip.timing is None:
        data.pop("timing", None)
    if clip.segment_ref is None:
        data.pop("segment_ref", None)
    return data
