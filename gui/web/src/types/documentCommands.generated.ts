/** Generated from schemas/document-commands.schema.json — do not edit by hand. Run `make schema-export`. */

export type DocumentCommandType =
  | "AcceptSessionSuggestion"
  | "AddAction"
  | "AddChapter"
  | "AddComment"
  | "AddEffect"
  | "AddGlossaryEntry"
  | "AddOverlay"
  | "AddReply"
  | "AddSocialClip"
  | "AddTrack"
  | "ApplyAutoEdits"
  | "ApplyDucking"
  | "ApplyEditPlan"
  | "ApplyFadeRecommendationList"
  | "ApplyFadeRecommendations"
  | "ApplySpeakerPlan"
  | "ApplySuggestedActions"
  | "ApplyTranscriptCleanup"
  | "ApplyWordList"
  | "ApproveEdits"
  | "ApproveSocialClips"
  | "AssignRecordTrack"
  | "AutoFrameShots"
  | "ChangeEffect"
  | "ClearExtractedRoomToneBed"
  | "ClearFeedField"
  | "ClearReviewApproval"
  | "CorrectTranscriptPhrase"
  | "CorrectTranscriptWord"
  | "CrossfadeJoins"
  | "CutRange"
  | "DebleedTracks"
  | "DeleteChapter"
  | "DeleteClip"
  | "DeleteComment"
  | "DeleteSnapshot"
  | "DeleteSocialClip"
  | "DuplicateSegment"
  | "EditSelectedRange"
  | "ExportAudio"
  | "ExportPart"
  | "ExportSocialClips"
  | "ExportTranscript"
  | "ExportVideo"
  | "ExtractRoomToneBed"
  | "FadeJoins"
  | "FillRoomTone"
  | "ImportMediaBatch"
  | "InsertGap"
  | "InsertSegment"
  | "KeepRoomToneBed"
  | "LabelSpeakerWindow"
  | "MarkShotsReviewed"
  | "MergeSpeakerLane"
  | "MoveByText"
  | "MoveClips"
  | "MoveLaneSpan"
  | "MoveOverlay"
  | "MoveSegment"
  | "OpenNetworkViewer"
  | "PasteSegment"
  | "PinShot"
  | "PrecorrectTranscript"
  | "ProposeChapter"
  | "ProposeCommand"
  | "ProposeDucking"
  | "ProposeEnvelope"
  | "ProposeSocialClips"
  | "ProposeTighten"
  | "ReconcileTranscript"
  | "RedoHistory"
  | "RejectEdits"
  | "RejectSocialClips"
  | "RemoveEffect"
  | "RemoveGlossaryEntry"
  | "RemoveOverlay"
  | "RemoveTrack"
  | "RenameProject"
  | "RenameSnapshot"
  | "ReorderTrack"
  | "ReplaceRoomToneBed"
  | "ReplaceTranscriptMatches"
  | "ResolveComment"
  | "RestoreAppliedEdit"
  | "RestoreClipBleed"
  | "RestoreHistory"
  | "RippleDeleteText"
  | "RollClipJoin"
  | "RunPipeline"
  | "SaveSnapshot"
  | "SelectSessionTake"
  | "SetActionDone"
  | "SetActiveReviewVersion"
  | "SetAgentReview"
  | "SetCameraFollows"
  | "SetCameraFraming"
  | "SetCameraLabel"
  | "SetCameraWide"
  | "SetCaptions"
  | "SetClipAutoReduction"
  | "SetClipFade"
  | "SetClipGain"
  | "SetClipJoin"
  | "SetClipsFade"
  | "SetClipsGain"
  | "SetDeliverSkip"
  | "SetDirectorParams"
  | "SetEffectBypass"
  | "SetEnvelope"
  | "SetExpectedSpeakerCount"
  | "SetFeedField"
  | "SetFeedShow"
  | "SetJoinFadeLimit"
  | "SetJoinMode"
  | "SetOutputs"
  | "SetProgramMode"
  | "SetRecordSessionName"
  | "SetRoomToneExtract"
  | "SetShotAngle"
  | "SetShotFraming"
  | "SetTrackDebleed"
  | "SetTrackFader"
  | "SetTrackMedia"
  | "SetTrackMeta"
  | "SetTrackMute"
  | "SetTranscriptVocabulary"
  | "SetTranscriptWordAutomatic"
  | "SetTranscriptWordSuppressed"
  | "SetTranscriptWordTiming"
  | "SetTranscriptWordsIgnored"
  | "SetVideoColors"
  | "SetVideoFont"
  | "ShortenWordGaps"
  | "SkipSessionSuggestion"
  | "SplitAtTime"
  | "SplitSpeakers"
  | "StageTextMatchCut"
  | "StageTimeRangeCut"
  | "StageUtteranceCut"
  | "StageWordsCut"
  | "StampReviewGate"
  | "StripSilence"
  | "SuggestPendingEdit"
  | "SuppressBleed"
  | "SuppressLowAudibility"
  | "TransferOriginals"
  | "TrimClipEdge"
  | "TrimOverlay"
  | "UndeleteSnapshot"
  | "UndoHistory"
  | "UnpinShots"
  | "UpdateChapter"
  | "UpdateComment"
  | "UpdateOverlay"
  | "UpdatePendingEdit"
  | "UpdateSegment"
  | "UpdateSocialClip"
  | "UpdateSocialClipDetails"
  | "VerifyTranscript"
  | "WriteFeed";

/** Wire names, so a call site spells `DocumentCommand.MoveClips`, never a string. */
export const DocumentCommand = {
  AcceptSessionSuggestion: "AcceptSessionSuggestion",
  AddAction: "AddAction",
  AddChapter: "AddChapter",
  AddComment: "AddComment",
  AddEffect: "AddEffect",
  AddGlossaryEntry: "AddGlossaryEntry",
  AddOverlay: "AddOverlay",
  AddReply: "AddReply",
  AddSocialClip: "AddSocialClip",
  AddTrack: "AddTrack",
  ApplyAutoEdits: "ApplyAutoEdits",
  ApplyDucking: "ApplyDucking",
  ApplyEditPlan: "ApplyEditPlan",
  ApplyFadeRecommendationList: "ApplyFadeRecommendationList",
  ApplyFadeRecommendations: "ApplyFadeRecommendations",
  ApplySpeakerPlan: "ApplySpeakerPlan",
  ApplySuggestedActions: "ApplySuggestedActions",
  ApplyTranscriptCleanup: "ApplyTranscriptCleanup",
  ApplyWordList: "ApplyWordList",
  ApproveEdits: "ApproveEdits",
  ApproveSocialClips: "ApproveSocialClips",
  AssignRecordTrack: "AssignRecordTrack",
  AutoFrameShots: "AutoFrameShots",
  ChangeEffect: "ChangeEffect",
  ClearExtractedRoomToneBed: "ClearExtractedRoomToneBed",
  ClearFeedField: "ClearFeedField",
  ClearReviewApproval: "ClearReviewApproval",
  CorrectTranscriptPhrase: "CorrectTranscriptPhrase",
  CorrectTranscriptWord: "CorrectTranscriptWord",
  CrossfadeJoins: "CrossfadeJoins",
  CutRange: "CutRange",
  DebleedTracks: "DebleedTracks",
  DeleteChapter: "DeleteChapter",
  DeleteClip: "DeleteClip",
  DeleteComment: "DeleteComment",
  DeleteSnapshot: "DeleteSnapshot",
  DeleteSocialClip: "DeleteSocialClip",
  DuplicateSegment: "DuplicateSegment",
  EditSelectedRange: "EditSelectedRange",
  ExportAudio: "ExportAudio",
  ExportPart: "ExportPart",
  ExportSocialClips: "ExportSocialClips",
  ExportTranscript: "ExportTranscript",
  ExportVideo: "ExportVideo",
  ExtractRoomToneBed: "ExtractRoomToneBed",
  FadeJoins: "FadeJoins",
  FillRoomTone: "FillRoomTone",
  ImportMediaBatch: "ImportMediaBatch",
  InsertGap: "InsertGap",
  InsertSegment: "InsertSegment",
  KeepRoomToneBed: "KeepRoomToneBed",
  LabelSpeakerWindow: "LabelSpeakerWindow",
  MarkShotsReviewed: "MarkShotsReviewed",
  MergeSpeakerLane: "MergeSpeakerLane",
  MoveByText: "MoveByText",
  MoveClips: "MoveClips",
  MoveLaneSpan: "MoveLaneSpan",
  MoveOverlay: "MoveOverlay",
  MoveSegment: "MoveSegment",
  OpenNetworkViewer: "OpenNetworkViewer",
  PasteSegment: "PasteSegment",
  PinShot: "PinShot",
  PrecorrectTranscript: "PrecorrectTranscript",
  ProposeChapter: "ProposeChapter",
  ProposeCommand: "ProposeCommand",
  ProposeDucking: "ProposeDucking",
  ProposeEnvelope: "ProposeEnvelope",
  ProposeSocialClips: "ProposeSocialClips",
  ProposeTighten: "ProposeTighten",
  ReconcileTranscript: "ReconcileTranscript",
  RedoHistory: "RedoHistory",
  RejectEdits: "RejectEdits",
  RejectSocialClips: "RejectSocialClips",
  RemoveEffect: "RemoveEffect",
  RemoveGlossaryEntry: "RemoveGlossaryEntry",
  RemoveOverlay: "RemoveOverlay",
  RemoveTrack: "RemoveTrack",
  RenameProject: "RenameProject",
  RenameSnapshot: "RenameSnapshot",
  ReorderTrack: "ReorderTrack",
  ReplaceRoomToneBed: "ReplaceRoomToneBed",
  ReplaceTranscriptMatches: "ReplaceTranscriptMatches",
  ResolveComment: "ResolveComment",
  RestoreAppliedEdit: "RestoreAppliedEdit",
  RestoreClipBleed: "RestoreClipBleed",
  RestoreHistory: "RestoreHistory",
  RippleDeleteText: "RippleDeleteText",
  RollClipJoin: "RollClipJoin",
  RunPipeline: "RunPipeline",
  SaveSnapshot: "SaveSnapshot",
  SelectSessionTake: "SelectSessionTake",
  SetActionDone: "SetActionDone",
  SetActiveReviewVersion: "SetActiveReviewVersion",
  SetAgentReview: "SetAgentReview",
  SetCameraFollows: "SetCameraFollows",
  SetCameraFraming: "SetCameraFraming",
  SetCameraLabel: "SetCameraLabel",
  SetCameraWide: "SetCameraWide",
  SetCaptions: "SetCaptions",
  SetClipAutoReduction: "SetClipAutoReduction",
  SetClipFade: "SetClipFade",
  SetClipGain: "SetClipGain",
  SetClipJoin: "SetClipJoin",
  SetClipsFade: "SetClipsFade",
  SetClipsGain: "SetClipsGain",
  SetDeliverSkip: "SetDeliverSkip",
  SetDirectorParams: "SetDirectorParams",
  SetEffectBypass: "SetEffectBypass",
  SetEnvelope: "SetEnvelope",
  SetExpectedSpeakerCount: "SetExpectedSpeakerCount",
  SetFeedField: "SetFeedField",
  SetFeedShow: "SetFeedShow",
  SetJoinFadeLimit: "SetJoinFadeLimit",
  SetJoinMode: "SetJoinMode",
  SetOutputs: "SetOutputs",
  SetProgramMode: "SetProgramMode",
  SetRecordSessionName: "SetRecordSessionName",
  SetRoomToneExtract: "SetRoomToneExtract",
  SetShotAngle: "SetShotAngle",
  SetShotFraming: "SetShotFraming",
  SetTrackDebleed: "SetTrackDebleed",
  SetTrackFader: "SetTrackFader",
  SetTrackMedia: "SetTrackMedia",
  SetTrackMeta: "SetTrackMeta",
  SetTrackMute: "SetTrackMute",
  SetTranscriptVocabulary: "SetTranscriptVocabulary",
  SetTranscriptWordAutomatic: "SetTranscriptWordAutomatic",
  SetTranscriptWordSuppressed: "SetTranscriptWordSuppressed",
  SetTranscriptWordTiming: "SetTranscriptWordTiming",
  SetTranscriptWordsIgnored: "SetTranscriptWordsIgnored",
  SetVideoColors: "SetVideoColors",
  SetVideoFont: "SetVideoFont",
  ShortenWordGaps: "ShortenWordGaps",
  SkipSessionSuggestion: "SkipSessionSuggestion",
  SplitAtTime: "SplitAtTime",
  SplitSpeakers: "SplitSpeakers",
  StageTextMatchCut: "StageTextMatchCut",
  StageTimeRangeCut: "StageTimeRangeCut",
  StageUtteranceCut: "StageUtteranceCut",
  StageWordsCut: "StageWordsCut",
  StampReviewGate: "StampReviewGate",
  StripSilence: "StripSilence",
  SuggestPendingEdit: "SuggestPendingEdit",
  SuppressBleed: "SuppressBleed",
  SuppressLowAudibility: "SuppressLowAudibility",
  TransferOriginals: "TransferOriginals",
  TrimClipEdge: "TrimClipEdge",
  TrimOverlay: "TrimOverlay",
  UndeleteSnapshot: "UndeleteSnapshot",
  UndoHistory: "UndoHistory",
  UnpinShots: "UnpinShots",
  UpdateChapter: "UpdateChapter",
  UpdateComment: "UpdateComment",
  UpdateOverlay: "UpdateOverlay",
  UpdatePendingEdit: "UpdatePendingEdit",
  UpdateSegment: "UpdateSegment",
  UpdateSocialClip: "UpdateSocialClip",
  UpdateSocialClipDetails: "UpdateSocialClipDetails",
  VerifyTranscript: "VerifyTranscript",
  WriteFeed: "WriteFeed",
} as const satisfies Record<DocumentCommandType, DocumentCommandType>;

