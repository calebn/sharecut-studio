from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from podcast_mcp.edits.review_gate import check_gate_text_length
from podcast_mcp.edits.speaker_plans import PlanCounts, PlanKind, SplitCounts
from podcast_mcp.models import SpeakerSplitCrosstalk
from podcast_mcp.services.document_sync.proposal_payloads import DocumentCommandEnvelope
from podcast_mcp.util.coded_error import CodedValueError

GateName = Literal["refine", "align"]
GateStatus = Literal["done", "waived"]


class StampReviewGatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gate: GateName
    status: GateStatus
    text: str | None = Field(default=None, description="Notes for done, the reason for waived.")
    expected_fingerprint: str = Field(
        min_length=1, max_length=64, description="The status fingerprint the caller reviewed."
    )
    expected_plan_digest: str | None = Field(
        default=None,
        description="Align only: the plan digest the caller reviewed, null when none existed.",
    )

    @model_validator(mode="after")
    def _pins(self) -> Self:
        check_gate_text_length(
            self.text, subject="The notes are" if self.status == "done" else "The reason is"
        )
        if self.status == "waived" and not (self.text or "").strip():
            raise CodedValueError("a waiver needs a reason", code="gate_reason_required")
        if self.gate == "refine" and self.expected_plan_digest is not None:
            raise CodedValueError("only the align gate pins a plan", code="invalid_payload")
        if self.gate == "align" and "expected_plan_digest" not in self.model_fields_set:
            raise CodedValueError(
                "the align gate pins the plan it accepts (null when none)",
                code="align_plan_pin_required",
            )
        return self


class StampReviewGateCommand(DocumentCommandEnvelope):
    type: Literal["StampReviewGate"] = "StampReviewGate"
    payload: StampReviewGatePayload


_TEXT_MAX = 1000
_LIST_MAX = 500


class SetTranscriptVocabularyPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    terms: list[str] = Field(max_length=_LIST_MAX)
    guest_names: list[str] = Field(max_length=_LIST_MAX)
    base_revision: str | None = Field(
        max_length=64,
        description="The vocabulary revision the caller read; null only when that read had none.",
    )
    base_terms: list[str] | None = Field(
        default=None,
        description="The saved terms when this was held; filled in if left out. Approval refuses others.",
    )
    base_guest_names: list[str] | None = Field(
        default=None,
        description="The saved guest names when this was held; filled in if left out.",
    )


class SetTranscriptVocabularyCommand(DocumentCommandEnvelope):
    type: Literal["SetTranscriptVocabulary"] = "SetTranscriptVocabulary"
    payload: SetTranscriptVocabularyPayload


class AddGlossaryEntryPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    heard: str = Field(min_length=1, max_length=_TEXT_MAX)
    corrected: str = Field(min_length=1, max_length=_TEXT_MAX)


class AddGlossaryEntryCommand(DocumentCommandEnvelope):
    type: Literal["AddGlossaryEntry"] = "AddGlossaryEntry"
    payload: AddGlossaryEntryPayload


class RemoveGlossaryEntryPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_id: str = Field(min_length=1, max_length=64)
    match: str = Field(min_length=1, max_length=_TEXT_MAX)
    replace: str = Field(min_length=1, max_length=_TEXT_MAX)


class RemoveGlossaryEntryCommand(DocumentCommandEnvelope):
    type: Literal["RemoveGlossaryEntry"] = "RemoveGlossaryEntry"
    payload: RemoveGlossaryEntryPayload


class SetExpectedSpeakerCountPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int = Field(ge=1, le=64, description="How many people speak in the episode.")


class SetExpectedSpeakerCountCommand(DocumentCommandEnvelope):
    type: Literal["SetExpectedSpeakerCount"] = "SetExpectedSpeakerCount"
    payload: SetExpectedSpeakerCountPayload


class DebleedTracksPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force: bool = Field(
        default=False, description="Recompute tracks whose cached result is current."
    )


class DebleedTracksCommand(DocumentCommandEnvelope):
    type: Literal["DebleedTracks"] = "DebleedTracks"
    payload: DebleedTracksPayload


class SetTrackDebleedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    track_id: str = Field(
        min_length=1, max_length=_TEXT_MAX, description="The track, never a speaker name."
    )
    enabled: bool = Field(description="False bypasses acoustic de-bleed on the track.")


class SetTrackDebleedCommand(DocumentCommandEnvelope):
    type: Literal["SetTrackDebleed"] = "SetTrackDebleed"
    payload: SetTrackDebleedPayload


class ApplySpeakerPlanPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: PlanKind
    plan_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="The sha256 of the stored plan."
    )
    counts: PlanCounts = Field(description="What the plan changes, by track name.")


class ApplySpeakerPlanCommand(DocumentCommandEnvelope):
    type: Literal["ApplySpeakerPlan"] = "ApplySpeakerPlan"
    payload: ApplySpeakerPlanPayload


class SplitSpeakersPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    track_id: str = Field(min_length=1, max_length=_TEXT_MAX)
    plan_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="The sha256 of the stored plan."
    )
    counts: SplitCounts = Field(description="How many voices and turns the plan heard.")
    names: list[str] = Field(max_length=_LIST_MAX, description="One lane name per voice.")
    crosstalk_mode: SpeakerSplitCrosstalk
    room_tone_fill: bool


class SplitSpeakersCommand(DocumentCommandEnvelope):
    type: Literal["SplitSpeakers"] = "SplitSpeakers"
    payload: SplitSpeakersPayload


class MoveLaneSpanPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_lane: str = Field(min_length=1, max_length=_TEXT_MAX)
    to_lane: str = Field(min_length=1, max_length=_TEXT_MAX)
    source_start: float = Field(allow_inf_nan=False, description="Source seconds.")
    source_end: float = Field(allow_inf_nan=False, description="Source seconds.")

    @model_validator(mode="after")
    def _a_move_that_can_run(self) -> Self:
        if self.from_lane == self.to_lane:
            raise CodedValueError(
                "source and target lane must differ", code="speaker_move_lane_span_same_lane"
            )
        if self.source_end <= self.source_start:
            raise CodedValueError(
                "source span must be non-empty", code="speaker_move_lane_span_empty"
            )
        return self


class MoveLaneSpanCommand(DocumentCommandEnvelope):
    type: Literal["MoveLaneSpan"] = "MoveLaneSpan"
    payload: MoveLaneSpanPayload


class MergeSpeakerLanePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_lane: str = Field(
        min_length=1, max_length=_TEXT_MAX, description="The split track that goes away."
    )
    to_lane: str = Field(
        min_length=1,
        max_length=_TEXT_MAX,
        description="The track of the same speaker split that gets everything on it.",
    )

    @model_validator(mode="after")
    def _two_lanes(self) -> Self:
        if self.from_lane == self.to_lane:
            raise CodedValueError(
                "source and target lane must differ", code="speaker_merge_lane_same_lane"
            )
        return self


class MergeSpeakerLaneCommand(DocumentCommandEnvelope):
    type: Literal["MergeSpeakerLane"] = "MergeSpeakerLane"
    payload: MergeSpeakerLanePayload


class ReviewVersionRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, max_length=_TEXT_MAX)
    label: str


class RunPipelinePayload(BaseModel):
    """A planned run. Frozen once shipped: a new knob goes inside ``settings``."""

    model_config = ConfigDict(extra="forbid")

    from_step: str | None = None
    only_step: str | None = None
    skip_steps: list[str] = Field(default_factory=list)
    steps: list[str] = Field(min_length=1, description="What runs, resolved and in order.")
    settings: dict[str, JsonValue] = Field(
        description="Nested config, only what differs from the defaults this install loads."
    )
    track_label: str | None = Field(default=None, description="The one track a run is for.")


class RunPipelineCommand(DocumentCommandEnvelope):
    type: Literal["RunPipeline"] = "RunPipeline"
    payload: RunPipelinePayload


class SetActiveReviewVersionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_id: str | None = Field(
        max_length=_TEXT_MAX, description="The version to make active; null clears the choice."
    )
    active_version_id: str | None = Field(max_length=_TEXT_MAX)
    plays_now: ReviewVersionRef | None = Field(
        description="What links that follow the latest version play now."
    )
    plays_after: ReviewVersionRef | None


class SetActiveReviewVersionCommand(DocumentCommandEnvelope):
    type: Literal["SetActiveReviewVersion"] = "SetActiveReviewVersion"
    payload: SetActiveReviewVersionPayload


class PinnedApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    share_id: str = Field(min_length=1, max_length=_TEXT_MAX)
    approved_at: str = Field(min_length=1, max_length=64)
    reviewer: str


class ClearReviewApprovalPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approvals: list[PinnedApproval] = Field(min_length=1, max_length=_LIST_MAX)


class ClearReviewApprovalCommand(DocumentCommandEnvelope):
    type: Literal["ClearReviewApproval"] = "ClearReviewApproval"
    payload: ClearReviewApprovalPayload


class AssignRecordTrackPayload(BaseModel):
    """The plan the host reads; it must still be the plan when it runs."""

    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(min_length=1, max_length=_TEXT_MAX)
    participant_id: str = Field(min_length=1, max_length=_TEXT_MAX)
    person: str
    track: str = Field(
        min_length=1, max_length=_TEXT_MAX, description="An existing track id, or new."
    )
    from_track_id: str
    from_track: str
    to_track_id: str
    to_track: str
    staged: bool = Field(description="True moves takes; false only stores the choice.")
    follows: bool = Field(description="The replace suggestion's covered track moves too.")


class AssignRecordTrackCommand(DocumentCommandEnvelope):
    type: Literal["AssignRecordTrack"] = "AssignRecordTrack"
    payload: AssignRecordTrackPayload


