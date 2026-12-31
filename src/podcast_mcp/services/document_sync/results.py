"""Typed result shapes for ``podcast_mcp.services.document_sync``."""

from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.services.session_sync import ClientRole

DocumentCommandType = Literal[
    "AddComment",
    "UpdateComment",
    "ResolveComment",
    "DeleteComment",
    "AddReply",
    "SetActionDone",
    "AddAction",
    "UndoHistory",
    "RedoHistory",
    "RestoreHistory",
    "SaveSnapshot",
    "RenameSnapshot",
    "DeleteSnapshot",
    "UndeleteSnapshot",
    "ApproveEdits",
    "RejectEdits",
    "ApplySuggestedActions",
    "UpdatePendingEdit",
    "RestoreAppliedEdit",
    "RestoreClipBleed",
    "SetClipFade",
    "SetClipsFade",
    "SetClipGain",
    "SetClipsGain",
    "SetClipAutoReduction",
    "SetJoinFadeLimit",
    "TrimClipEdge",
    "RollClipJoin",
    "SetJoinMode",
    "SetClipJoin",
    "ApplyFadeRecommendations",
    "ApplyFadeRecommendationList",
    "SetEffectBypass",
    "AddEffect",
    "ChangeEffect",
    "ReconcileTranscript",
    "SuppressBleed",
    "SuppressLowAudibility",
    "RemoveEffect",
    "ReplaceTranscriptMatches",
    "CorrectTranscriptWord",
    "ApplyTranscriptCleanup",
    "VerifyTranscript",
    "PrecorrectTranscript",
    "ApplyWordList",
    "CorrectTranscriptPhrase",
    "SetTranscriptWordSuppressed",
    "SetTranscriptWordAutomatic",
    "SetTranscriptWordsIgnored",
    "SetTranscriptWordTiming",
    "LabelSpeakerWindow",
    "AddChapter",
    "UpdateChapter",
    "DeleteChapter",
    "ProposeChapter",
    "SetFeedField",
    "ClearFeedField",
    "SetFeedShow",
    "SetDeliverSkip",
    "AddSocialClip",
    "ProposeSocialClips",
    "ApproveSocialClips",
    "RejectSocialClips",
    "UpdateSocialClip",
    "UpdateSocialClipDetails",
    "DeleteSocialClip",
    "SetEnvelope",
    "ApplyDucking",
    "ProposeDucking",
    "ProposeEnvelope",
    "EditSelectedRange",
    "SuggestPendingEdit",
    "StageTimeRangeCut",
    "StageTextMatchCut",
    "StageUtteranceCut",
    "StageWordsCut",
    "SplitAtTime",
    "DeleteClip",
    "DuplicateSegment",
    "MoveSegment",
    "InsertGap",
    "InsertSegment",
    "UpdateSegment",
    "FillRoomTone",
    "ExtractRoomToneBed",
    "ClearExtractedRoomToneBed",
    "ReplaceRoomToneBed",
    "KeepRoomToneBed",
    "StampReviewGate",
    "SetTranscriptVocabulary",
    "AddGlossaryEntry",
    "RemoveGlossaryEntry",
    "SetExpectedSpeakerCount",
    "DebleedTracks",
    "SetTrackDebleed",
    "RunPipeline",
    "ApplySpeakerPlan",
    "SplitSpeakers",
    "MoveLaneSpan",
    "MergeSpeakerLane",
    "SetActiveReviewVersion",
    "WriteFeed",
    "ExportTranscript",
    "ExportSocialClips",
    "ExportAudio",
    "ExportPart",
    "ExportVideo",
    "TransferOriginals",
    "ClearReviewApproval",
    "AssignRecordTrack",
    "OpenNetworkViewer",
    "SetProgramMode",
    "SetDirectorParams",
    "SetCameraWide",
    "SetCameraFollows",
    "SetCameraLabel",
    "PinShot",
    "UnpinShots",
    "SetShotAngle",
    "MarkShotsReviewed",
    "AddOverlay",
    "MoveOverlay",
    "TrimOverlay",
    "UpdateOverlay",
    "RemoveOverlay",
    "SetShotFraming",
    "SetCameraFraming",
    "AutoFrameShots",
    "SetCaptions",
    "SetVideoColors",
    "SetVideoFont",
    "SetOutputs",
    "ProposeCommand",
    "ApplyAutoEdits",
    "ProposeTighten",
    "ApplyEditPlan",
    "ShortenWordGaps",
    "StripSilence",
    "FadeJoins",
    "CrossfadeJoins",
    "MoveByText",
    "MoveClips",
    "PasteSegment",
    "CutRange",
    "RippleDeleteText",
    "RenameProject",
    "SetAgentReview",
    "SetRoomToneExtract",
    "SetRecordSessionName",
    "AcceptSessionSuggestion",
    "SkipSessionSuggestion",
    "SelectSessionTake",
    "AddTrack",
    "ImportMediaBatch",
    "SetTrackMedia",
    "SetTrackMeta",
    "SetTrackFader",
    "SetTrackMute",
    "RemoveTrack",
    "ReorderTrack",
]


class DocumentCommandRow(TypedDict):
    command_id: str
    client_id: str
    client_seq: int | None
    role: ClientRole
    type: DocumentCommandType
    payload: dict[str, Any]
    causation_id: str | None


class SpliceOp(TypedDict):
    index: int
    delete: int
    insert: str | list[Any]


class UtteranceTextLiteral(TypedDict):
    literal: str


class UtteranceTextSpan(TypedDict):
    row: int
    index: int
    count: int


class InsertedUtterance(TypedDict):
    header: dict[str, Any]
    text: UtteranceTextLiteral | UtteranceTextSpan


class ListDelta(TypedDict):
    before_count: int
    splices: list[SpliceOp]
    updates: list[dict[str, Any]]
    row_encoding: NotRequired[Literal["predecessor-spans"]]


class ProposeSocialClipsResult(TypedDict):
    proposed: int
    ids: list[str]


class ApproveSocialClipsResult(TypedDict):
    approved: int
    ids: list[str]


class RejectSocialClipsResult(TypedDict):
    rejected: int
    ids: list[str]


class DeleteSocialClipResult(TypedDict):
    deleted: int
    id: str


class SetEnvelopeResult(TypedDict):
    track_id: str
    count: int


class ProposePendingOpResult(TypedDict):
    """Result returned when proposing a reviewable chapter, ducking, or envelope edit."""

    decision_id: str
    operation: Literal["propose_chapter", "propose_ducking", "propose_envelope"]
    type: Literal["add_chapter", "apply_ducking", "set_envelope"]
    status: Literal["pending_review", "applied"]
    pending: bool
    decision: dict[str, Any]
    chapter: NotRequired[dict[str, Any]]
    plan_token: NotRequired[str | None]
    affected_tracks: NotRequired[list[str]]
    track_id: NotRequired[str]
    count: NotRequired[int]


class TranscriptReplacedResult(TypedDict):
    replaced: int


class CorrectTranscriptWordResult(TypedDict):
    track_id: str
    source_id: str | None
    word_index: int
    text: str


class CorrectTranscriptPhraseResult(TypedDict):
    track_id: str
    source_id: str | None
    start_word_index: int
    end_word_index: int
    text: str


class TranscriptCleanupResult(TypedDict):
    track_id: str
    applied: int


class TranscriptVerifiedResult(TypedDict):
    verified: int