export interface AcceptSessionSuggestionPayload {
  suggestion_id: string;
  take_index?: number | null;
  override_audio_checks?: boolean;
}

export interface AddActionPayload {
  comment_id: string;
  text: string;
}

export interface AddChapterPayload {
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
  time: number;
  title: string;
}

export interface AddCommentPayload {
  times_head_id?: string | null;
  timeline_spans?: Array<RangeInterval> | null;
  body: string;
  author: string;
  timeline_start: number;
  timeline_end?: number | null;
  track_ids?: Array<string> | null;
  action_texts?: Array<string> | null;
  edit_decision_id?: string | null;
}

export interface AddEffectPayload {
  track_id: string;
  preset?: string | null;
  effect?: string | null;
  params?: Record<string, unknown> | null;
}

export interface AddGlossaryEntryPayload {
  heard: string;
  corrected: string;
}

export interface AddOverlayPayload {
  /** broll plays a video clip, still shows an image, lower_third names a speaker. */
  kind: "broll" | "still" | "lower_third";
  /** The media source id for broll and still, the speaker or track id for lower_third. */
  ref: string;
  /** Timeline second the overlay starts. */
  start: number;
  /** Timeline second the overlay ends, after start. */
  end: number;
  /** Row. A higher row shows on top; one row holds one at a time. */
  z?: number;
  /** For each output aspect. A crop, or with whole all of the picture, black beside it. */
  framing?: Record<string, FramingBox> | null;
  /** Not for a lower third. true shows all of the picture in every aspect, with black beside it; false fills the frame and crops what is over. Without this and framing a still shows whole and b-roll fills the frame. */
  whole?: boolean | null;
  /** A media file inside the project folder. The same step adds it as source ref. */
  media_path?: string | null;
  /** B-roll only: the second of its clip it starts at. */
  source_start?: number | null;
  /** B-roll only: true plays its file's own sound too, on a track of its own that follows the b-roll. It is silent without this. */
  sound?: boolean | null;
  /** Lower third only: the name to show for the speaker's own. */
  name?: string | null;
  /** Lower third only: a smaller line under the name. */
  subtitle?: string | null;
  /** Lower third only: the side it stands on. Left if omitted. */
  align?: "left" | "center" | "right" | null;
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
}

export interface AddReplyPayload {
  times_head_id?: string | null;
  comment_id: string;
  body: string;
  author: string;
}

export interface AddSocialClipPayload {
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
  track_id: string;
  start: number;
  end: number;
  title?: string | null;
}

export interface AddTrackPayload {
  track_id?: string | null;
  label?: string | null;
  role?: string | null;
  speaker?: string | null;
}

export type ApplyAutoEditsPayload = Record<string, unknown>;

export interface ApplyDuckingPayload {
  /** Tracks whose volume is ducked. Omitted, every unmuted music track (a music segment lane included) and every other track holding a library segment marked duck-under-dialogue. A dialogue track is refused. */
  track_ids?: Array<string> | null;
  /** Dialogue tracks whose speech ducks the bed. Omitted, every unmuted dialogue track with a transcript. */
  dialogue_track_ids?: Array<string> | null;
  /** How far the bed dips under speech, in dB below its own level. Omitted, the project's mix.music_under_vo_db (-18 dB by default). 0 removes an earlier dip. */
  depth_db?: number | null;
  /** Seconds the bed takes to reach the dip, ending on the first word. */
  attack_sec?: number;
  /** Seconds the dip holds after the last word of a run; shorter pauses are bridged. */
  hold_sec?: number;
  /** Seconds the bed takes to come back to its level. */
  release_sec?: number;
  /** Least time the bed must sit at its level between two dips; closer dips merge. */
  min_gap_sec?: number;
  /** Speech shorter than this (a click, a breath word) does not duck the bed. */
  min_speech_sec?: number;
  /** The plan_token of a dry run. If the project changed so the plan differs, the command is a conflict and writes nothing. */
  expected_plan_token?: string | null;
  /** Plan only: nothing is written and no history entry is made. The reply carries plan_token; send it as expected_plan_token to apply exactly that plan. */
  dry_run?: boolean;
  /** On a dry run, include per-track speech_regions and envelope points; set false for summary-only previews (ignored when dry_run is false). */
  include_points?: boolean;
}

export interface ApplyEditPlanPayload {
  edits: Array<EditPlanEntry>;
  review_required?: boolean;
  use_inaudible_opt?: boolean | null;
}

export interface ApplyFadeRecommendationListPayload {
  recommendations: Array<Record<string, unknown>>;
}

export interface ApplyFadeRecommendationsPayload {
  track_id?: string | null;
}

export interface ApplySpeakerPlanPayload {
  kind: "gate" | "attribute";
  /** The sha256 of the stored plan. */
  plan_digest: string;
  /** What the plan changes, by track name. */
  counts: PlanCounts;
}

export interface ApplySuggestedActionsPayload {
  /** Narrow the batch to these pending sounds (for one sound, a single Lower from its Review row); omit for every pending tighten proposal. */
  ids?: Array<string> | null;
  /** Decision id to the action to use instead of its suggested one. */
  overrides?: Record<string, "cut" | "shorten" | "lower" | "leave">;
  /** Change sounds of the batch just applied: step back to before it (it must be the latest edit) and apply it again with `overrides` on top of its actions, as one undo step. Takes no `ids`. */
  revise?: boolean;
  /** Apply even if the automatic audio-quality and cut-position checks would hold this edit (a mid-word or harsh cut the owner wants anyway). Allowed for any caller that may run the command; the history entry and applied edits record who overrode and through which surface. */
  override_audio_checks?: boolean;
  /** Bulk guard: a cut or shorten over a transcript word below the unsure line (`analysis.unsure_word_confidence`) is not applied. It stays pending and is named in `held` and `held_unsure`; every other sound is applied as one history step, and when all are held nothing is saved. The server checks the saved words at apply time, not a list the client sends. The CLI and MCP send it for the all-suggested path and for several ids (not on revise); naming one id does not. No Studio verb sends it yet. Every guest apply behaves as if it were true. */
  skip_unsure?: boolean;
}

export interface ApplyTranscriptCleanupPayload {
  track_id: string;
  words?: Array<WordCorrectionItem> | null;
  phrases?: Array<PhraseCorrectionItem> | null;
}

export interface ApplyWordListPayload {
  /** Plan only: nothing is written and no history entry is made. The reply carries plan_token; send it as expected_plan_token to apply exactly that plan. */
  dry_run?: boolean;
  expected_plan_token?: string | null;
}

