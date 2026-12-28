"""Timeline cut, move, insert and cleanup-pass document-command payloads."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from podcast_mcp.edits.strip_silence import (
    DEFAULT_STRIP_MIN_DURATION_SEC,
    DEFAULT_STRIP_OVER_VOICE_FLOOR_DB,
)
from podcast_mcp.edits.timeline_ops import DEFAULT_SHORTEN_GAP_SEC
from podcast_mcp.models.clipboard import CopiedLevels
from podcast_mcp.services.document_sync.payloads_fields import EditModeField
from podcast_mcp.services.document_sync.payloads_times import TimesReadAt
from podcast_mcp.services.document_sync.proposal_payloads import (
    OVERRIDE_DESCRIPTION,
    DocumentCommandEnvelope,
)


class PasteExtract(BaseModel):
    """Clipboard extract for PasteSegment (opaque dict-compatible fields)."""

    model_config = {"extra": "allow"}

    track_id: str | None = None
    source_start: float | None = None
    source_end: float | None = None


class SplitAtTimePayload(TimesReadAt):
    at_time: float = Field(ge=0, allow_inf_nan=False)
    track_ids: list[str] | None = None
    reason: str | None = None
    extra_at_times: list[Annotated[float, Field(ge=0, allow_inf_nan=False)]] | None = Field(
        default=None,
        max_length=16,
        description=(
            "More timeline times to split at in the same history step as at_time "
            "(the other edge of a selected range). A time with no clip to split is "
            "skipped when another time did split."
        ),
    )


class DeleteClipPayload(BaseModel):
    clip_id: str | None = None
    clip_ids: list[str] | None = None
    mode: EditModeField
    reason: str | None = None
    override_audio_checks: bool = Field(
        default=False,
        description=OVERRIDE_DESCRIPTION,
    )


class DuplicateSegmentPayload(TimesReadAt):
    source_start: float
    source_end: float
    insert_at: float


class MoveSegmentPayload(TimesReadAt):
    source_start: float
    source_end: float
    insert_at: float


class ClipMoveItem(BaseModel):
    clip_id: str
    timeline_start: float
    track_id: str


class MoveClipsPayload(BaseModel):
    clips: list[ClipMoveItem] = Field(min_length=1)
    #: The history head the starts were read at. Edits made since take them along.
    times_head_id: str | None = None


class PasteSegmentPayload(TimesReadAt):
    insert_at: float
    duration: float
    extracts: list[PasteExtract | dict[str, Any]] = Field(default_factory=list)
    levels: CopiedLevels | None = None
    mode: EditModeField


class InsertGapPayload(BaseModel):
    at_time: float = Field(allow_inf_nan=False)
    duration_sec: float = Field(default=1.0, allow_inf_nan=False)


class InsertSegmentPayload(BaseModel):
    """``at`` is seconds, or ``start`` / ``end`` resolved under the document lock at apply time.

    ``version`` is the version used. The host adapters always send it, so the journal names
    the audio that went in. Without it the newest version at apply time is used.

    ``placement`` is ``ripple`` (the default: later content moves) or ``own_lane`` (nothing
    moves, every lane gets a new track). The journal leaves it out for ``ripple``, so only an
    ``own_lane`` row carries the key; a build that predates it would ignore the key and ripple.

    ``expected_revision`` is the ``timeline_revision`` a dry run reported; the insert is refused
    with ``segment_timeline_changed`` if the timeline changed since. Left out when not sent.
    """

    segment_id: str
    version: int | None = Field(default=None, ge=1)
    at: float | Literal["start", "end"]
    placement: Literal["ripple", "own_lane"] = "ripple"
    expected_revision: str | None = Field(default=None, min_length=1, max_length=64)


class UpdateSegmentPayload(BaseModel):
    clip_id: str = Field(min_length=1)
    version: int = Field(ge=1)
    expected_revision: str = Field(min_length=1, max_length=128)


class FillRoomTonePayload(TimesReadAt):
    track_id: str | None = None
    speaker: str | None = None
    start_sec: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    end_sec: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def _range_is_a_forward_pair(self) -> FillRoomTonePayload:
        if self.track_id is None and self.speaker is None:
            raise ValueError("a room tone fill needs track_id or speaker")
        if (self.start_sec is None) != (self.end_sec is None):
            raise ValueError("start_sec and end_sec go together")
        if self.start_sec is not None and self.end_sec is not None:
            if self.track_id is None:
                raise ValueError("a range needs track_id")
            if self.end_sec <= self.start_sec:
                raise ValueError("end_sec must be after start_sec")
        return self


class ApplyAutoEditsPayload(BaseModel):
    pass


class ProposeTightenPayload(BaseModel):
    edit_mode: str | None = Field(
        default=None,
        description=(
            "ripple (default, from tighten.edit_mode) or mute; anything else means ripple."
        ),
    )
    intensity: str | None = Field(
        default=None,
        description=(
            "light, medium or aggressive (default from tighten.intensity); unknown values raise."
        ),
    )


def _whole_ms(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, OverflowError, ValueError):
        return value


class EditPlanEntry(BaseModel):
    track_id: str
    start: float = Field(allow_inf_nan=False)
    end: float = Field(allow_inf_nan=False)
    reason: str = "agent:plan"
    review_required: bool | None = None
    crossfade_ms: Annotated[int, BeforeValidator(_whole_ms)] = 10
    use_inaudible_opt: bool | None = None
    applied: bool = False

    @model_serializer(mode="wrap")
    def _keep_only_set_keys(self, handler: SerializerFunctionWrapHandler) -> Mapping[str, Any]:
        out = handler(self)
        return {key: value for key, value in out.items() if key in self.model_fields_set}


class ApplyEditPlanPayload(BaseModel):
    edits: list[EditPlanEntry]
    review_required: bool = True
    use_inaudible_opt: bool | None = None


class ShortenWordGapsPayload(BaseModel):
    max_gap_sec: float = Field(DEFAULT_SHORTEN_GAP_SEC, allow_inf_nan=False)
    use_inaudible_opt: bool | None = None
    override_audio_checks: bool = Field(default=False, description=OVERRIDE_DESCRIPTION)


class StripSilencePayload(BaseModel):
    track_id: str | None = None
    speaker: str | None = None
    over_voice_floor_db: float = Field(DEFAULT_STRIP_OVER_VOICE_FLOOR_DB, allow_inf_nan=False)
    min_duration_sec: float = Field(DEFAULT_STRIP_MIN_DURATION_SEC, allow_inf_nan=False)


class FadeJoinsPayload(BaseModel):
    track_id: str | None = None
    speaker: str | None = None
    fade_ms: int | None = None
    dry_run: Literal[False] | None = Field(
        default=None, description="A preview is not a command: only false or omitted."
    )


class CrossfadeJoinsPayload(BaseModel):
    track_id: str | None = None
    speaker: str | None = None
    fade_ms: int | None = None
    dry_run: Literal[False] | None = Field(
        default=None, description="A preview is not a command: only false or omitted."
    )


class CutRangePayload(BaseModel):
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(allow_inf_nan=False)
    mode: EditModeField
    use_inaudible_opt: bool | None = Field(
        default=None,
        description=(
            "Ripple only: snap the bounds to the quiet air around the cut. Omitted, the "
            "project's default applies; false keeps the bounds as given."
        ),
    )
    track_ids: list[str] = Field(
        default_factory=list,
        description=(
            "Tracks whose material the cut means to remove. A ripple asks to confirm "
            "before cutting speech on any other track, so with none named it asks before "
            "cutting anyone's. A gap cut punches only these (every dialogue track when "
            "none are named)."
        ),
    )
    override_audio_checks: bool = Field(
        default=False,
        description=OVERRIDE_DESCRIPTION,
    )

    @model_validator(mode="after")
    def _end_after_start(self) -> CutRangePayload:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self


class SplitAtTimeCommand(DocumentCommandEnvelope):
    type: Literal["SplitAtTime"] = "SplitAtTime"
    payload: SplitAtTimePayload


class DeleteClipCommand(DocumentCommandEnvelope):
    type: Literal["DeleteClip"] = "DeleteClip"
    payload: DeleteClipPayload


class DuplicateSegmentCommand(DocumentCommandEnvelope):
    type: Literal["DuplicateSegment"] = "DuplicateSegment"
    payload: DuplicateSegmentPayload


class MoveSegmentCommand(DocumentCommandEnvelope):
    type: Literal["MoveSegment"] = "MoveSegment"
    payload: MoveSegmentPayload


class MoveClipsCommand(DocumentCommandEnvelope):
    type: Literal["MoveClips"] = "MoveClips"
    payload: MoveClipsPayload


class PasteSegmentCommand(DocumentCommandEnvelope):
    type: Literal["PasteSegment"] = "PasteSegment"
    payload: PasteSegmentPayload


class InsertGapCommand(DocumentCommandEnvelope):
    type: Literal["InsertGap"] = "InsertGap"
    payload: InsertGapPayload


class InsertSegmentCommand(DocumentCommandEnvelope):
    type: Literal["InsertSegment"] = "InsertSegment"
    payload: InsertSegmentPayload


class UpdateSegmentCommand(DocumentCommandEnvelope):
    type: Literal["UpdateSegment"] = "UpdateSegment"
    payload: UpdateSegmentPayload


class FillRoomToneCommand(DocumentCommandEnvelope):
    type: Literal["FillRoomTone"] = "FillRoomTone"
    payload: FillRoomTonePayload


class ApplyAutoEditsCommand(DocumentCommandEnvelope):
    type: Literal["ApplyAutoEdits"] = "ApplyAutoEdits"
    payload: ApplyAutoEditsPayload = Field(default_factory=ApplyAutoEditsPayload)


class ProposeTightenCommand(DocumentCommandEnvelope):
    type: Literal["ProposeTighten"] = "ProposeTighten"
    payload: ProposeTightenPayload = Field(default_factory=ProposeTightenPayload)


class ApplyEditPlanCommand(DocumentCommandEnvelope):
    type: Literal["ApplyEditPlan"] = "ApplyEditPlan"
    payload: ApplyEditPlanPayload


class ShortenWordGapsCommand(DocumentCommandEnvelope):
    type: Literal["ShortenWordGaps"] = "ShortenWordGaps"
    payload: ShortenWordGapsPayload


class StripSilenceCommand(DocumentCommandEnvelope):
    type: Literal["StripSilence"] = "StripSilence"
    payload: StripSilencePayload


class FadeJoinsCommand(DocumentCommandEnvelope):
    type: Literal["FadeJoins"] = "FadeJoins"
    payload: FadeJoinsPayload


class CrossfadeJoinsCommand(DocumentCommandEnvelope):
    type: Literal["CrossfadeJoins"] = "CrossfadeJoins"
    payload: CrossfadeJoinsPayload


class CutRangeCommand(DocumentCommandEnvelope):
    type: Literal["CutRange"] = "CutRange"
    payload: CutRangePayload
