"""Closed ProjectView projection names — no GUI imports."""

from __future__ import annotations

from enum import StrEnum

from podcast_mcp.util.coded_error import CodedValueError

__all__ = ["VIEW_PROJECTION_QUERY_DESCRIPTION", "ViewProjection", "parse_view_projection"]


class ViewProjection(StrEnum):
    """Closed ProjectView projections — HTTP ``?phase=`` and WS slices alias these."""

    FULL = "full"
    SHELL = "shell"
    DETAIL = "detail"
    TRACKS = "tracks"
    COMMENTS = "comments"
    CLIPS = "clips"
    FX = "fx"
    ENVELOPES = "envelopes"
    # Track mix state (fader, mute): tracks plus render_status freshness.
    MIX = "mix"
    # DETAIL plus tracks/render_status freshness for a transcript-audio mutation
    # (ignore/restore, #633): the GUI stem cache key must see it change.
    TRANSCRIPT_AUDIO = "transcript_audio"
    PROGRAM = "program"


VIEW_PROJECTION_QUERY_DESCRIPTION = (
    "View projection: " + ", ".join(p.value for p in ViewProjection) + " (default shell)"
)


def parse_view_projection(
    raw: str | None,
    *,
    default: ViewProjection = ViewProjection.SHELL,
) -> ViewProjection:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        return ViewProjection(str(raw).strip().lower())
    except ValueError as exc:
        raise CodedValueError(
            f"unknown project projection: {raw}", code="projection_unknown"
        ) from exc