export interface ApproveEditsPayload {
  ids: Array<string>;
  /** Approve all: a cut that cannot apply safely (another speaker is talking there, say) stays pending and is reported in `held`; every other edit applies. A cut that would cut other speech also stays pending: the reply is reported with its speech evidence. Trusted interactive intent or `override_audio_checks` overrides that acoustic hold. Without `hold_blocked`, one held cut refuses the whole batch. */
  hold_blocked?: boolean;
  /** Apply even if the automatic audio-quality and cut-position checks would hold this edit (a mid-word or harsh cut the owner wants anyway). Allowed for any caller that may run the command; the history entry and applied edits record who overrode and through which surface. */
  override_audio_checks?: boolean;
  /** Bulk guard: a pending cut that covers a transcript word below the unsure line (`analysis.unsure_word_confidence`) is not applied. It stays pending and is reported in `held` with reason `unsure_word`; every other edit applies as one history step. The server checks the saved words at approval time, not a list the client sends. The CLI approve-all sends it; approving one cut by name does not. The Studio Review Queue's Cut all sends it. A guest's multi-edit approve always behaves as if it were true. */
  skip_unsure?: boolean;
}

/** Approve social clip candidates by id in one undo step. */
export interface ApproveSocialClipsPayload {
  ids: Array<string>;
}

/** The plan the host reads; it must still be the plan when it runs. */
export interface AssignRecordTrackPayload {
  session_id: string;
  participant_id: string;
  person: string;
  /** An existing track id, or new. */
  track: string;
  from_track_id: string;
  from_track: string;
  to_track_id: string;
  to_track: string;
  /** True moves takes; false only stores the choice. */
  staged: boolean;
  /** The replace suggestion's covered track moves too. */
  follows: boolean;
}

export interface AutoFrameShotsPayload {
  /** The shape that all of the crops are for. */
  aspect: "16:9" | "9:16" | "1:1";
  /** The shots to change. None is pinned by it. One that is gone, or shows another camera or crop by now, is newer and stays as it is (newer_shot_ids). */
  shots?: Array<FoundShotCrop>;
  /** Cameras without a crop for the shape. One that has one by now keeps it. */
  cameras?: Array<FoundCameraCrop>;
}

export interface BleedRestoreTarget {
  track_id: string;
  occurrence_kind: "explicit" | "implicit";
  clip: Clip;
  kind: "late_gate" | "bleed_mute:off_speaker";
  region: SourceSpan;
  mapping_revision?: "editorial-source-v1";
  media_seal: string;
  source_sha256: string;
  dependencies_digest: string;
  plan_digest: string;
  expected_head_id: string;
}

export interface ChangeEffectPayload {
  track_id: string;
  effect_index: number;
  /** Name of the effect at effect_index when it was picked. If another one is there now, the only one with this name and effect_params is changed, else effect_changed. */
  effect: string;
  /** All its settings when it was picked, as listed for the track. */
  effect_params: Record<string, unknown>;
  /** The settings to change. Others stay; null puts one back to its default. */
  params?: Record<string, unknown> | null;
  /** Its new place in the chain, counted from 0. Left out, it stays. */
  to_index?: number | null;
}

export interface ClearExtractedRoomToneBedPayload {
  /** The track to take its extracted room-tone bed off. A recorded or assigned bed is never removed. */
  track_id: string;
}

/** Drop an episode's pin so the listing value goes back to automatic. */
export interface ClearFeedFieldPayload {
  key: string;
  /** What the listing showed before this edit. If someone set or cleared the value since, the edit is refused with feed_field_changed and nothing changes. */
  expected?: FeedFieldBaseline | null;
}

export interface ClearReviewApprovalPayload {
  approvals: Array<PinnedApproval>;
}

export interface Clip {
  id: string;
  track_id: string;
  source_start: number;
  source_end: number;
  timeline_start: number;
  source_id?: string | null;
  fade_in_ms?: number;
  fade_out_ms?: number;
  fade_in_curve?: FadeCurve;
  fade_out_curve?: FadeCurve;
  gain_db?: number;
  join_in_mode?: ClipJoinMode;
  mute_regions?: Array<ClipMuteRegion>;
  auto_reduction?: boolean;
  bleed_restore?: ClipBleedRestore | null;
  timing?: ClipTiming | null;
  segment_ref?: SegmentRef | null;
}

/** Saved auto_reduction flag captured when a clip edit began. */
export interface ClipAutoReductionBaseline {
  auto_reduction: boolean;
}

/** Occurrence-owned automatic attenuation choices bound to exact recording bytes. */
export interface ClipBleedRestore {
  source_sha256: string;
  regions: Array<SourceSpan>;
}

export interface ClipFadeBaseline {
  fade_in_ms: number;
  fade_out_ms: number;
  fade_in_curve?: FadeCurve;
  fade_out_curve?: FadeCurve;
}

export interface ClipFadeTarget {
  clip_id: string;
  fade_in_ms: number;
  fade_out_ms: number;
  /** The fade-in shape. Left out keeps the clip's current curve. */
  fade_in_curve?: FadeCurve | null;
  /** The fade-out shape. Left out keeps the clip's current curve. */
  fade_out_curve?: FadeCurve | null;
  /** Both saved fades and both curves of this clip captured when the edit began. An omitted curve is read as linear. */
  expected: ClipFadeBaseline;
}

export interface ClipGainBaseline {
  gain_db: number;
}

export interface ClipGainTarget {
  clip_id: string;
  gain_db: number;
  /** The saved gain_db of this clip captured when the edit began. */
  expected: ClipGainBaseline;
}

/** How an incoming clip meets the previous clip at render time. */
export type ClipJoinMode = "fade" | "crossfade" | "cut";

export interface ClipMoveItem {
  clip_id: string;
  timeline_start: number;
  track_id: string;
}

/** Source-media span muted inside a clip (mute-in-place). Render fades the clip out over the span's first ``fade_out_ms`` and back in over its last ``fade_in_ms`` (an approved tighten mute widens the span by the padded cut's fades, so the cut itself is silent). ``fill`` is the room tone laid under it (``tighten.filler_pad_mode: room_tone``), digital silence when None. A clip cut through the region keeps it whole, so the span may run past the clip's source edges and the clip stays silent up to its cut edge. */
export interface ClipMuteRegion {
  start_s: number;
  end_s: number;
  fill?: RoomToneFill | null;
  fade_out_ms?: number;
  fade_in_ms?: number;
  gain_db?: number | null;
}

export interface ClipTiming {
  kind?: "step";
  steps: Array<TimingStep>;
  method?: string;
  evidence?: string | null;
  drift_ppm?: number;
}

export interface CopiedCurve {
  track_id: string;
  points: Array<EnvelopePoint>;
}

/** Whole curves as they were at the copy, and the second where the copied part began. */
export interface CopiedLevels {
  start: number;
  curves: Array<CopiedCurve>;
}

export interface CorrectTranscriptPhrasePayload {
  track_id: string;
  /** The recording whose words word_index counts. Required on a track recorded as several takes (refused with word_source_required); optional on a track with one transcript. */
  source_id?: string | null;
  start_word_index: number;
  end_word_index: number;
  text: string;
  /** Optional stale-index guard: the text (words joined by spaces) the client saw at these indices. When it no longer matches (whitespace-collapsed, case-sensitive) or those indices no longer exist, the command is rejected with a 409 conflict and nothing changes. Omit to skip the check. */
  expected_text?: string | null;
}

export interface CorrectTranscriptWordPayload {
  track_id: string;
  /** The recording whose words word_index counts. Required on a track recorded as several takes (refused with word_source_required); optional on a track with one transcript. */
  source_id?: string | null;
  word_index: number;
  /** Correction text containing at least one visible character. */
  text: string;
  /** Optional stale-index guard: the text (words joined by spaces) the client saw at these indices. When it no longer matches (whitespace-collapsed, case-sensitive) or those indices no longer exist, the command is rejected with a 409 conflict and nothing changes. Omit to skip the check. */
  expected_text?: string | null;
}

export interface CrossfadeJoinsPayload {
  track_id?: string | null;
  speaker?: string | null;
  fade_ms?: number | null;
  /** A preview is not a command: only false or omitted. */
  dry_run?: false | null;
}

export interface CutRangePayload {
  start: number;
  end: number;
  /** ripple: close or open the time on every dialogue track, so speakers stay in sync. gap: leave silence (or paste over) and move nothing else. */
  mode: EditMode;
  /** Ripple only: snap the bounds to the quiet air around the cut. Omitted, the project's default applies; false keeps the bounds as given. */
  use_inaudible_opt?: boolean | null;
  /** Tracks whose material the cut means to remove. A ripple asks to confirm before cutting speech on any other track, so with none named it asks before cutting anyone's. A gap cut punches only these (every dialogue track when none are named). */
  track_ids?: Array<string>;
  /** Apply even if the automatic audio-quality and cut-position checks would hold this edit (a mid-word or harsh cut the owner wants anyway). Allowed for any caller that may run the command; the history entry and applied edits record who overrode and through which surface. */
  override_audio_checks?: boolean;
}

export interface DebleedTracksPayload {
  /** Recompute tracks whose cached result is current. */
  force?: boolean;
}

export interface DeleteChapterPayload {
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
  time: number;
  title: string;
}

export interface DeleteClipPayload {
  clip_id?: string | null;
  clip_ids?: Array<string> | null;
  /** ripple: close or open the time on every dialogue track, so speakers stay in sync. gap: leave silence (or paste over) and move nothing else. */
  mode: EditMode;
  reason?: string | null;
  /** Apply even if the automatic audio-quality and cut-position checks would hold this edit (a mid-word or harsh cut the owner wants anyway). Allowed for any caller that may run the command; the history entry and applied edits record who overrode and through which surface. */
  override_audio_checks?: boolean;
}

export interface DeleteCommentPayload {
  comment_id: string;
}

export interface DeleteSnapshotPayload {
  snapshot_id: string;
}

export interface DeleteSocialClipPayload {
  id: string;
}

export interface DuplicateSegmentPayload {
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
  source_start: number;
  source_end: number;
  insert_at: number;
}

export type EditDecisionType =
  | "remove"
  | "mute"
  | "split"
  | "add_chapter"
  | "apply_ducking"
  | "set_envelope"
  | "command";

/** What a trim, delete, cut or paste does to the time after it. ``ripple`` closes or opens time on every dialogue track (and the edited track), so speakers stay in sync. ``gap`` leaves silence or overwrites in place and moves nothing else. */
export type EditMode = "ripple" | "gap";

