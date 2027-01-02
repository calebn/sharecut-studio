"""Closed ProjectView projection names and view models — no GUI imports."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field

from podcast_mcp.models.deliver_skip import DeliverSkipOutput
from podcast_mcp.services.document import ProgramView
from podcast_mcp.util.coded_error import CodedValueError

__all__ = [
    "VIEW_PROJECTION_QUERY_DESCRIPTION",
    "ProjectView",
    "TrackView",
    "ViewProjection",
    "parse_view_projection",
]


class TrackView(BaseModel):
    range_media_seal: str = ""
    timeline_empty: bool = False
    id: str
    label: str
    role: str
    speaker: str | None = None
    gain_db: float = 0.0
    balance_stale: bool | None = None
    balance_ungated: bool | None = None
    balance_measured_lufs: float | None = None
    fader_db: float = 0.0
    muted: bool = False
    duration_sec: float | None = None
    fx_count: int = 0
    stem_is_fresh: bool | None = None
    has_source_audio: bool = False
    transcribed: bool = False
    # Its words were said in another file: its audio was replaced, and not transcribed since.
    transcript_stale: bool = False
    media_path: str | None = None
    # Id of the speaker split this track is a lane of (editorial.speaker_splits), else null.
    speaker_split_id: str | None = None
    speaker_audio_sec: float | None = None
    # Whose room-tone bed the track holds: none, one recorded or assigned, or one the pipeline
    # cut from the track's own audio (the only kind Clear removes).
    room_tone_kind: Literal["none", "recorded", "extracted"] = "none"
    # Cleaning that is on, but whose file is gone, so the raw recording plays.
    missing_cleaned_files: list[Literal["debleed", "gate_fill"]] = Field(default_factory=list)


class ProjectView(BaseModel):
    project_path: str
    meta: dict[str, Any]
    timeline_duration_sec: float
    tracks: list[TrackView]
    clips: dict[str, Any]
    chapters: list[dict[str, Any]]
    pending_edits: list[dict[str, Any]]
    # Pending staged record sessions (insert/replace); host payload only, never a share guest's.
    session_suggestions: list[dict[str, Any]] = Field(default_factory=list)
    edit_boundaries: list[dict[str, Any]] = Field(default_factory=list)
    applied_edits: dict[str, Any]
    effects_by_track: dict[str, list[dict[str, Any]]]
    envelopes: list[dict[str, Any]]
    social_clips: list[dict[str, Any]] = Field(default_factory=list)
    comments: list[dict[str, Any]] = Field(default_factory=list)
    render_status: dict[str, Any]
    edit_impact: dict[str, Any]
    history: dict[str, Any]
    transcript: dict[str, Any] | None = None
    deliver_skip: list[DeliverSkipOutput] = Field(default_factory=list)
    deliver_empty: dict[DeliverSkipOutput, bool] = Field(default_factory=dict)
    video: ProgramView | None = Field(
        default=None,
        description="The camera Program. Host only: never sent to a share guest, null with no cameras.",
    )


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
