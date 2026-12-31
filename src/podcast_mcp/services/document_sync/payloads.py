"""The document command union, its parsing and payload validation.

Source of truth for HTTP, WS, host MCP, and guest remote MCP. The payload models live
in ``payloads_*.py`` and ``proposal_payloads.py`` beside this module. Export JSON Schema
via ``scripts/export_document_command_schema.py`` → ``schemas/document-commands.schema.json``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Annotated, Any, get_args
from uuid import uuid4

from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from podcast_mcp.segments.position import parse_placement, parse_position
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.errors import CODED_PAYLOAD_TYPES as _CODED_PAYLOAD_TYPES
from podcast_mcp.services.document_sync.errors import coded_payload_error as coded_payload_error
from podcast_mcp.services.document_sync.expected_file import expected_file_wire
from podcast_mcp.services.document_sync.payloads_bleed import (
    ReconcileTranscriptCommand as ReconcileTranscriptCommand,
)
from podcast_mcp.services.document_sync.payloads_bleed import (
    ReconcileTranscriptPayload as ReconcileTranscriptPayload,
)
from podcast_mcp.services.document_sync.payloads_bleed import (
    RestoreClipBleedCommand as RestoreClipBleedCommand,
)
from podcast_mcp.services.document_sync.payloads_bleed import (
    RestoreClipBleedPayload as RestoreClipBleedPayload,
)
from podcast_mcp.services.document_sync.payloads_bleed import (
    SetClipAutoReductionCommand as SetClipAutoReductionCommand,
)
from podcast_mcp.services.document_sync.payloads_bleed import (
    SetClipAutoReductionPayload as SetClipAutoReductionPayload,
)
from podcast_mcp.services.document_sync.payloads_clips import (
    ApplyFadeRecommendationListCommand,
    ApplyFadeRecommendationsCommand,
    RollClipJoinCommand,
    SetClipFadeCommand,
    SetClipGainCommand,
    SetClipJoinCommand,
    SetClipsFadeCommand,
    SetClipsGainCommand,
    SetJoinFadeLimitCommand,
    SetJoinModeCommand,
    TrimClipEdgeCommand,
)
from podcast_mcp.services.document_sync.payloads_comments import (
    AddActionCommand,
    AddCommentCommand,
    AddReplyCommand,
    DeleteCommentCommand,
    ResolveCommentCommand,
    SetActionDoneCommand,
    UpdateCommentCommand,
)
from podcast_mcp.services.document_sync.payloads_deliver import (
    ClearFeedFieldCommand as ClearFeedFieldCommand,
)
from podcast_mcp.services.document_sync.payloads_deliver import (
    ClearFeedFieldPayload as ClearFeedFieldPayload,
)
from podcast_mcp.services.document_sync.payloads_deliver import (
    SetDeliverSkipCommand as SetDeliverSkipCommand,
)
from podcast_mcp.services.document_sync.payloads_deliver import (
    SetDeliverSkipPayload as SetDeliverSkipPayload,
)
from podcast_mcp.services.document_sync.payloads_deliver import (
    SetFeedFieldCommand as SetFeedFieldCommand,
)
from podcast_mcp.services.document_sync.payloads_deliver import (
    SetFeedFieldPayload as SetFeedFieldPayload,
)
from podcast_mcp.services.document_sync.payloads_deliver import (
    SetFeedShowCommand as SetFeedShowCommand,
)
from podcast_mcp.services.document_sync.payloads_deliver import (
    SetFeedShowPayload as SetFeedShowPayload,
)
from podcast_mcp.services.document_sync.payloads_held_tools import HeldToolCommand
from podcast_mcp.services.document_sync.payloads_history import (
    HistoryCommandBody as HistoryCommandBody,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    AddChapterCommand as AddChapterCommand,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    AddChapterPayload as AddChapterPayload,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    AddSocialClipCommand as AddSocialClipCommand,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    AddSocialClipPayload as AddSocialClipPayload,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    ApproveSocialClipsCommand as ApproveSocialClipsCommand,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    ApproveSocialClipsPayload as ApproveSocialClipsPayload,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    DeleteChapterCommand as DeleteChapterCommand,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    DeleteChapterPayload as DeleteChapterPayload,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    DeleteSocialClipCommand as DeleteSocialClipCommand,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    DeleteSocialClipPayload as DeleteSocialClipPayload,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    ProposeSocialClipsCommand as ProposeSocialClipsCommand,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    ProposeSocialClipsPayload as ProposeSocialClipsPayload,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    RejectSocialClipsCommand as RejectSocialClipsCommand,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    RejectSocialClipsPayload as RejectSocialClipsPayload,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    UpdateChapterCommand as UpdateChapterCommand,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    UpdateChapterPayload as UpdateChapterPayload,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    UpdateSocialClipCommand as UpdateSocialClipCommand,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    UpdateSocialClipDetailsCommand as UpdateSocialClipDetailsCommand,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    UpdateSocialClipDetailsPayload as UpdateSocialClipDetailsPayload,
)
from podcast_mcp.services.document_sync.payloads_markers import (
    UpdateSocialClipPayload as UpdateSocialClipPayload,
)
from podcast_mcp.services.document_sync.payloads_media import (
    ImportMediaBatchCommand as ImportMediaBatchCommand,
)
from podcast_mcp.services.document_sync.payloads_media import (
    ImportMediaBatchPayload as ImportMediaBatchPayload,
)
from podcast_mcp.services.document_sync.payloads_pending_edits import (
    ApplySuggestedActionsCommand,
    ApproveEditsCommand,
    EditSelectedRangeCommand,
    RejectEditsCommand,
    RestoreAppliedEditCommand,
    StageTextMatchCutCommand,
    StageTimeRangeCutCommand,
    StageUtteranceCutCommand,
    StageWordsCutCommand,
    SuggestPendingEditCommand,
    UpdatePendingEditCommand,
)
from podcast_mcp.services.document_sync.payloads_proposals import ProposeCommandCommand
from podcast_mcp.services.document_sync.payloads_room_tone import (
    ClearExtractedRoomToneBedCommand as ClearExtractedRoomToneBedCommand,
)
from podcast_mcp.services.document_sync.payloads_room_tone import (
    ExtractRoomToneBedCommand as ExtractRoomToneBedCommand,
)
from podcast_mcp.services.document_sync.payloads_room_tone import (
    KeepRoomToneBedCommand as KeepRoomToneBedCommand,
)
from podcast_mcp.services.document_sync.payloads_room_tone import (
    ReplaceRoomToneBedCommand as ReplaceRoomToneBedCommand,
)
from podcast_mcp.services.document_sync.payloads_session import (
    AcceptSessionSuggestionCommand,
    RenameProjectCommand,
    SelectSessionTakeCommand,
    SetRecordSessionNameCommand,
    SkipSessionSuggestionCommand,
)
from podcast_mcp.services.document_sync.payloads_settings import (
    SetAgentReviewCommand,
    SetRoomToneExtractCommand,
)
from podcast_mcp.services.document_sync.payloads_text import MoveByTextCommand as MoveByTextCommand
from podcast_mcp.services.document_sync.payloads_text import MoveByTextPayload as MoveByTextPayload
from podcast_mcp.services.document_sync.payloads_text import (
    RippleDeleteTextCommand as RippleDeleteTextCommand,
)
from podcast_mcp.services.document_sync.payloads_text import (
    RippleDeleteTextPayload as RippleDeleteTextPayload,
)
from podcast_mcp.services.document_sync.payloads_timeline import (
    ApplyAutoEditsCommand,
    ApplyEditPlanCommand,
    CrossfadeJoinsCommand,
    CutRangeCommand,
    DeleteClipCommand,
    DuplicateSegmentCommand,
    FadeJoinsCommand,
    FillRoomToneCommand,
    InsertGapCommand,
    InsertSegmentCommand,
    MoveClipsCommand,
    MoveSegmentCommand,
    PasteSegmentCommand,
    ProposeTightenCommand,
    ShortenWordGapsCommand,
    SplitAtTimeCommand,
    StripSilenceCommand,
    UpdateSegmentCommand,
)
from podcast_mcp.services.document_sync.payloads_tracks import (
    AddEffectCommand,
    AddTrackCommand,
    ApplyDuckingCommand,
    ChangeEffectCommand,
    RemoveEffectCommand,
    RemoveTrackCommand,
    ReorderTrackCommand,
    SetEffectBypassCommand,
    SetEnvelopeCommand,
    SetTrackFaderCommand,
    SetTrackMediaCommand,
    SetTrackMetaCommand,
    SetTrackMuteCommand,
)
from podcast_mcp.services.document_sync.payloads_transcript import (
    ApplyTranscriptCleanupCommand,
    CorrectTranscriptPhraseCommand,
    CorrectTranscriptWordCommand,
    LabelSpeakerWindowCommand,
    PrecorrectTranscriptCommand,
    ReplaceTranscriptMatchesCommand,
    SetTranscriptWordAutomaticCommand,
    SetTranscriptWordsIgnoredCommand,
    SetTranscriptWordSuppressedCommand,
    SetTranscriptWordTimingCommand,
    SuppressBleedCommand,
    SuppressLowAudibilityCommand,
    VerifyTranscriptCommand,
)
from podcast_mcp.services.document_sync.payloads_video import VideoCommand
from podcast_mcp.services.document_sync.payloads_word_list import ApplyWordListCommand
from podcast_mcp.services.document_sync.proposal_payloads import (
    DocumentCommandEnvelope as DocumentCommandEnvelope,
)
from podcast_mcp.services.document_sync.proposal_payloads import (
    ExpectedEnvelopePoint as ExpectedEnvelopePoint,
)
from podcast_mcp.services.document_sync.proposal_payloads import (
    ProposeChapterCommand as ProposeChapterCommand,
)
from podcast_mcp.services.document_sync.proposal_payloads import (
    ProposeChapterPayload as ProposeChapterPayload,
)
from podcast_mcp.services.document_sync.proposal_payloads import (
    ProposeDuckingCommand as ProposeDuckingCommand,
)
from podcast_mcp.services.document_sync.proposal_payloads import (
    ProposeDuckingPayload as ProposeDuckingPayload,
)
from podcast_mcp.services.document_sync.proposal_payloads import (
    ProposeEnvelopeCommand as ProposeEnvelopeCommand,
)
from podcast_mcp.services.document_sync.proposal_payloads import (
    ProposeEnvelopePayload as ProposeEnvelopePayload,
)
from podcast_mcp.services.document_sync.reviewable import REVIEWABLE_BY_DEFAULT
from podcast_mcp.util.coded_error import CodedValueError


def _coerce_insert_segment(payload: Mapping[str, Any] | None) -> Mapping[str, Any] | None:
    """Parse ``at``, ``version`` and ``placement`` with the segment error codes, before pydantic."""
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    if "at" in out:
        out["at"] = parse_position(out["at"])
    version = out.get("version")
    if version is not None and (
        isinstance(version, bool) or not isinstance(version, int) or version < 1
    ):
        raise CodedValueError(
            f"{version!r} is not a segment version. Use a whole number from 1.",
            code="segment_version_invalid",
        )
    if "placement" in out:
        out["placement"] = parse_placement(out["placement"])
    return out


DocumentCommandBody = Annotated[
    AddCommentCommand
    | UpdateCommentCommand
    | ResolveCommentCommand
    | DeleteCommentCommand
    | AddReplyCommand
    | SetActionDoneCommand
    | AddActionCommand
    | HistoryCommandBody
    | ApproveEditsCommand
    | RejectEditsCommand
    | ApplySuggestedActionsCommand
    | UpdatePendingEditCommand
    | RestoreAppliedEditCommand
    | RestoreClipBleedCommand
    | SetClipFadeCommand
    | SetClipsFadeCommand
    | SetClipGainCommand
    | SetClipsGainCommand
    | SetClipAutoReductionCommand
    | SetJoinFadeLimitCommand
    | TrimClipEdgeCommand
    | RollClipJoinCommand
    | SetJoinModeCommand
    | SetClipJoinCommand
    | ApplyFadeRecommendationsCommand
    | ApplyFadeRecommendationListCommand
    | SetEffectBypassCommand
    | AddEffectCommand
    | ChangeEffectCommand
    | ReconcileTranscriptCommand
    | SuppressBleedCommand
    | SuppressLowAudibilityCommand
    | RemoveEffectCommand
    | ReplaceTranscriptMatchesCommand
    | CorrectTranscriptWordCommand
    | ApplyTranscriptCleanupCommand
    | VerifyTranscriptCommand
    | PrecorrectTranscriptCommand
    | ApplyWordListCommand
    | CorrectTranscriptPhraseCommand
    | SetTranscriptWordSuppressedCommand
    | SetTranscriptWordAutomaticCommand
    | SetTranscriptWordsIgnoredCommand
    | SetTranscriptWordTimingCommand
    | LabelSpeakerWindowCommand
    | AddChapterCommand
    | UpdateChapterCommand
    | DeleteChapterCommand
    | ProposeChapterCommand
    | SetFeedFieldCommand
    | ClearFeedFieldCommand
    | SetFeedShowCommand
    | SetDeliverSkipCommand
    | AddSocialClipCommand
    | ProposeSocialClipsCommand
    | ApproveSocialClipsCommand
    | RejectSocialClipsCommand
    | UpdateSocialClipCommand
    | UpdateSocialClipDetailsCommand
    | DeleteSocialClipCommand
    | SetEnvelopeCommand
    | ApplyDuckingCommand
    | ProposeDuckingCommand
    | ProposeEnvelopeCommand
    | EditSelectedRangeCommand
    | SuggestPendingEditCommand
    | StageTimeRangeCutCommand
    | StageTextMatchCutCommand
    | StageUtteranceCutCommand
    | StageWordsCutCommand
    | SplitAtTimeCommand
    | DeleteClipCommand
    | DuplicateSegmentCommand
    | MoveSegmentCommand
    | InsertGapCommand
    | InsertSegmentCommand
    | UpdateSegmentCommand
    | FillRoomToneCommand
    | ExtractRoomToneBedCommand
    | ClearExtractedRoomToneBedCommand
    | ReplaceRoomToneBedCommand
    | KeepRoomToneBedCommand
    | VideoCommand
    | HeldToolCommand
    | SetAgentReviewCommand
    | SetRoomToneExtractCommand
    | ProposeCommandCommand
    | ApplyAutoEditsCommand
    | ProposeTightenCommand
    | ApplyEditPlanCommand
    | ShortenWordGapsCommand
    | StripSilenceCommand
    | FadeJoinsCommand
    | CrossfadeJoinsCommand
    | MoveByTextCommand
    | MoveClipsCommand
    | PasteSegmentCommand
    | CutRangeCommand
    | RippleDeleteTextCommand
    | RenameProjectCommand
    | SetRecordSessionNameCommand
    | AcceptSessionSuggestionCommand
    | SkipSessionSuggestionCommand
    | SelectSessionTakeCommand
    | AddTrackCommand
    | ImportMediaBatchCommand
    | SetTrackMediaCommand
    | SetTrackMetaCommand
    | SetTrackFaderCommand
    | SetTrackMuteCommand
    | RemoveTrackCommand
    | ReorderTrackCommand,
    Field(discriminator="type"),
]


DOCUMENT_COMMAND_ADAPTER: TypeAdapter[Any] = TypeAdapter(DocumentCommandBody)


def document_command_json_schema() -> Mapping[str, Any]:
    """JSON Schema for the discriminated document command body (MCP + check-in)."""
    return {"type": "object", **DOCUMENT_COMMAND_ADAPTER.json_schema()}


def parse_document_command_body(data: dict[str, Any] | BaseModel) -> Any:
    """Validate wire data into a typed DocumentCommandBody instance."""
    if isinstance(data, BaseModel):
        return DOCUMENT_COMMAND_ADAPTER.validate_python(data.model_dump())
    return DOCUMENT_COMMAND_ADAPTER.validate_python(data)


def document_command_from_body(body: Any) -> DocumentCommand:
    """Convert a validated envelope into the internal DocumentCommand dataclass."""
    payload = body.payload.model_dump(mode="python")
    # PasteExtract / dict extracts → plain dicts for handlers.
    if "extracts" in payload and isinstance(payload["extracts"], list):
        payload["extracts"] = [
            e if isinstance(e, dict) else e.model_dump() if hasattr(e, "model_dump") else dict(e)
            for e in payload["extracts"]
        ]
    for key in ("join_in_mode", "mode"):
        if key in payload and hasattr(payload[key], "value"):
            payload[key] = payload[key].value
    return DocumentCommand(
        type=body.type,
        payload=payload,
        client_id=body.client_id,
        role=body.role,
        client_seq=body.client_seq,
        command_id=body.command_id or uuid4().hex,
        causation_id=body.causation_id,
        expected_file=expected_file_wire(body.expected_file),
    )


def parse_document_command(
    data: dict[str, Any],
    *,
    defaults: dict[str, Any] | None = None,
) -> DocumentCommand:
    """Validate *data* (merged with *defaults*) and return DocumentCommand."""
    merged = {**(defaults or {}), **data}
    if "payload" not in merged:
        merged["payload"] = {}
    if "client_id" not in merged:
        merged["client_id"] = "anonymous"
    body = parse_document_command_body(merged)
    return document_command_from_body(body)


# Payload model per command type, read off the discriminated envelope union.
PAYLOAD_MODELS: dict[str, type[BaseModel]] = {
    get_args(member.model_fields["type"].annotation)[0]: member.model_fields["payload"].annotation
    for member in get_args(get_args(DocumentCommandBody)[0])
}


def validate_payload(command_type: str, payload: Mapping[str, Any] | None) -> Mapping[str, Any]:
    """Validate a payload dict for a known command type; return dumped dict."""
    model = PAYLOAD_MODELS.get(command_type)
    if model is None:
        raise CodedValueError(
            f"unknown document command: {command_type}", code="document_command_unknown"
        )
    raw: Mapping[str, Any] | None = payload
    if command_type == "InsertSegment":
        raw = _coerce_insert_segment(payload)
    try:
        validated = model.model_validate(raw or {})
    except ValidationError as exc:
        if command_type not in _CODED_PAYLOAD_TYPES:
            raise
        raise coded_payload_error(command_type, exc) from exc
    out = validated.model_dump(mode="python")
    if (
        command_type in REVIEWABLE_BY_DEFAULT
        and "review_required" not in validated.model_fields_set
    ):
        out.pop("review_required", None)
    if "extracts" in out and isinstance(out["extracts"], list):
        out["extracts"] = [
            e if isinstance(e, dict) else e.model_dump() if hasattr(e, "model_dump") else dict(e)
            for e in out["extracts"]
        ]
    if command_type == "InsertSegment":
        if out.get("placement") == "ripple":
            del out["placement"]
        if out.get("expected_revision") is None:
            out.pop("expected_revision", None)
    for key in ("join_in_mode", "mode"):
        if key in out and hasattr(out[key], "value"):
            out[key] = out[key].value
    return out