export interface EditPlanEntry {
  track_id: string;
  start: number;
  end: number;
  reason?: string;
  review_required?: boolean | null;
  crossfade_ms?: number;
  use_inaudible_opt?: boolean | null;
  applied?: boolean;
}

export interface EditSelectedRangePayload {
  action: "cut" | "mute";
  /** One target per speaker (track set), applied together as one history step. */
  targets: Array<ExactRangeTarget>;
  /** ripple: close or open the time on every dialogue track, so speakers stay in sync. gap: leave silence (or paste over) and move nothing else. */
  mode?: EditMode;
  /** The ranges are words chosen in the script. A mute then also silences what the other lanes of a speaker split play of them, but no word of another speaker. Leave it out for a range drawn on a lane. */
  words?: boolean;
  /** Apply even if the automatic audio-quality and cut-position checks would hold this edit (a mid-word or harsh cut the owner wants anyway). Allowed for any caller that may run the command; the history entry and applied edits record who overrode and through which surface. */
  override_audio_checks?: boolean;
}

/** One volume automation keyframe in timeline seconds and linear gain. */
export interface EnvelopePoint {
  id?: string;
  time: number;
  value: number;
}

export interface ExactRangeTarget {
  kind?: "exact_range";
  intervals: Array<RangeInterval>;
  track_ids: Array<string>;
  clips: Array<Clip>;
  media_seals: Record<string, string>;
}

/** A baseline point; unlike a new point, its identity is never implicit. */
export interface ExpectedEnvelopePoint {
  id: string;
  time: number;
  value: number;
}

export interface ExportAudioPayload {
  /** The file names asked for; approval replaces no other file, apart from the feed file and artwork copy an episode export refreshes. */
  files: Array<string>;
  /** Nested config, only what differs from the defaults this install loads. */
  settings: Record<string, JsonValue>;
}

export interface ExportPartPayload {
  /** The file names asked for; approval replaces no other file, apart from the feed file and artwork copy an episode export refreshes. */
  files: Array<string>;
  /** Nested config, only what differs from the defaults this install loads. */
  settings: Record<string, JsonValue>;
  /** Timeline seconds. */
  start_s: number;
  /** Timeline seconds. */
  end_s: number;
  name: string;
}

export interface ExportSocialClipsPayload {
  ids: Array<string>;
  /** The file names asked for; approval replaces no other file. */
  files: Array<string>;
}

export interface ExportTranscriptPayload {
  formats: Array<"txt" | "md" | "readable.txt" | "srt" | "vtt">;
  /** The file names asked for; approval replaces no other file. */
  files: Array<string>;
}

export interface ExportVideoPayload {
  /** The file names asked for; approval replaces no other file, apart from the feed file and artwork copy an episode export refreshes. */
  files: Array<string>;
  preset: string;
  /** Null renders the show. */
  clip_id: string | null;
  /** Renders every clip that is approved by then instead; clip_id is null. */
  all_clips?: boolean;
  start_s: number | null;
  end_s: number | null;
  burn_captions: boolean;
  mark_word: boolean;
  /** The clip's range as asked for and what played in it then; null renders the show. Approval finds it again, or refuses it with project_changed. */
  range: Record<string, JsonValue> | null;
}

export interface ExtractRoomToneBedPayload {
  /** The track to cut a room-tone bed for from its own audio. A recorded or assigned bed, or unchanged audio, leaves it as it is and the reply says why. */
  track_id: string;
}

/** The shape of a clip edge's fade. Linear is the default and is left out of the file. */
export type FadeCurve = "linear" | "equal_power" | "s";

export interface FadeJoinsPayload {
  track_id?: string | null;
  speaker?: string | null;
  fade_ms?: number | null;
  /** A preview is not a command: only false or omitted. */
  dry_run?: false | null;
}

/** What the listing showed when the edit began. */
export interface FeedFieldBaseline {
  /** The value set by hand, or null while it was automatic. */
  value?: string | number | boolean | Array<string> | null;
  /** Stands for value once the server has read it; leave it out. */
  digest?: string | null;
}

/** Client's last observed ``episode.sharecut`` file stamp (``{mtime_ns, size}``). */
export interface FileStampBody {
  mtime_ns: number;
  size: number;
}

export interface FillRoomTonePayload {
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
  track_id?: string | null;
  speaker?: string | null;
  start_sec?: number | null;
  end_sec?: number | null;
}

export interface FoundCameraCrop {
  camera_id: string;
  /** For the shots without a crop of their own. */
  framing: FramingBox;
}

export interface FoundShotCrop {
  shot_id: string;
  /** The camera the crop is for. */
  camera_id: string;
  /** Its crop. Without one the shot uses its camera's. */
  framing?: FramingBox | null;
  /** The crop that showed when this one was found. */
  instead_of: FramingBox;
}

export interface FramingBox {
  aspect: "16:9" | "9:16" | "1:1";
  cx?: number;
  cy?: number;
  zoom?: number;
  whole?: boolean;
}

export interface HistoryEntryTarget {
  /** History entry id to go back to: a step's after_id, a single entry's id (history_list groups), or the first entry for the episode's start. */
  entry_id: string;
}

/** One validated staged file to attach or add as a track inside ``ImportMediaBatch``. */
export interface ImportMediaBatchItem {
  stage_id: string;
  track_id?: string | null;
  replace_existing?: boolean;
  label?: string | null;
  role?: TrackRole;
  speaker?: string | null;
}

/** Commit one staged media batch into the episode project in a single atomic history step. */
export interface ImportMediaBatchPayload {
  batch_id: string;
  items: Array<ImportMediaBatchItem>;
}

export interface InsertGapPayload {
  at_time: number;
  duration_sec?: number;
}

/** ``at`` is seconds, or ``start`` / ``end`` resolved under the document lock at apply time. ``version`` is the version used. The host adapters always send it, so the journal names the audio that went in. Without it the newest version at apply time is used. ``placement`` is ``ripple`` (the default: later content moves) or ``own_lane`` (nothing moves, every lane gets a new track). The journal leaves it out for ``ripple``, so only an ``own_lane`` row carries the key; a build that predates it would ignore the key and ripple. ``expected_revision`` is the ``timeline_revision`` a dry run reported; the insert is refused with ``segment_timeline_changed`` if the timeline changed since. Left out when not sent. */
export interface InsertSegmentPayload {
  segment_id: string;
  version?: number | null;
  at: number | "start" | "end";
  placement?: "ripple" | "own_lane";
  expected_revision?: string | null;
}

export type JsonValue = unknown;

export interface KeepRoomToneBedPayload {
  /** The record session that holds the room-tone bed. */
  session_id: string;
  /** The participant who recorded that bed. */
  participant_id: string;
}

/** Label the words of one track that overlap ``start_sec``..``end_sec`` with their speaker. */
export interface LabelSpeakerWindowPayload {
  track_id: string;
  start_sec: number;
  end_sec: number;
}

export interface MarkShotsReviewedPayload {
  /** The shots a person watched. Omit it for every unreviewed director shot. */
  shot_ids?: Array<string> | null;
}

export interface MergeSpeakerLanePayload {
  /** The split track that goes away. */
  from_lane: string;
  /** The track of the same speaker split that gets everything on it. */
  to_lane: string;
}

export interface MoveByTextPayload {
  source_query: string;
  destination_query: string;
  position?: "before" | "after";
  /** The second of the show where the phrase that is meant starts; the nearest place is taken. Left out, it is the first place where the phrase is said. */
  source_at?: number | null;
  /** The second of the show where the phrase that is meant starts; the nearest place is taken. Left out, it is the first place where the phrase is said. */
  destination_at?: number | null;
}

export interface MoveClipsPayload {
  clips: Array<ClipMoveItem>;
  times_head_id?: string | null;
}

export interface MoveLaneSpanPayload {
  from_lane: string;
  to_lane: string;
  /** Source seconds. */
  source_start: number;
  /** Source seconds. */
  source_end: number;
}

export interface MoveOverlayPayload {
  /** The overlay to change. */
  overlay_id: string;
  /** Timeline second it starts now. It keeps its length. */
  start: number;
  /** The row to move it to. */
  z?: number | null;
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
}

export interface MoveSegmentPayload {
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
  source_start: number;
  source_end: number;
  insert_at: number;
}

/** Launch ShareCut Studio on a host-authorized network interface (#7096). */
export interface OpenNetworkViewerPayload {
  /** Network address to bind ShareCut Studio on (for example a LAN IP). */
  host: string;
  /** TCP port to listen on. */
  port?: number;
  /** Whether to open the local browser after starting. */
  open_browser?: boolean;
  /** Serve HTTPS using a local self-signed TLS certificate for LAN playback. */
  tls?: boolean;
}

export interface OutputRate {
  aspect: "16:9" | "9:16" | "1:1";
  fps_num: number;
  fps_den?: number;
}

/** Clipboard extract for PasteSegment (opaque dict-compatible fields). */
export interface PasteExtract {
  track_id?: string | null;
  source_start?: number | null;
  source_end?: number | null;
}

export interface PasteSegmentPayload {
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
  insert_at: number;
  duration: number;
  extracts?: Array<PasteExtract | Record<string, unknown>>;
  levels?: CopiedLevels | null;
  /** ripple: close or open the time on every dialogue track, so speakers stay in sync. gap: leave silence (or paste over) and move nothing else. */
  mode: EditMode;
}

/** The saved identity and bounds a pending-edit update was based on. */
export interface PendingEditBaseline {
  track_id: string;
  type: EditDecisionType;
  timebase: "source" | "timeline";
  start: number;
  end: number;
}

export interface PhraseCorrectionItem {
  /** The recording whose words word_index counts. Required on a track recorded as several takes (refused with word_source_required); optional on a track with one transcript. */
  source_id?: string | null;
  /** Optional stale-index guard: the text (words joined by spaces) the client saw at these indices. When it no longer matches (whitespace-collapsed, case-sensitive) or those indices no longer exist, the command is rejected with a 409 conflict and nothing changes. Omit to skip the check. */
  expected_text?: string | null;
  start_word_index: number;
  end_word_index: number;
  text: string;
}

