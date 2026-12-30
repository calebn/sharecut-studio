from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from podcast_mcp.models.timeline import SourceSpan

RECORD_SESSION_NAME_MAX_CHARS = 80


class SoundActionRecord(SourceSpan):
    """A non-speech sound that was lowered, or kept as it is, so a re-run skips it.

    The span is source-media seconds on ``track_id`` (and ``source_id`` when the track has
    several recordings). The record outlives the lower it describes: an editor who removes
    the lower by hand has still decided the sound, so the pipeline does not lower it again.
    """

    track_id: str
    source_id: str | None = None
    start_s: float = Field(ge=0, allow_inf_nan=False)
    end_s: float = Field(gt=0, allow_inf_nan=False)
    action: Literal["lower", "leave"]


class SpeakerTurnRecord(SourceSpan):
    """A stretch of a split recording and who talks in it, most likely first.

    Two or more speakers is crosstalk. The turns of one split cover the recording
    without gaps; a pause belongs to a neighbouring turn.
    """

    start_s: float = Field(ge=0, allow_inf_nan=False)
    speakers: list[str] = Field(min_length=1)
    confidence: float = Field(ge=0, le=1, allow_inf_nan=False)

    @property
    def crosstalk(self) -> bool:
        return len(self.speakers) > 1


SpeakerSplitCrosstalk = Literal["owner", "both", "lane"]
"""Where flagged crosstalk plays: the most likely speaker's lane only, every talking
speaker's lane (twice in the mix), or only a shared crosstalk lane."""


class SpeakerSplit(BaseModel):
    """One recording split into a lane per speaker, every lane playing the same media (#1095).

    ``lanes`` are the speakers' track ids, in the order ``turns`` name them.
    ``crosstalk_lane`` is the shared lane, present exactly in ``lane`` mode.
    """

    id: str
    media_path: str
    lanes: list[str] = Field(min_length=2)
    crosstalk_mode: SpeakerSplitCrosstalk
    crosstalk_lane: str | None = None
    turns: list[SpeakerTurnRecord] = Field(default_factory=list)
    backend: str
    method: Literal["enroll", "cluster"]

    @model_validator(mode="after")
    def _crosstalk_lane_only_in_lane_mode(self) -> SpeakerSplit:
        if (self.crosstalk_mode == "lane") != (self.crosstalk_lane is not None):
            raise ValueError("crosstalk_lane is set exactly when crosstalk_mode is lane")
        return self

    def crosstalk_spans(self) -> list[tuple[float, float]]:
        return [(t.start_s, t.end_s) for t in self.turns if t.crosstalk]


class RecordSessionRecord(BaseModel):
    """A record-room session that landed on this timeline, numbered in landing order.

    The number is assigned at the session's first land and lives in the project, so undoing
    that land frees it.
    """

    session_id: str
    number: int = Field(ge=1)
    target_kind: Literal["start", "end", "insert", "replace"] = "end"
    name: str | None = Field(default=None, max_length=RECORD_SESSION_NAME_MAX_CHARS)


class StagedComment(BaseModel):
    """A live record-room comment held on a staged take until the suggestion is accepted."""

    id: str
    body: str
    author: str
    recording_ms: int = Field(ge=0)
    timeline_offset_s: float = Field(default=0.0, ge=0)
    visibility: Literal["hosts"] | None = Field(default=None, exclude_if=lambda v: v is None)


class StagedTake(BaseModel):
    """One landed keeper segment of a suggestion; its source is registered, its clip is not.

    ``offset_s`` is where the segment starts relative to the suggestion's anchor
    (insert: ``at_sec``; replace: ``from_sec``), join offset included.
    """

    take_index: int = Field(ge=0)
    track_id: str
    track_label: str
    segment_index: int = Field(ge=0)
    source_id: str
    offset_s: float = Field(ge=0)
    duration_s: float = Field(ge=0)
    comments: list[StagedComment] = Field(default_factory=list)


class StagedRoomTone(BaseModel):
    """A room-tone bed recorded in a staged session, held until the suggestion is accepted."""

    track_id: str
    track_label: str
    source_id: str
    path: str
    duration_s: float = Field(ge=0)
    sample_rate: int = Field(ge=1)
    channels: int = Field(ge=1)


class InsertAnchor(BaseModel):
    """The audio an insert point sat on when its session was first staged.

    A ``clip`` anchor names a source second on a dialogue track and finds its clip again at
    Accept, however the timeline was edited since. ``side`` picks the clip that starts there
    (``before``) or ends there (``after``) when a split leaves two. ``offset_s`` is the
    distance past the source second, which is not zero for a point in a gap. An ``end``
    anchor was at or past the end of the dialogue and resolves to the end at Accept.
    """

    kind: Literal["clip", "end"]
    at_sec: float = Field(ge=0)
    track_id: str | None = None
    source_id: str | None = None
    source_sec: float | None = Field(default=None, ge=0)
    side: Literal["before", "after"] | None = None
    offset_s: float = 0.0

    @model_validator(mode="after")
    def _clip_anchor_names_its_audio(self) -> InsertAnchor:
        named = self.track_id is not None and self.source_sec is not None and self.side is not None
        if (self.kind == "clip") != named:
            raise ValueError(
                "a clip anchor names track_id, source_sec and side; an end anchor none"
            )
        return self


class SessionSuggestion(BaseModel):
    """A record session staged for an insert or replace target, waiting for a decision.

    Staging registers the takes' sources but puts nothing on the timeline: no clips, tracks,
    room-tone beds or comments; beds are held in ``room_tone`` until Accept. Insert takes concatenate; replace takes are alternatives.
    ``anchor`` is the insert point, or the start of a replace range; ``end_anchor`` is the end of
    a replace range. Both are ``None`` for a replace whose range did not start and end on audio.
    """

    id: str
    kind: Literal["insert", "replace"]
    session_id: str
    session_number: int = Field(ge=1)
    at_sec: float | None = Field(default=None, ge=0)
    anchor: InsertAnchor | None = None
    end_anchor: InsertAnchor | None = None
    from_sec: float | None = Field(default=None, ge=0)
    to_sec: float | None = Field(default=None, ge=0)
    track_ids: list[str] = Field(default_factory=list)
    track_follows: dict[str, str] = Field(default_factory=dict)
    takes: list[StagedTake] = Field(default_factory=list)
    room_tone: list[StagedRoomTone] = Field(default_factory=list)
    selected_take: int | None = None
    status: Literal["pending", "skipped", "accepted"] = "pending"