class OpenNetworkViewerPayload(BaseModel):
    """Launch ShareCut Studio on a host-authorized network interface (#7096)."""

    model_config = ConfigDict(extra="forbid")

    host: str = Field(
        max_length=255,
        description="Network address to bind ShareCut Studio on (for example a LAN IP).",
    )
    port: int = Field(default=8765, ge=1, le=65535, description="TCP port to listen on.")
    open_browser: bool = Field(
        default=False, description="Whether to open the local browser after starting."
    )
    tls: bool = Field(
        default=False,
        description="Serve HTTPS using a local self-signed TLS certificate for LAN playback.",
    )


class OpenNetworkViewerCommand(DocumentCommandEnvelope):
    type: Literal["OpenNetworkViewer"] = "OpenNetworkViewer"
    payload: OpenNetworkViewerPayload


class WriteFeedPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    show_id: str = Field(
        min_length=1,
        max_length=_TEXT_MAX,
        description="The episode's show when asked; approval refuses another.",
    )
    show_title: str


class WriteFeedCommand(DocumentCommandEnvelope):
    type: Literal["WriteFeed"] = "WriteFeed"
    payload: WriteFeedPayload


class ExportTranscriptPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    formats: list[Literal["txt", "md", "readable.txt", "srt", "vtt"]] = Field(min_length=1)
    files: list[str] = Field(
        min_length=1, description="The file names asked for; approval replaces no other file."
    )


class ExportTranscriptCommand(DocumentCommandEnvelope):
    type: Literal["ExportTranscript"] = "ExportTranscript"
    payload: ExportTranscriptPayload


class ExportSocialClipsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ids: list[str] = Field(min_length=1)
    files: list[str] = Field(
        min_length=1, description="The file names asked for; approval replaces no other file."
    )


class ExportSocialClipsCommand(DocumentCommandEnvelope):
    type: Literal["ExportSocialClips"] = "ExportSocialClips"
    payload: ExportSocialClipsPayload


class _HeldRunExport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    files: list[str] = Field(
        description="The file names asked for; approval replaces no other file, apart from the "
        "feed file and artwork copy an episode export refreshes."
    )


class ExportAudioPayload(_HeldRunExport):
    settings: dict[str, JsonValue] = Field(
        description="Nested config, only what differs from the defaults this install loads."
    )


class ExportAudioCommand(DocumentCommandEnvelope):
    type: Literal["ExportAudio"] = "ExportAudio"
    payload: ExportAudioPayload


class ExportPartPayload(ExportAudioPayload):
    start_s: float = Field(allow_inf_nan=False, description="Timeline seconds.")
    end_s: float = Field(allow_inf_nan=False, description="Timeline seconds.")
    name: str = Field(min_length=1, max_length=_TEXT_MAX)


class ExportPartCommand(DocumentCommandEnvelope):
    type: Literal["ExportPart"] = "ExportPart"
    payload: ExportPartPayload


class ExportVideoPayload(_HeldRunExport):
    preset: str = Field(min_length=1, max_length=_TEXT_MAX)
    clip_id: str | None = Field(max_length=_TEXT_MAX, description="Null renders the show.")
    all_clips: bool = Field(
        default=False,
        description="Renders every clip that is approved by then instead; clip_id is null.",
    )
    start_s: float | None = Field(allow_inf_nan=False)
    end_s: float | None = Field(allow_inf_nan=False)
    burn_captions: bool
    mark_word: bool
    range: dict[str, JsonValue] | None = Field(
        description="The clip's range as asked for and what played in it then; null renders "
        "the show. Approval finds it again, or refuses it with project_changed."
    )


class ExportVideoCommand(DocumentCommandEnvelope):
    type: Literal["ExportVideo"] = "ExportVideo"
    payload: ExportVideoPayload


class TransferOriginalsPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    direction: Literal["copy", "fetch"]
    profile: str = Field(min_length=1, max_length=_TEXT_MAX)
    bucket_id: str = Field(
        min_length=1,
        max_length=_TEXT_MAX,
        description="The bucket's digest, never its address; approval refuses another.",
    )
    files: int = Field(ge=0, description="Counted when asked, for the card only.")
    bytes: int = Field(ge=0, description="Counted when asked, for the card only.")


class TransferOriginalsCommand(DocumentCommandEnvelope):
    type: Literal["TransferOriginals"] = "TransferOriginals"
    payload: TransferOriginalsPayload


HeldToolCommand = (
    StampReviewGateCommand
    | SetTranscriptVocabularyCommand
    | AddGlossaryEntryCommand
    | RemoveGlossaryEntryCommand
    | SetExpectedSpeakerCountCommand
    | DebleedTracksCommand
    | SetTrackDebleedCommand
    | RunPipelineCommand
    | ApplySpeakerPlanCommand
    | SplitSpeakersCommand
    | MoveLaneSpanCommand
    | MergeSpeakerLaneCommand
    | SetActiveReviewVersionCommand
    | ClearReviewApprovalCommand
    | AssignRecordTrackCommand
    | OpenNetworkViewerCommand
    | WriteFeedCommand
    | ExportTranscriptCommand
    | ExportSocialClipsCommand
    | ExportAudioCommand
    | ExportPartCommand
    | ExportVideoCommand
    | TransferOriginalsCommand
)