export interface PinShotPayload {
  /** The camera the pinned shot shows. */
  cam: string;
  /** Timeline second the pin starts. */
  start: number;
  /** Timeline second the pin ends, after start. Omit it to pin to the next cut: the end of the shot under start, else the next shot's start, else the episode end. */
  end?: number | null;
  /** Cameras shown beside cam, for a split or a grid of up to 9 cameras. */
  also?: Array<string>;
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
  /** For a live switch during which the show was edited: what was watched before each edit, oldest first. start and end are the stretch since the last one. */
  watched?: Array<WatchedStretch>;
}

export interface PinnedApproval {
  share_id: string;
  approved_at: string;
  reviewer: string;
}

/** What a plan changes, by track name, as the host reads it. */
export interface PlanCounts {
  words: number;
  tracks: Array<TrackCount>;
}

export type PrecorrectTranscriptPayload = Record<string, unknown>;

/** Queue a reviewable chapter marker without mutating ``project.chapters``. */
export interface ProposeChapterPayload {
  time: number;
  title: string;
  end?: number | null;
  url?: string | null;
  /** False applies the edit now when the host lets assistants apply directly. */
  review_required?: boolean;
  reason?: string;
}

export interface ProposeCommandPayload {
  /** The held command's type. */
  command_type: string;
  /** The command id the held command was sent with. */
  proposed_command_id: string;
  /** The held command's own payload, checked at hold time. */
  payload?: Record<string, unknown>;
}

/** Queue a reviewable music-ducking plan without mutating track envelopes. */
export interface ProposeDuckingPayload {
  /** Tracks whose volume is ducked. Omitted, every unmuted music track (a music segment lane included) and every other track holding a library segment marked duck-under-dialogue. A dialogue track is refused. */
  track_ids?: Array<string> | null;
  /** Dialogue tracks whose speech ducks the bed. Omitted, every unmuted dialogue track with a transcript. */
  dialogue_track_ids?: Array<string> | null;
  /** How far the bed dips under speech, in dB below its own level. Omitted, the project's mix.music_under_vo_db (-18 dB by default). 0 removes an earlier dip. */
  depth_db?: number | null;
  /** Seconds the bed takes to reach the dip, ending on the first word. */
  attack_sec?: number;
  /** Seconds the dip holds after the last word of a run; shorter pauses are bridged. */
  hold_sec?: number;
  /** Seconds the bed takes to come back to its level. */
  release_sec?: number;
  /** Least time the bed must sit at its level between two dips; closer dips merge. */
  min_gap_sec?: number;
  /** Speech shorter than this (a click, a breath word) does not duck the bed. */
  min_speech_sec?: number;
  /** The plan_token of a dry run. If the project changed so the plan differs, the command is a conflict and writes nothing. */
  expected_plan_token?: string | null;
  /** Optional baseline volume points as [{id, time, value}] checked against target tracks. */
  expected_points?: Array<ExpectedEnvelopePoint> | null;
  /** False applies the edit now when the host lets assistants apply directly. */
  review_required?: boolean;
  reason?: string;
}

/** Queue a reviewable volume envelope replacement without mutating track envelopes. */
export interface ProposeEnvelopePayload {
  track_id: string;
  points?: Array<EnvelopePoint>;
  /** Optional track baseline volume points as [{id, time, value}]. */
  expected_points?: Array<ExpectedEnvelopePoint> | null;
  /** False applies the edit now when the host lets assistants apply directly. */
  review_required?: boolean;
  reason?: string;
}

/** Rerun clip proposals; approved and manual clips stay, the rest are replaced. */
export interface ProposeSocialClipsPayload {
  platform?: string | null;
  max_clips?: number | null;
}

export interface ProposeTightenPayload {
  /** ripple (default, from tighten.edit_mode) or mute; anything else means ripple. */
  edit_mode?: string | null;
  /** light, medium or aggressive (default from tighten.intensity); unknown values raise. */
  intensity?: string | null;
}

/** ``[start_s, end_s)`` in source seconds that the solver certified quiet. */
export interface QuietSpan {
  start_s: number;
  end_s: number;
}

export interface RangeInterval {
  start: number;
  end: number;
}

export interface ReconcileTranscriptPayload {
  track_id?: string | null;
  speaker?: string | null;
  start_sec?: number | null;
  end_sec?: number | null;
  /** Omitted, the project's transcript mode decides what is applied. A preview is not a command: it never journals. */
  dry_run?: false | null;
}

export interface RedoHistoryPayload {
  rerender?: boolean;
  /** The history head the client saw (history.head_id; "root" for a history with no entry yet). Required: the server refuses with 409 history_stale unless it is still the head, so a GUI or guest move never reverts an edit the client had not seen. */
  expected_head_id: string;
}

export interface RejectEditsPayload {
  ids: Array<string>;
}

/** Reject social clip candidates by id in one undo step. */
export interface RejectSocialClipsPayload {
  ids: Array<string>;
}

export interface RemoveEffectPayload {
  track_id: string;
  /** Name of the effect to remove. With effect_index: its name when it was picked, checked as SetEffectBypass does. Without: the track's only one with this name (effect_ambiguous when there are several). Leave out both to remove every effect. */
  effect?: string | null;
  effect_index?: number | null;
  /** Its settings when it was picked, which tell two effects of one name apart. Without effect, the one at effect_index must have them, else effect_changed. */
  effect_params?: Record<string, unknown> | null;
}

export interface RemoveGlossaryEntryPayload {
  entry_id: string;
  match: string;
  replace: string;
}

export interface RemoveOverlayPayload {
  /** The overlay to change. */
  overlay_id: string;
}

export interface RemoveTrackPayload {
  track_id: string;
}

export interface RenameProjectPayload {
  name: string;
}

export interface RenameSnapshotPayload {
  /** Snapshot name, unique among the project's snapshots ignoring case. */
  name: string;
  snapshot_id: string;
}

export interface ReorderTrackPayload {
  track_id: string;
  index: number;
}

export interface ReplaceRoomToneBedPayload {
  /** The record session that holds the room-tone bed. */
  session_id: string;
  /** The participant who recorded that bed. */
  participant_id: string;
  /** The track that takes the bed. Omitted, it is the track the session's landing matched that participant to. */
  track_id?: string | null;
}

export interface ReplaceTranscriptMatchesPayload {
  search: string;
  replacement: string;
  match_case?: boolean;
  preview_token: string;
  /** Replace only the match at this 0-based position in the preview's matches. Omit to replace every match. A position outside the preview is refused with replacement_match_out_of_range. */
  only?: number | null;
}

export interface ResolveCommentPayload {
  comment_id: string;
  by: string;
  resolved?: boolean;
}

export interface RestoreAppliedEditPayload {
  ids: Array<string>;
  dry_run?: boolean;
}

export interface RestoreClipBleedPayload {
  target: BleedRestoreTarget;
}

export interface RestoreHistoryPayload {
  /** The point to go back to: {entry_id} or {snapshot_id}. Going back adds one new step, so one Undo returns to the moment before. */
  target: HistoryEntryTarget | SavedSnapshotTarget;
  /** The history head the client saw (history.head_id; "root" for a history with no entry yet). Required: the server refuses with 409 history_stale unless it is still the head, so a GUI or guest move never reverts an edit the client had not seen. */
  expected_head_id: string;
}

export interface ReviewVersionRef {
  id: string;
  label: string;
}

export interface RippleDeleteTextPayload {
  query: string;
  /** The second of the show where the phrase that is meant starts; the nearest place is taken. Left out, it is the first place where the phrase is said. */
  at?: number | null;
  use_inaudible_opt?: boolean | null;
  /** Apply even if the automatic audio-quality and cut-position checks would hold this edit (a mid-word or harsh cut the owner wants anyway). Allowed for any caller that may run the command; the history entry and applied edits record who overrode and through which surface. */
  override_audio_checks?: boolean;
}

export interface RollClipJoinPayload {
  left_clip_id: string;
  right_clip_id: string;
  delta_sec: number;
  expected_token: string;
}

/** Room tone tiled under a muted span: this stretch of ``source_id``'s audio. ``source_id`` names a ``sources[]`` entry (a recorded room-tone bed); ``None`` is air sampled from the track's own media. */
export interface RoomToneFill {
  start_s: number;
  end_s: number;
  source_id?: string | null;
}

/** A planned run. Frozen once shipped: a new knob goes inside ``settings``. */
export interface RunPipelinePayload {
  from_step?: string | null;
  only_step?: string | null;
  skip_steps?: Array<string>;
  /** What runs, resolved and in order. */
  steps: Array<string>;
  /** Nested config, only what differs from the defaults this install loads. */
  settings: Record<string, JsonValue>;
  /** The one track a run is for. */
  track_label?: string | null;
}

export interface SaveSnapshotPayload {
  /** Snapshot name, unique among the project's snapshots ignoring case. */
  name: string;
  /** Save the state at this history entry instead of the current state. */
  entry_id?: string | null;
}

export interface SavedSnapshotTarget {
  /** Saved snapshot id (history_list snapshots). */
  snapshot_id: string;
}

/** Where a clip came from in the segment library, kept so a later slice can see drift. ``content_sha256`` is the stored version's ``SegmentFile.content_sha256`` at insert time. */
export interface SegmentRef {
  segment_id: string;
  version: number;
  content_sha256: string;
}

export interface SelectSessionTakePayload {
  suggestion_id: string;
  take_index: number;
}

export interface SetActionDonePayload {
  comment_id: string;
  action_id: string;
  by: string;
  done?: boolean;
}

export interface SetActiveReviewVersionPayload {
  /** The version to make active; null clears the choice. */
  version_id: string | null;
  active_version_id: string | null;
  /** What links that follow the latest version play now. */
  plays_now: ReviewVersionRef | null;
  plays_after: ReviewVersionRef | null;
}

export interface SetAgentReviewPayload {
  /** off (the default): the host's assistants' edits apply at once, credited and undoable. required: their edits wait for the host to approve them. */
  mode: "required" | "off";
}

export interface SetCameraFollowsPayload {
  /** The camera. */
  camera_id: string;
  /** The dialogue track of the person it films. The director shows the camera when they talk, and its picture is lined up with that track's recording. */
  track_id: string;
}

export interface SetCameraFramingPayload {
  /** The camera to frame. */
  camera_id: string;
  /** The crop, for its aspect, of this camera's shots that have none of their own. The camera's other aspects keep theirs. With whole true they show all of the picture instead, black beside it, and with whole false they fill the frame again. What such a box leaves out of the crop stays. */
  framing?: FramingBox | null;
  /** Instead of framing: the aspect whose crop to remove. */
  clear?: "16:9" | "9:16" | "1:1" | null;
  /** The crop that showed when this one was worked out, as by an auto-frame. Where another one shows by now, that one is newer and stays: crop_changed. */
  instead_of?: FramingBox | null;
}

