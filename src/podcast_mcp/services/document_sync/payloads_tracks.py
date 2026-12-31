"""Track, effect, volume envelope and ducking document-command payloads."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from podcast_mcp.models.pending_ops import ENVELOPE_POINTS_MAX, EnvelopePoint
from podcast_mcp.models.timeline import FADER_MAX_DB, FADER_MIN_DB
from podcast_mcp.services.document_sync.payloads_times import TimesReadAt
from podcast_mcp.services.document_sync.proposal_payloads import (
    DocumentCommandEnvelope,
    DuckingConfigBase,
    ExpectedEnvelopePoint,
    check_unique_expected_ids,
)


class SetEffectBypassPayload(BaseModel):
    track_id: str
    effect_index: int
    bypass: bool
    effect: str | None = Field(
        default=None,
        description="Name of the effect at effect_index when it was picked. If another one is "
        "there now, the only one with this name (and effect_params, if given) is switched, "
        "else effect_changed.",
    )
    effect_params: dict[str, Any] | None = Field(
        default=None,
        description="Its settings when it was picked, which tell two effects of one name apart. "
        "Without effect, the one at effect_index must have them, else effect_changed.",
    )


class AddEffectPayload(BaseModel):
    track_id: str
    preset: str | None = None
    effect: str | None = None
    params: dict[str, Any] | None = None


class RemoveEffectPayload(BaseModel):
    track_id: str
    effect: str | None = Field(
        default=None,
        description="Name of the effect to remove. With effect_index: its name when it was picked, "
        "checked as SetEffectBypass does. Without: the track's only one with this name "
        "(effect_ambiguous when there are several). Leave out both to remove every effect.",
    )
    effect_index: int | None = None
    effect_params: dict[str, Any] | None = Field(
        default=None,
        description="Its settings when it was picked, which tell two effects of one name apart. "
        "Without effect, the one at effect_index must have them, else effect_changed.",
    )


class ChangeEffectPayload(BaseModel):
    track_id: str
    effect_index: int
    effect: str = Field(
        description="Name of the effect at effect_index when it was picked. If another one is "
        "there now, the only one with this name and effect_params is changed, else effect_changed."
    )
    effect_params: dict[str, Any] = Field(
        description="All its settings when it was picked, as listed for the track."
    )
    params: dict[str, Any] | None = Field(
        default=None,
        description="The settings to change. Others stay; null puts one back to its default.",
    )
    to_index: int | None = Field(
        default=None, description="Its new place in the chain, counted from 0. Left out, it stays."
    )


class SetEnvelopePayload(TimesReadAt):
    track_id: str
    points: list[EnvelopePoint] = Field(default_factory=list, max_length=ENVELOPE_POINTS_MAX)
    expected_points: list[ExpectedEnvelopePoint] = Field(
        max_length=ENVELOPE_POINTS_MAX,
        description="The track's current volume points as [{id, time, value}], echoed verbatim "
        "(floats compare exactly); a changed envelope is a conflict. Read them with podcast "
        "edit list-envelope --project P --track T (the set_envelope tool reads them for you), "
        "or send [] for a track with no envelope.",
    )

    @field_validator("expected_points")
    @classmethod
    def _unique_expected_ids(
        cls, value: list[ExpectedEnvelopePoint]
    ) -> list[ExpectedEnvelopePoint]:
        return check_unique_expected_ids(value)


class ApplyDuckingPayload(DuckingConfigBase):
    dry_run: bool = Field(
        default=False,
        description="Plan only: nothing is written and no history entry is made. The reply "
        "carries plan_token; send it as expected_plan_token to apply exactly that plan.",
    )
    include_points: bool = Field(
        default=True,
        description="On a dry run, include per-track speech_regions and envelope points; "
        "set false for summary-only previews (ignored when dry_run is false).",
    )


class AddTrackPayload(BaseModel):
    track_id: str | None = None
    label: str | None = None
    role: str | None = None
    speaker: str | None = None


class SetTrackMediaPayload(BaseModel):
    track_id: str
    rel_path: str


class TrackNamesBaseline(BaseModel):
    """The names shown when the edit began. One that is left out isn't compared."""

    model_config = {"extra": "forbid"}

    label: str | None = None
    speaker: str | None = None


class SetTrackMetaPayload(BaseModel):
    track_id: str
    label: str | None = None
    role: str | None = None
    speaker: str | None = None
    expected: TrackNamesBaseline | None = Field(
        default=None,
        exclude_if=lambda expected: expected is None,
        description="The names read before this edit ('' for no speaker). If a name being set is "
        "another one by now, the edit is refused with track_names_changed and nothing changes.",
    )


class SetTrackFaderPayload(BaseModel):
    track_id: str
    fader_db: float = Field(ge=FADER_MIN_DB, le=FADER_MAX_DB)


class SetTrackMutePayload(BaseModel):
    track_id: str
    muted: bool
    track_ids: list[str] | None = Field(
        default=None, description="More tracks to set the same way, in the same undo step."
    )


class RemoveTrackPayload(BaseModel):
    track_id: str


class ReorderTrackPayload(BaseModel):
    track_id: str
    index: int


class SetEffectBypassCommand(DocumentCommandEnvelope):
    type: Literal["SetEffectBypass"] = "SetEffectBypass"
    payload: SetEffectBypassPayload


class AddEffectCommand(DocumentCommandEnvelope):
    type: Literal["AddEffect"] = "AddEffect"
    payload: AddEffectPayload


class RemoveEffectCommand(DocumentCommandEnvelope):
    type: Literal["RemoveEffect"] = "RemoveEffect"
    payload: RemoveEffectPayload


class ChangeEffectCommand(DocumentCommandEnvelope):
    type: Literal["ChangeEffect"] = "ChangeEffect"
    payload: ChangeEffectPayload


class SetEnvelopeCommand(DocumentCommandEnvelope):
    type: Literal["SetEnvelope"] = "SetEnvelope"
    payload: SetEnvelopePayload


class ApplyDuckingCommand(DocumentCommandEnvelope):
    type: Literal["ApplyDucking"] = "ApplyDucking"
    payload: ApplyDuckingPayload


class AddTrackCommand(DocumentCommandEnvelope):
    type: Literal["AddTrack"] = "AddTrack"
    payload: AddTrackPayload = Field(default_factory=AddTrackPayload)


class SetTrackMediaCommand(DocumentCommandEnvelope):
    type: Literal["SetTrackMedia"] = "SetTrackMedia"
    payload: SetTrackMediaPayload


class SetTrackMetaCommand(DocumentCommandEnvelope):
    type: Literal["SetTrackMeta"] = "SetTrackMeta"
    payload: SetTrackMetaPayload


class SetTrackFaderCommand(DocumentCommandEnvelope):
    type: Literal["SetTrackFader"] = "SetTrackFader"
    payload: SetTrackFaderPayload


class SetTrackMuteCommand(DocumentCommandEnvelope):
    type: Literal["SetTrackMute"] = "SetTrackMute"
    payload: SetTrackMutePayload


class RemoveTrackCommand(DocumentCommandEnvelope):
    type: Literal["RemoveTrack"] = "RemoveTrack"
    payload: RemoveTrackPayload


class ReorderTrackCommand(DocumentCommandEnvelope):
    type: Literal["ReorderTrack"] = "ReorderTrack"
    payload: ReorderTrackPayload
