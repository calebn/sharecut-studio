"""Pending, approved and restored edit document-command payloads."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

from podcast_mcp.edits.decisions import PendingEditBaseline
from podcast_mcp.models.editorial import EditMode, ExactRangeTarget
from podcast_mcp.services.document_sync.payloads_fields import (
    EXPECTED_TEXT_DESCRIPTION,
    EditModeField,
)
from podcast_mcp.services.document_sync.proposal_payloads import (
    OVERRIDE_DESCRIPTION,
    DocumentCommandEnvelope,
)


class ApproveEditsPayload(BaseModel):
    ids: list[str]
    hold_blocked: bool = Field(
        default=False,
        description=(
            "Approve all: a cut that cannot apply safely (another speaker is talking "
            "there, say) stays pending and is reported in `held`; every other edit "
            "applies. A cut that would cut other speech also stays pending: the reply "
            "is reported with its speech evidence. Trusted interactive intent or "
            "`override_audio_checks` overrides that acoustic hold. Without `hold_blocked`, one held cut refuses "
            "the whole batch."
        ),
    )
    override_audio_checks: bool = Field(
        default=False,
        description=OVERRIDE_DESCRIPTION,
    )
    skip_unsure: bool = Field(
        default=False,
        description=(
            "Bulk guard: a pending cut that covers a transcript word below the unsure line "
            "(`analysis.unsure_word_confidence`) is not applied. It stays pending and is "
            "reported in `held` with reason `unsure_word`; every other edit applies as one "
            "history step. The server checks the saved words at approval time, not a list the "
            "client sends. The CLI approve-all sends it; approving one cut by name does not. "
            "The Studio Review Queue's Cut all sends it. A guest's multi-edit approve always behaves "
            "as if it were true."
        ),
    )


class RejectEditsPayload(BaseModel):
    ids: list[str]


class ApplySuggestedActionsPayload(BaseModel):
    ids: list[str] | None = Field(
        default=None,
        description=(
            "Narrow the batch to these pending sounds (for one sound, a single Lower from its Review row); "
            "omit for every pending tighten proposal."
        ),
    )
    overrides: dict[str, Literal["cut", "shorten", "lower", "leave"]] = Field(
        default_factory=dict,
        description="Decision id to the action to use instead of its suggested one.",
    )
    revise: bool = Field(
        default=False,
        description=(
            "Change sounds of the batch just applied: step back to before it (it must be the "
            "latest edit) and apply it again with `overrides` on top of its actions, as one "
            "undo step. Takes no `ids`."
        ),
    )
    override_audio_checks: bool = Field(
        default=False,
        description=OVERRIDE_DESCRIPTION,
    )
    skip_unsure: bool = Field(
        default=False,
        description=(
            "Bulk guard: a cut or shorten over a transcript word below the unsure line "
            "(`analysis.unsure_word_confidence`) is not applied. It stays pending and is "
            "named in `held` and `held_unsure`; every other sound is applied as one history "
            "step, and when all are held nothing is saved. The server checks the saved words "
            "at apply time, not a list the client sends. The CLI and MCP send it for the "
            "all-suggested path and for several ids (not on revise); naming one id does not. "
            "No Studio verb sends it yet. Every guest apply behaves as if it were true."
        ),
    )


class UpdatePendingEditPayload(BaseModel):
    model_config = {"extra": "forbid"}

    id: str
    start: float
    end: float
    snap: bool = True
    track_ids: list[str] | None = None
    expected: PendingEditBaseline = Field(
        description=(
            "Saved pending-edit identity and bounds you last read. A changed, applied, or "
            "removed target returns a 409 conflict without a mutation."
        ),
    )
    override_audio_checks: bool = Field(
        default=False,
        description=OVERRIDE_DESCRIPTION,
    )


class RestoreAppliedEditPayload(BaseModel):
    model_config = {"extra": "forbid"}

    ids: list[str] = Field(min_length=1)
    dry_run: bool = False


class EditSelectedRangePayload(BaseModel):
    model_config = {"extra": "forbid"}

    action: Literal["cut", "mute"]
    targets: list[ExactRangeTarget] = Field(
        min_length=1,
        max_length=64,
        description="One target per speaker (track set), applied together as one history step.",
    )
    mode: EditModeField = EditMode.GAP
    words: bool = Field(
        default=False,
        description=(
            "The ranges are words chosen in the script. A mute then also silences what the "
            "other lanes of a speaker split play of them, but no word of another speaker. "
            "Leave it out for a range drawn on a lane."
        ),
    )
    override_audio_checks: bool = Field(default=False, description=OVERRIDE_DESCRIPTION)

    @model_validator(mode="after")
    def _words_are_muted(self) -> EditSelectedRangePayload:
        if self.words and self.action != "mute":
            raise ValueError("words goes with action mute")
        return self


class SuggestPendingEditPayload(BaseModel):
    track_id: str
    start: float = Field(allow_inf_nan=False)
    end: float = Field(allow_inf_nan=False)
    reason: str | None = None
    edit_type: Literal["remove", "mute"] = "remove"

    @model_validator(mode="after")
    def _end_after_start(self) -> SuggestPendingEditPayload:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self


class StageTimeRangeCutPayload(BaseModel):
    track_id: str
    start: float = Field(allow_inf_nan=False)
    end: float = Field(allow_inf_nan=False)
    reason: str | None = None
    review_required: bool = True
    use_inaudible_opt: bool | None = None


class StageTextMatchCutPayload(BaseModel):
    query: str
    track_id: str | None = None
    speaker: str | None = None
    match_all: bool = False
    review_required: bool = True
    use_inaudible_opt: bool | None = None


class StageUtteranceCutPayload(BaseModel):
    utterance_index: int
    expected_text: str | None = Field(default=None, description=EXPECTED_TEXT_DESCRIPTION)
    review_required: bool = True
    use_inaudible_opt: bool | None = None


class StageWordsCutPayload(BaseModel):
    track_id: str
    start_word_index: int
    end_word_index: int
    source_id: str | None = None
    expected_text: str | None = Field(default=None, description=EXPECTED_TEXT_DESCRIPTION)
    review_required: bool = True
    use_inaudible_opt: bool | None = None


class ApproveEditsCommand(DocumentCommandEnvelope):
    type: Literal["ApproveEdits"] = "ApproveEdits"
    payload: ApproveEditsPayload


class ApplySuggestedActionsCommand(DocumentCommandEnvelope):
    type: Literal["ApplySuggestedActions"] = "ApplySuggestedActions"
    payload: ApplySuggestedActionsPayload


class RejectEditsCommand(DocumentCommandEnvelope):
    type: Literal["RejectEdits"] = "RejectEdits"
    payload: RejectEditsPayload


class UpdatePendingEditCommand(DocumentCommandEnvelope):
    type: Literal["UpdatePendingEdit"] = "UpdatePendingEdit"
    payload: UpdatePendingEditPayload


class RestoreAppliedEditCommand(DocumentCommandEnvelope):
    type: Literal["RestoreAppliedEdit"] = "RestoreAppliedEdit"
    payload: RestoreAppliedEditPayload


class EditSelectedRangeCommand(DocumentCommandEnvelope):
    type: Literal["EditSelectedRange"] = "EditSelectedRange"
    payload: EditSelectedRangePayload


class SuggestPendingEditCommand(DocumentCommandEnvelope):
    type: Literal["SuggestPendingEdit"] = "SuggestPendingEdit"
    payload: SuggestPendingEditPayload


class StageTimeRangeCutCommand(DocumentCommandEnvelope):
    type: Literal["StageTimeRangeCut"] = "StageTimeRangeCut"
    payload: StageTimeRangeCutPayload


class StageTextMatchCutCommand(DocumentCommandEnvelope):
    type: Literal["StageTextMatchCut"] = "StageTextMatchCut"
    payload: StageTextMatchCutPayload


class StageUtteranceCutCommand(DocumentCommandEnvelope):
    type: Literal["StageUtteranceCut"] = "StageUtteranceCut"
    payload: StageUtteranceCutPayload


class StageWordsCutCommand(DocumentCommandEnvelope):
    type: Literal["StageWordsCut"] = "StageWordsCut"
    payload: StageWordsCutPayload