export interface SetCameraLabelPayload {
  /** The camera. */
  camera_id: string;
  /** Its new name, up to 100 characters. Buttons, shots and messages use it, and add the camera's number where cameras share a name. Hand-off files have the name alone. */
  label: string;
  /** What the camera was called when this name was picked. Where it has another name by now, that one stays: camera_name_changed. */
  instead_of?: string | null;
}

export interface SetCameraWidePayload {
  /** The camera. */
  camera_id: string;
  /** Whether it shows everyone. The director uses such a camera to cover cuts and to break up long shots, and as a person's angle only when they have no other. */
  wide: boolean;
}

export interface SetCaptionsPayload {
  /** Burn captions into the picture. */
  enabled?: boolean | null;
  /** default is bold white with an outline, bold is larger and in capitals, clean is smaller on a dark box. */
  style_id?: "default" | "bold" | "clean" | null;
  /** Most lines on screen at once. */
  max_lines?: number | null;
}

export interface SetClipAutoReductionPayload {
  clip_id: string;
  auto_reduction: boolean;
  /** The saved auto_reduction flag captured when the edit began. A changed value returns clip_auto_reduction_changed without changing the clip, history, or the journal. Read the clip's current state with podcast edit list-clips; a clip row without auto_reduction is at true. */
  expected: ClipAutoReductionBaseline;
}

export interface SetClipFadePayload {
  clip_id: string;
  fade_in_ms: number;
  fade_out_ms: number;
  /** The fade-in shape. Left out keeps the clip's current curve. */
  fade_in_curve?: FadeCurve | null;
  /** The fade-out shape. Left out keeps the clip's current curve. */
  fade_out_curve?: FadeCurve | null;
  /** Both saved fades and both curves captured when the edit began. A changed value returns clip_fade_changed without changing fades, history, or the journal. Read the clip's current {fade_in_ms, fade_out_ms, fade_in_curve, fade_out_curve} with podcast edit list-clips; a clip row without a curve is linear, and an omitted baseline curve is read as linear. */
  expected: ClipFadeBaseline;
}

export interface SetClipGainPayload {
  clip_id: string;
  gain_db: number;
  /** The saved gain_db captured when the edit began. A changed value returns clip_gain_changed without changing gain, history, or the journal. Read the clip's current gain_db with podcast edit list-clips; a clip row without gain_db is at 0. */
  expected: ClipGainBaseline;
}

export interface SetClipJoinPayload {
  left_clip_id: string;
  right_clip_id: string;
  mode: "fade" | "crossfade" | "cut" | ClipJoinMode;
  length_ms?: number | null;
}

export interface SetClipsFadePayload {
  /** One target per clip, each clamped like SetClipFade. Any clip whose saved fades differ from its expected pair returns clip_fade_changed and nothing changes. One history entry covers every clip. */
  fades: Array<ClipFadeTarget>;
}

export interface SetClipsGainPayload {
  /** One absolute gain_db target per clip, each within -60 to +12 dB or refused. Any clip whose saved gain differs from its expected value returns clip_gain_changed and nothing changes. One history entry covers every clip. */
  gains: Array<ClipGainTarget>;
}

/** Skip or re-include one optional Deliver output for this episode. */
export interface SetDeliverSkipPayload {
  output: "chapters" | "listen" | "feed" | "clips";
  skip: boolean;
}

export interface SetDirectorParamsPayload {
  /** Shortest shot. */
  min_shot_sec?: number | null;
  /** Longest shot, at least twice min_shot_sec. */
  max_shot_sec?: number | null;
  /** Speech shorter than this does not switch the angle. */
  interjection_sec?: number | null;
  /** How far ahead of a speaker's first word the cut lands. */
  lead_in_sec?: number | null;
  /** How far either side of an edit the director re-cuts. */
  recut_window_sec?: number | null;
}

export interface SetEffectBypassPayload {
  track_id: string;
  effect_index: number;
  bypass: boolean;
  /** Name of the effect at effect_index when it was picked. If another one is there now, the only one with this name (and effect_params, if given) is switched, else effect_changed. */
  effect?: string | null;
  /** Its settings when it was picked, which tell two effects of one name apart. Without effect, the one at effect_index must have them, else effect_changed. */
  effect_params?: Record<string, unknown> | null;
}

export interface SetEnvelopePayload {
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
  track_id: string;
  points?: Array<EnvelopePoint>;
  /** The track's current volume points as [{id, time, value}], echoed verbatim (floats compare exactly); a changed envelope is a conflict. Read them with podcast edit list-envelope --project P --track T (the set_envelope tool reads them for you), or send [] for a track with no envelope. */
  expected_points: Array<ExpectedEnvelopePoint>;
}

export interface SetExpectedSpeakerCountPayload {
  /** How many people speak in the episode. */
  count: number;
}

/** Pin one podcast-listing value for this episode; ``key`` is a ``feed fields`` key. */
export interface SetFeedFieldPayload {
  key: string;
  value: string | number | boolean | Array<string>;
  by?: "person" | "agent" | "guest";
  /** What the listing showed before this edit. If someone set or cleared the value since, the edit is refused with feed_field_changed and nothing changes. */
  expected?: FeedFieldBaseline | null;
}

/** Link to an existing, resolved show id, or unlink with null. */
export interface SetFeedShowPayload {
  show_id: string | null;
}

export interface SetJoinFadeLimitPayload {
  /** Longest automatic join fade in ms (default 40, 0 to 200): a limit, not an applied length. ShareCut picks each join's fade (Fade joins, Smooth all joins, approve-time fades) up to this length, so joins can come out shorter. Null returns to the app default (render.join_fade_max_ms, 40). Fades you set yourself can be longer and no existing fade changes. */
  ms: number | null;
}

export interface SetJoinModePayload {
  clip_id: string;
  join_in_mode: "fade" | "crossfade" | "cut" | ClipJoinMode;
}

export interface SetOutputsPayload {
  /** The frame rate to export an aspect at, as fps_num over fps_den. The aspects left out keep theirs, and 4:5 uses the rate of 9:16. */
  outputs?: Array<OutputRate>;
  /** Instead of outputs: every aspect exports at its preset's own rate again. */
  clear?: boolean;
}

export interface SetProgramModePayload {
  /** auto: the director cuts the whole show now and re-cuts the window around each later edit. manual: shots stay as they are and edits only move them. */
  mode: "auto" | "manual";
}

export interface SetRecordSessionNamePayload {
  session_id: string;
  name: string;
}

export interface SetRoomToneExtractPayload {
  /** true: pipeline runs cut a room-tone bed from each dialogue track. false: they skip it. null: clear the saved choice, so the default applies. */
  enabled: boolean | null;
}

export interface SetShotAnglePayload {
  /** The shot to re-angle. It becomes pinned. */
  shot_id: string;
  /** The camera the shot shows. */
  cam: string;
  /** Cameras shown beside cam, for a split or a grid of up to 9 cameras. */
  also?: Array<string>;
}

export interface SetShotFramingPayload {
  /** The shot to frame. */
  shot_id: string;
  /** The camera the crop is for. Once the shot shows another one, the crop is refused (shot_not_found). Without it the crop goes to the camera the shot shows. */
  camera_id?: string | null;
  /** The crop for its aspect; the shot's other aspects keep theirs. With whole true it shows all of the picture instead, black beside it, and with whole false it fills the frame again. What such a box leaves out of the crop stays. The shot becomes pinned. */
  framing?: FramingBox | null;
  /** Instead of framing: the aspect whose crop to remove. */
  clear?: "16:9" | "9:16" | "1:1" | null;
  /** The crop that showed when this one was worked out, as by an auto-frame. Where another one shows by now, that one is newer and stays: crop_changed. */
  instead_of?: FramingBox | null;
}

export interface SetTrackDebleedPayload {
  /** The track, never a speaker name. */
  track_id: string;
  /** False bypasses acoustic de-bleed on the track. */
  enabled: boolean;
}

export interface SetTrackFaderPayload {
  track_id: string;
  fader_db: number;
}

export interface SetTrackMediaPayload {
  track_id: string;
  rel_path: string;
}

export interface SetTrackMetaPayload {
  track_id: string;
  label?: string | null;
  role?: string | null;
  speaker?: string | null;
  /** The names read before this edit ('' for no speaker). If a name being set is another one by now, the edit is refused with track_names_changed and nothing changes. */
  expected?: TrackNamesBaseline | null;
}

export interface SetTrackMutePayload {
  track_id: string;
  muted: boolean;
  /** More tracks to set the same way, in the same undo step. */
  track_ids?: Array<string> | null;
}

export interface SetTranscriptVocabularyPayload {
  terms: Array<string>;
  guest_names: Array<string>;
  /** The vocabulary revision the caller read; null only when that read had none. */
  base_revision: string | null;
  /** The saved terms when this was held; filled in if left out. Approval refuses others. */
  base_terms?: Array<string> | null;
  /** The saved guest names when this was held; filled in if left out. */
  base_guest_names?: Array<string> | null;
}

export interface SetTranscriptWordAutomaticPayload {
  track_id: string;
  /** The recording whose words word_index counts. Required on a track recorded as several takes (refused with word_source_required); optional on a track with one transcript. */
  source_id?: string | null;
  word_index: number;
  /** Optional stale-index guard: the text (words joined by spaces) the client saw at these indices. When it no longer matches (whitespace-collapsed, case-sensitive) or those indices no longer exist, the command is rejected with a 409 conflict and nothing changes. Omit to skip the check. */
  expected_text?: string | null;
}

export interface SetTranscriptWordSuppressedPayload {
  track_id: string;
  /** The recording whose words word_index counts. Required on a track recorded as several takes (refused with word_source_required); optional on a track with one transcript. */
  source_id?: string | null;
  word_index: number;
  suppressed: boolean;
  /** Optional stale-index guard: the text (words joined by spaces) the client saw at these indices. When it no longer matches (whitespace-collapsed, case-sensitive) or those indices no longer exist, the command is rejected with a 409 conflict and nothing changes. Omit to skip the check. */
  expected_text?: string | null;
}

export interface SetTranscriptWordTimingPayload {
  target: WordTimingTargetPayload;
  expected_token: string;
  start: number;
  end: number;
}

export interface SetTranscriptWordsIgnoredPayload {
  track_id: string;
  /** The recording whose words word_index counts. Required on a track recorded as several takes (refused with word_source_required); optional on a track with one transcript. */
  source_id?: string | null;
  start_word_index: number;
  end_word_index: number;
  ignored: boolean;
  /** Optional stale-index guard: the text (words joined by spaces) the client saw at these indices. When it no longer matches (whitespace-collapsed, case-sensitive) or those indices no longer exist, the command is rejected with a 409 conflict and nothing changes. Omit to skip the check. */
  expected_text?: string | null;
}

export interface SetVideoColorsPayload {
  /** Name titles and captions, as #RRGGBB. The rest keep theirs. */
  text?: string | null;
  /** The box behind name titles and Clean captions. */
  box?: string | null;
  /** The word being said, in captions that mark it. */
  highlight?: string | null;
  /** Instead of colors: the usual ones again. */
  clear?: boolean;
}

export interface SetVideoFontPayload {
  /** The font of name titles and captions. inter is the usual one, nunito is round, source_serif has serifs, and bebas_neue is tall and only has capitals. */
  font: "inter" | "nunito" | "source_serif" | "bebas_neue";
}

export interface ShortenWordGapsPayload {
  max_gap_sec?: number;
  use_inaudible_opt?: boolean | null;
  /** Apply even if the automatic audio-quality and cut-position checks would hold this edit (a mid-word or harsh cut the owner wants anyway). Allowed for any caller that may run the command; the history entry and applied edits record who overrode and through which surface. */
  override_audio_checks?: boolean;
}

export interface SkipSessionSuggestionPayload {
  suggestion_id: string;
}

/** ``[start_s, end_s)`` in source-media seconds. */
export interface SourceSpan {
  start_s: number;
  end_s: number;
}

export interface SplitAtTimePayload {
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
  at_time: number;
  track_ids?: Array<string> | null;
  reason?: string | null;
  /** More timeline times to split at in the same history step as at_time (the other edge of a selected range). A time with no clip to split is skipped when another time did split. */
  extra_at_times?: Array<number> | null;
}

export interface SplitCounts {
  speakers: number;
  turns: number;
}

export interface SplitSpeakersPayload {
  track_id: string;
  /** The sha256 of the stored plan. */
  plan_digest: string;
  /** How many voices and turns the plan heard. */
  counts: SplitCounts;
  /** One lane name per voice. */
  names: Array<string>;
  crosstalk_mode: "owner" | "both" | "lane";
  room_tone_fill: boolean;
}

export interface StageTextMatchCutPayload {
  query: string;
  track_id?: string | null;
  speaker?: string | null;
  match_all?: boolean;
  review_required?: boolean;
  use_inaudible_opt?: boolean | null;
}

export interface StageTimeRangeCutPayload {
  track_id: string;
  start: number;
  end: number;
  reason?: string | null;
  review_required?: boolean;
  use_inaudible_opt?: boolean | null;
}

export interface StageUtteranceCutPayload {
  utterance_index: number;
  /** Optional stale-index guard: the text (words joined by spaces) the client saw at these indices. When it no longer matches (whitespace-collapsed, case-sensitive) or those indices no longer exist, the command is rejected with a 409 conflict and nothing changes. Omit to skip the check. */
  expected_text?: string | null;
  review_required?: boolean;
  use_inaudible_opt?: boolean | null;
}

export interface StageWordsCutPayload {
  track_id: string;
  start_word_index: number;
  end_word_index: number;
  source_id?: string | null;
  /** Optional stale-index guard: the text (words joined by spaces) the client saw at these indices. When it no longer matches (whitespace-collapsed, case-sensitive) or those indices no longer exist, the command is rejected with a 409 conflict and nothing changes. Omit to skip the check. */
  expected_text?: string | null;
  review_required?: boolean;
  use_inaudible_opt?: boolean | null;
}

export interface StampReviewGatePayload {
  gate: "refine" | "align";
  status: "done" | "waived";
  /** Notes for done, the reason for waived. */
  text?: string | null;
  /** The status fingerprint the caller reviewed. */
  expected_fingerprint: string;
  /** Align only: the plan digest the caller reviewed, null when none existed. */
  expected_plan_digest?: string | null;
}

export interface StripSilencePayload {
  track_id?: string | null;
  speaker?: string | null;
  over_voice_floor_db?: number;
  min_duration_sec?: number;
}

export interface SuggestPendingEditPayload {
  track_id: string;
  start: number;
  end: number;
  reason?: string | null;
  edit_type?: "remove" | "mute";
}

export interface SuppressBleedPayload {
  track_id?: string | null;
  speaker?: string | null;
  /** Limit to these word keys; omit for every bleed word in scope. */
  words?: Array<WordKeyItem> | null;
  exclude_words?: Array<WordKeyItem> | null;
  start_sec?: number | null;
  end_sec?: number | null;
}

export interface SuppressLowAudibilityPayload {
  track_id?: string | null;
  speaker?: string | null;
  /** Limit to these word keys; omit for every low-audibility word. */
  words?: Array<WordKeyItem> | null;
}

export interface TimingStep {
  at: number;
  delta_sec: number;
  quiet?: QuietSpan | null;
}

export interface TrackCount {
  track: string;
  words: number;
}

/** The names shown when the edit began. One that is left out isn't compared. */
export interface TrackNamesBaseline {
  label?: string | null;
  speaker?: string | null;
}

export type TrackRole = "dialogue" | "music" | "sfx" | "intro" | "outro";

export interface TransferOriginalsPayload {
  direction: "copy" | "fetch";
  profile: string;
  /** The bucket's digest, never its address; approval refuses another. */
  bucket_id: string;
  /** Counted when asked, for the card only. */
  files: number;
  /** Counted when asked, for the card only. */
  bytes: number;
}

export interface TrimClipEdgePayload {
  clip_id: string;
  edge: "in" | "out";
  source_sec: number;
  /** ripple: close or open the time on every dialogue track, so speakers stay in sync. gap: leave silence (or paste over) and move nothing else. */
  mode: EditMode;
  /** The boundary revision token of this edge. Only trim_clip_edge_tool and podcast edit trim-clip mint it, so use one of them rather than a bare submit. */
  expected_token: string;
  /** Apply even if the automatic audio-quality and cut-position checks would hold this edit (a mid-word or harsh cut the owner wants anyway). Allowed for any caller that may run the command; the history entry and applied edits record who overrode and through which surface. */
  override_audio_checks?: boolean;
}

export interface TrimOverlayPayload {
  /** The overlay to change. */
  overlay_id: string;
  /** New start. Omit it to keep the start. */
  start?: number | null;
  /** New end. Omit it to keep the end. */
  end?: number | null;
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
}

export interface UndeleteSnapshotPayload {
  snapshot_id: string;
}

export interface UndoHistoryPayload {
  rerender?: boolean;
  /** The history head the client saw (history.head_id; "root" for a history with no entry yet). Required: the server refuses with 409 history_stale unless it is still the head, so a GUI or guest move never reverts an edit the client had not seen. */
  expected_head_id: string;
}

export interface UnpinShotsPayload {
  /** The shots to unpin. Give this or start and end. */
  shot_ids?: Array<string> | null;
  /** Start of a range of pins to unpin. */
  start?: number | null;
  /** End of a range of pins to unpin. */
  end?: number | null;
}

export interface UpdateChapterPayload {
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
  old_time: number;
  old_title: string;
  time: number;
  title: string;
}

export interface UpdateCommentPayload {
  comment_id: string;
  body?: string | null;
  track_ids?: Array<string> | null;
  timeline_start?: number | null;
  timeline_end?: number | null;
}

export interface UpdateOverlayPayload {
  /** The overlay to change. */
  overlay_id: string;
  /** Another media source, speaker or track. */
  ref?: string | null;
  /** As in AddOverlay, for a ref the project does not have yet. */
  media_path?: string | null;
  /** Replaces every crop. An empty object clears them. A crop, or with whole all of the picture, black beside it. */
  framing?: Record<string, FramingBox> | null;
  /** As in AddOverlay. The crops stay for when it is false again. */
  whole?: boolean | null;
  start?: number | null;
  end?: number | null;
  z?: number | null;
  /** The second of its clip b-roll starts at. Without it, a new start time that changes the length moves this along, and another ref starts at 0. */
  source_start?: number | null;
  /** As in AddOverlay. false takes the sound off its track again. true also lines up a sound that was moved by hand with the b-roll again. Without it, the sound of another file plays where the old one was moved by hand. */
  sound?: boolean | null;
  /** "" shows the speaker's own name again. */
  name?: string | null;
  /** "" takes the line away. */
  subtitle?: string | null;
  align?: "left" | "center" | "right" | null;
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
}

export interface UpdatePendingEditPayload {
  id: string;
  start: number;
  end: number;
  snap?: boolean;
  track_ids?: Array<string> | null;
  /** Saved pending-edit identity and bounds you last read. A changed, applied, or removed target returns a 409 conflict without a mutation. */
  expected: PendingEditBaseline;
  /** Apply even if the automatic audio-quality and cut-position checks would hold this edit (a mid-word or harsh cut the owner wants anyway). Allowed for any caller that may run the command; the history entry and applied edits record who overrode and through which surface. */
  override_audio_checks?: boolean;
}

export interface UpdateSegmentPayload {
  clip_id: string;
  version: number;
  expected_revision: string;
}

/** Retitle and/or approve one clip; an omitted field stays as it is, an empty title clears it. */
export interface UpdateSocialClipDetailsPayload {
  id: string;
  title?: string | null;
  approved?: boolean | null;
}

export interface UpdateSocialClipPayload {
  /** The history head (history.head_id) of the show that the times were read from. Each edit made since moves them as it would move what is there: times_cut when all of that part was cut, times_unknown when History no longer knows that step. Without it the times are those of the show as it is now. */
  times_head_id?: string | null;
  id: string;
  start: number;
  end: number;
}

export interface VerifyTranscriptPayload {
  track_id: string;
  corrections: Array<WordCorrectionItem>;
}

export interface WatchedStretch {
  /** Timeline second it starts. */
  start: number;
  /** Timeline second it ends. */
  end: number;
  /** The history head its times were read from. */
  times_head_id: string;
}

export interface WordCorrectionItem {
  /** The recording whose words word_index counts. Required on a track recorded as several takes (refused with word_source_required); optional on a track with one transcript. */
  source_id?: string | null;
  /** Optional stale-index guard: the text (words joined by spaces) the client saw at these indices. When it no longer matches (whitespace-collapsed, case-sensitive) or those indices no longer exist, the command is rejected with a 409 conflict and nothing changes. Omit to skip the check. */
  expected_text?: string | null;
  word_index: number;
  text: string;
}

export interface WordKeyItem {
  track_id: string;
  source_id?: string | null;
  word_index: number;
}

export interface WordTimingTargetPayload {
  track_id: string;
  source_id: string | null;
  word_index: number;
  /** Last word of a run (inclusive): moves only its first start and last end. */
  end_word_index?: number | null;
}

export interface WriteFeedPayload {
  /** The episode's show when asked; approval refuses another. */
  show_id: string;
  show_title: string;
}

/** The payload each command carries, by wire name. */
export type DocumentCommandPayloads = {
  AcceptSessionSuggestion: AcceptSessionSuggestionPayload;
  AddAction: AddActionPayload;
  AddChapter: AddChapterPayload;
  AddComment: AddCommentPayload;
  AddEffect: AddEffectPayload;
  AddGlossaryEntry: AddGlossaryEntryPayload;
  AddOverlay: AddOverlayPayload;
  AddReply: AddReplyPayload;
  AddSocialClip: AddSocialClipPayload;
  AddTrack: AddTrackPayload;
  ApplyAutoEdits: ApplyAutoEditsPayload;
  ApplyDucking: ApplyDuckingPayload;
  ApplyEditPlan: ApplyEditPlanPayload;
  ApplyFadeRecommendationList: ApplyFadeRecommendationListPayload;
  ApplyFadeRecommendations: ApplyFadeRecommendationsPayload;
  ApplySpeakerPlan: ApplySpeakerPlanPayload;
  ApplySuggestedActions: ApplySuggestedActionsPayload;
  ApplyTranscriptCleanup: ApplyTranscriptCleanupPayload;
  ApplyWordList: ApplyWordListPayload;
  ApproveEdits: ApproveEditsPayload;
  ApproveSocialClips: ApproveSocialClipsPayload;
  AssignRecordTrack: AssignRecordTrackPayload;
  AutoFrameShots: AutoFrameShotsPayload;
  ChangeEffect: ChangeEffectPayload;
  ClearExtractedRoomToneBed: ClearExtractedRoomToneBedPayload;
  ClearFeedField: ClearFeedFieldPayload;
  ClearReviewApproval: ClearReviewApprovalPayload;
  CorrectTranscriptPhrase: CorrectTranscriptPhrasePayload;
  CorrectTranscriptWord: CorrectTranscriptWordPayload;
  CrossfadeJoins: CrossfadeJoinsPayload;
  CutRange: CutRangePayload;
  DebleedTracks: DebleedTracksPayload;
  DeleteChapter: DeleteChapterPayload;
  DeleteClip: DeleteClipPayload;
  DeleteComment: DeleteCommentPayload;
  DeleteSnapshot: DeleteSnapshotPayload;
  DeleteSocialClip: DeleteSocialClipPayload;
  DuplicateSegment: DuplicateSegmentPayload;
  EditSelectedRange: EditSelectedRangePayload;
  ExportAudio: ExportAudioPayload;
  ExportPart: ExportPartPayload;
  ExportSocialClips: ExportSocialClipsPayload;
  ExportTranscript: ExportTranscriptPayload;
  ExportVideo: ExportVideoPayload;
  ExtractRoomToneBed: ExtractRoomToneBedPayload;
  FadeJoins: FadeJoinsPayload;
  FillRoomTone: FillRoomTonePayload;
  ImportMediaBatch: ImportMediaBatchPayload;
  InsertGap: InsertGapPayload;
  InsertSegment: InsertSegmentPayload;
  KeepRoomToneBed: KeepRoomToneBedPayload;
  LabelSpeakerWindow: LabelSpeakerWindowPayload;
  MarkShotsReviewed: MarkShotsReviewedPayload;
  MergeSpeakerLane: MergeSpeakerLanePayload;
  MoveByText: MoveByTextPayload;
  MoveClips: MoveClipsPayload;
  MoveLaneSpan: MoveLaneSpanPayload;
  MoveOverlay: MoveOverlayPayload;
  MoveSegment: MoveSegmentPayload;
  OpenNetworkViewer: OpenNetworkViewerPayload;
  PasteSegment: PasteSegmentPayload;
  PinShot: PinShotPayload;
  PrecorrectTranscript: PrecorrectTranscriptPayload;
  ProposeChapter: ProposeChapterPayload;
  ProposeCommand: ProposeCommandPayload;
  ProposeDucking: ProposeDuckingPayload;
  ProposeEnvelope: ProposeEnvelopePayload;
  ProposeSocialClips: ProposeSocialClipsPayload;
  ProposeTighten: ProposeTightenPayload;
  ReconcileTranscript: ReconcileTranscriptPayload;
  RedoHistory: RedoHistoryPayload;
  RejectEdits: RejectEditsPayload;
  RejectSocialClips: RejectSocialClipsPayload;
  RemoveEffect: RemoveEffectPayload;
  RemoveGlossaryEntry: RemoveGlossaryEntryPayload;
  RemoveOverlay: RemoveOverlayPayload;
  RemoveTrack: RemoveTrackPayload;
  RenameProject: RenameProjectPayload;
  RenameSnapshot: RenameSnapshotPayload;
  ReorderTrack: ReorderTrackPayload;
  ReplaceRoomToneBed: ReplaceRoomToneBedPayload;
  ReplaceTranscriptMatches: ReplaceTranscriptMatchesPayload;
  ResolveComment: ResolveCommentPayload;
  RestoreAppliedEdit: RestoreAppliedEditPayload;
  RestoreClipBleed: RestoreClipBleedPayload;
  RestoreHistory: RestoreHistoryPayload;
  RippleDeleteText: RippleDeleteTextPayload;
  RollClipJoin: RollClipJoinPayload;
  RunPipeline: RunPipelinePayload;
  SaveSnapshot: SaveSnapshotPayload;
  SelectSessionTake: SelectSessionTakePayload;
  SetActionDone: SetActionDonePayload;
  SetActiveReviewVersion: SetActiveReviewVersionPayload;
  SetAgentReview: SetAgentReviewPayload;
  SetCameraFollows: SetCameraFollowsPayload;
  SetCameraFraming: SetCameraFramingPayload;
  SetCameraLabel: SetCameraLabelPayload;
  SetCameraWide: SetCameraWidePayload;
  SetCaptions: SetCaptionsPayload;
  SetClipAutoReduction: SetClipAutoReductionPayload;
  SetClipFade: SetClipFadePayload;
  SetClipGain: SetClipGainPayload;
  SetClipJoin: SetClipJoinPayload;
  SetClipsFade: SetClipsFadePayload;
  SetClipsGain: SetClipsGainPayload;
  SetDeliverSkip: SetDeliverSkipPayload;
  SetDirectorParams: SetDirectorParamsPayload;
  SetEffectBypass: SetEffectBypassPayload;
  SetEnvelope: SetEnvelopePayload;
  SetExpectedSpeakerCount: SetExpectedSpeakerCountPayload;
  SetFeedField: SetFeedFieldPayload;
  SetFeedShow: SetFeedShowPayload;
  SetJoinFadeLimit: SetJoinFadeLimitPayload;
  SetJoinMode: SetJoinModePayload;
  SetOutputs: SetOutputsPayload;
  SetProgramMode: SetProgramModePayload;
  SetRecordSessionName: SetRecordSessionNamePayload;
  SetRoomToneExtract: SetRoomToneExtractPayload;
  SetShotAngle: SetShotAnglePayload;
  SetShotFraming: SetShotFramingPayload;
  SetTrackDebleed: SetTrackDebleedPayload;
  SetTrackFader: SetTrackFaderPayload;
  SetTrackMedia: SetTrackMediaPayload;
  SetTrackMeta: SetTrackMetaPayload;
  SetTrackMute: SetTrackMutePayload;
  SetTranscriptVocabulary: SetTranscriptVocabularyPayload;
  SetTranscriptWordAutomatic: SetTranscriptWordAutomaticPayload;
  SetTranscriptWordSuppressed: SetTranscriptWordSuppressedPayload;
  SetTranscriptWordTiming: SetTranscriptWordTimingPayload;
  SetTranscriptWordsIgnored: SetTranscriptWordsIgnoredPayload;
  SetVideoColors: SetVideoColorsPayload;
  SetVideoFont: SetVideoFontPayload;
  ShortenWordGaps: ShortenWordGapsPayload;
  SkipSessionSuggestion: SkipSessionSuggestionPayload;
  SplitAtTime: SplitAtTimePayload;
  SplitSpeakers: SplitSpeakersPayload;
  StageTextMatchCut: StageTextMatchCutPayload;
  StageTimeRangeCut: StageTimeRangeCutPayload;
  StageUtteranceCut: StageUtteranceCutPayload;
  StageWordsCut: StageWordsCutPayload;
  StampReviewGate: StampReviewGatePayload;
  StripSilence: StripSilencePayload;
  SuggestPendingEdit: SuggestPendingEditPayload;
  SuppressBleed: SuppressBleedPayload;
  SuppressLowAudibility: SuppressLowAudibilityPayload;
  TransferOriginals: TransferOriginalsPayload;
  TrimClipEdge: TrimClipEdgePayload;
  TrimOverlay: TrimOverlayPayload;
  UndeleteSnapshot: UndeleteSnapshotPayload;
  UndoHistory: UndoHistoryPayload;
  UnpinShots: UnpinShotsPayload;
  UpdateChapter: UpdateChapterPayload;
  UpdateComment: UpdateCommentPayload;
  UpdateOverlay: UpdateOverlayPayload;
  UpdatePendingEdit: UpdatePendingEditPayload;
  UpdateSegment: UpdateSegmentPayload;
  UpdateSocialClip: UpdateSocialClipPayload;
  UpdateSocialClipDetails: UpdateSocialClipDetailsPayload;
  VerifyTranscript: VerifyTranscriptPayload;
  WriteFeed: WriteFeedPayload;
};
