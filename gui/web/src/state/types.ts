import type { PresenceDeltaChanges, SessionRoster } from "../presence/roster";
import type { RoutedTarget } from "../timeline/hitRouting";
import type { SlotJobSnapshot } from "../types/api.generated";
import type { PipelineJobSnapshot } from "../types/pipeline";
import type { PointerKind } from "../types/pointerKind";
import type {
  ClipRow,
  CombinedUtterance,
  ExactRangeTarget,
  HistoryEntryId,
  LinkedReveal,
  ProjectView,
  Selection,
  Surface,
  TimelineSpan,
  TranscriptWordBooleanFlag,
} from "../types/project";
import type {
  AuditionMode,
  EditedAudition,
  PresenceTab,
  SessionClient,
  SessionRegion,
  SessionSelection,
  SessionState,
  ViewerSessionSnapshot,
} from "../types/session";
import type { StageId } from "../types/stage";
import type { SeamRollPreview } from "../utils/clipEdgePreview";
import type { LaneHeightMode } from "../utils/laneHeightPref";
import type { PlaybackSpeed } from "../utils/playbackSpeedPref";
import type { TappedWord } from "../utils/rangeSelect";
import type { RippleTrim } from "../utils/ripplePreview";
import type { WaveformScaleMode } from "../waveform/types";
import type { AfterCutSliceState } from "./afterCutSlice";
import type { AgentAudition } from "./agentAudition";
import type { ComposerSession } from "./composerSession";
import type { HistoryPreviewSliceState } from "./historyPreviewSlice";
import type { ProgramSessionSliceState } from "./programSessionSlice";
import type { RunsSliceState } from "./projectSlice";
import type { StageSliceState } from "./stageSlice";

export type LinkedRevealRequest = Readonly<{
  revision: number;
  subject: "selection" | "playhead";
  shownOn: readonly Surface[];
  force: boolean;
  selection: Selection;
  stage: StageId;
  seekSec: number | null;
  playheadSec: number;
}>;

export type SeekMerge = Readonly<{ mergeSeek: true }>;

/** A person kept in the Person picker after their last track went to someone else. */
export type KnownPerson = {
  id: string;
  name: string;
  colorIndex: number;
};

export type HelpStep = "menu" | "report" | "reports";

export type MixRefreshFailure = {
  epoch: number;
  key: string;
  editHead: string | null;
  reason: string;
};

export type RangeDraft = TimelineSpan & { trackIds: readonly string[] };

export type GuestExportGate = Readonly<{
  canStart: boolean;
  reason: string;
}>;

/** Open/closed state of the app's dialogs, sheets and inline panels. */
export interface ChromeFlags {
  /** Command palette (Commands and shortcuts) open. */
  commandPaletteOpen: boolean;
  /** An export asked for by a command; the Deliver stage starts it and clears this. */
  exportRequested: boolean;
  /** Local host MCP connect dialog (Streamable HTTP URL). */
  hostMcpDialogOpen: boolean;
  /** Host Help → diagnostics bundle dialog. */
  helpDialogOpen: boolean;
  /** Entry step the opener requests; the sheet owns the step once open. */
  helpDialogStep: HelpStep;
  /** Models sheet: every model, its state and download. */
  modelsSheetOpen: boolean;
  segmentLibraryOpen: boolean;
  storageSheetOpen: boolean;
  saveSegmentOpen: boolean;
  insertSegmentOpen: boolean;
  /** Settings sheet: Appearance, Saved in, Longest automatic join fade, Show other people's pointers, Storage, Models, and Commands and shortcuts. */
  settingsSheetOpen: boolean;
  /** Transcript find/replace panel open. */
  transcriptFindReplaceOpen: boolean;
}

export type { AuditionMode } from "../types/session";
export type { LaneHeightMode } from "../utils/laneHeightPref";

export interface LayerVisibility {
  showLevels: boolean;
  showSilence: boolean;
  /** Prosody overlay + transcript emphasis (host only, opt-in, #719). */
  showProsody: boolean;
}

/** A failed word action (inline fix, or WORD inspector Apply / Suppress / Ignore) whose editor had already closed. */
export interface TranscriptInlineEditFailure {
  /** Project the fix was submitted to; a failure from another project is dropped. */
  projectPath: string;
  trackId: string;
  sourceId?: string | null;
  wordIndex: number;
  /** Word text when the fix was submitted; different text means it was fixed since. */
  originalText: string;
  /** Failed Suppress / Ignore: that flag's value when the action was submitted; a different value means it was retried (or changed) since. Absent for a text fix. */
  flag?: { name: TranscriptWordBooleanFlag; was: boolean };
  message: string;
}

/** Low-confidence walkthrough position (#634). */
export interface TranscriptReviewCursor {
  trackId: string;
  sourceId?: string | null;
  wordIndex: number;
  /** `LowConfidenceStop.order` when visited: once this word leaves the list (corrected, maybe in a batch), the walk resumes at the nearest stop after / before it in transcript order. */
  order: number;
}

export interface TranscriptInlineEditRequest {
  projectPath: string;
  trackId: string;
  sourceId?: string | null;
  wordIndex: number;
  /** Fix text on this run of words in the track; left out, the one word. */
  endWordIndex?: number;
}

export type DawTab = PresenceTab;

export type ShellBreakpoint = "phone" | "tablet" | "desktop";

export type { PointerKind };

export interface CommentDraft {
  startSec: number;
  endSec: number | null;
  trackIds?: string[];
  intervals?: { start: number; end: number }[];
  /** The step of History that these times were read at; the server takes them past later edits. */
  headId?: HistoryEntryId | null;
}

/** From `atSec` into a preview's file, the show's picture runs on from `showSec`. */
export type PreviewPlace = {
  readonly atSec: number;
  readonly showSec: number;
  /** The sound here has no moment of the show, so its picture stands still. */
  readonly holds?: boolean;
};

type SourcePreviewBase = {
  ownerId: string;
  projectEpoch: number;
  startSec: number;
  endSec: number;
  generation: number;
  playing: boolean;
  /** Where its sound sits in the show, for the picture. Absent: the picture stays put. */
  places?: readonly PreviewPlace[];
};

export type SourcePreviewRequest = SourcePreviewBase &
  (
    | {
        media: {
          kind: "raw";
          trackId: string;
          sourceId: string | null;
          cacheKey: string;
        };
      }
    | { media: { kind: "rendered"; url: string } }
  );

type DistributiveOmit<T, K extends PropertyKey> = T extends unknown
  ? Omit<T, K>
  : never;
export type SourcePreviewStartRequest = DistributiveOmit<
  SourcePreviewRequest,
  "generation" | "playing" | "projectEpoch"
>;
export type SourcePreviewError = {
  kind: "blocked" | "unavailable";
  message: string;
};

/** How a toast looks and what it asks of the person: a result, or a failure with a next step. */
export type ToastTone = "status" | "error";

/**
 * An Undo that is not a History step (a comment resolve). `run` reports whether it took
 * effect; a string is a refusal, announced as the error in place of the generic one.
 */
export interface ReverseAction {
  run: () => Promise<boolean | string>;
  /** Announced after `run` succeeds. */
  done: string;
  /** Accessible name when "Undo" alone would match another control (e.g. "Undo link update"). */
  undoAriaLabel?: string;
  /** Share restores expire on the server even while the toast holds focus. */
  share?: {
    projectPath: string;
    projectEpoch: number;
    deadline: number;
  };
}

/** The visible twin of an announcement, with its Undo while one is valid. */
export interface FeedbackToast {
  droppedChapterTitles?: readonly string[];
  id: number;
  message: string;
  tone: ToastTone;
  /** The history entry this change recorded; Undo shows while it is still the head. */
  undo: HistoryEntryId | null;
  /**
   * The head this tab showed when it announced. The change's own reply can
   * reach the toast before the project shows its entry, so Undo also waits
   * while the head is still this one.
   */
  baseHead: HistoryEntryId | null;
  /** Undo for a change History does not record. */
  reverse: ReverseAction | null;
  undoAriaLabel?: string;
  onUndone?: () => void;
  /** Where focus goes when its Undo or Dismiss closes the toast; the panel the change was made in. */
  returnFocus: (() => HTMLElement | null) | null;
  /** How long the toast stays up, when the Undo it offers expires on a clock of its own; null for the usual dwell. */
  dwellMs: number | null;
  /** Says what a gesture is doing; it clears when the gesture ends or the mode changes. */
  gesture: boolean;
  action: ToastAction | null;
  progressJob?: ToastProgressJob;
  /** What kind of edit the toast reports; consecutive edits of one kind merge. */
  kind: ToastKind | null;
  /** The edits folded into this toast, newest first (`entries[0]` is `undo`); null for a lone edit. */
  merged: MergedEdits | null;
  /**
   * The edits this toast offered Undo for when the head moved past them (usually
   * the next edit of the same kind landing). The next edit of that kind folds into
   * them within a moment; otherwise they are history.
   */
  lapsed: {
    entries: readonly HistoryEntryId[];
    at: number;
    /** Ctrl+Z took these entries back, so a new edit must not count them. */
    undone?: boolean;
  } | null;
}

export type ToastKind = "cut" | "delete" | "split" | "review";

export interface MergedEdits {
  /** Newest first; `entries[0]` is the toast's `undo`. */
  entries: readonly HistoryEntryId[];
}

export type AnnouncedJobKind =
  | "export"
  | "bounce"
  | "daw_export"
  | Extract<SlotJobSnapshot["kind"], `video_${string}`>;
export type JobStartToken = Readonly<{
  identity: symbol;
  projectEpoch: number;
}>;
export type JobResultOwner = Readonly<{
  start: JobStartToken;
  jobId: string;
  surface?: "toast";
}>;
export type JobResultOutcome =
  | { kind: "verified"; copy: string; action?: ToastAction }
  | { kind: "failure"; copy: string; returnFocus?: () => HTMLElement | null }
  | { kind: "cancelled-empty" };
export type JobFeedback =
  | { kind: "deferred"; copy: string; blockers: ReadonlySet<JobStartToken> }
  | { kind: "known" }
  | { kind: "following"; owner: JobResultOwner }
  | {
      kind: "ready";
      outcome: Exclude<JobResultOutcome, { kind: "cancelled-empty" }>;
      surface?: "toast";
    }
  | { kind: "unverified" }
  | { kind: "failure-delivered" };
export type JobChipObservation = Readonly<{
  id: string | undefined;
  kind: string | undefined;
  status: PipelineJobSnapshot["status"];
  copy: string;
}>;

export type ToastAction = {
  label: string;
  run: () => void | Promise<void>;
};

export type ToastProgressJob = {
  id: string;
  projectPath: string;
  projectEpoch: number;
};

export interface AnnounceOptions {
  droppedChapterTitles?: readonly string[];
  action?: ToastAction;
  progressJob?: ToastProgressJob;
  /** Edits of the same kind announced back to back fold into one toast. */
  kind?: ToastKind;
  /** Offer Undo on the toast for this entry (the command reply's `replyHistoryHead`). */
  undo?: HistoryEntryId | null;
  /** Offer Undo for a change History does not record. */
  reverse?: ReverseAction;
  undoAriaLabel?: string;
  /** Runs only after Undo moved the History head, not on a refusal or failure. */
  onUndone?: () => void;
  /** Earlier steps the same Undo takes back after `undo`, newest first. */
  undoBefore?: readonly HistoryEntryId[];
  returnFocus?: () => HTMLElement | null;
  /** Stays up this long (not hovered or focused) instead of the usual dwell: for an Undo the server stops honoring. */
  dwellMs?: number;
  /** `error` names a failure and its next step; internals are replaced before it is shown. */
  tone?: ToastTone;
  /** The message belongs to the running gesture (see `FeedbackToast.gesture`). */
  gesture?: true;
  /** False when a persistent control already shows this status (the job chip), so only the live region speaks it. */
  toast?: false;
}

type ChapterSelection = Extract<Selection, { kind: "chapter" }>;

/** Public DAW API — same shape as the former Context value. */
export interface DawState extends HistoryPreviewSliceState, RunsSliceState {
  sourcePreview: SourcePreviewRequest | null;
  sourcePreviewGeneration: number;
  sourcePreviewPositionSec: number | null;
  sourcePreviewError: SourcePreviewError | null;

  project: ProjectView | null;
  projectEditBasis: () => ProjectView | null;
  projectPath: string;
  /** Changes when the viewer opens a different project, even if it later returns. */
  projectEpoch: number;
  /** Share guest mode from bootstrap; null for host. */
  guestMode: string | null;
  /** Share capability list from bootstrap; null for host. */
  shareCapabilities: string[] | null;
  /** Whether the server sends this share timed transcript words (bootstrap `reads_transcript_words`); false for a host. */
  shareTranscriptWords: boolean;
  /** Whether the server has `PODCAST_VIDEO` enabled for this share (bootstrap `video_enabled`); false for a host or audio-only share. */
  shareVideoEnabled: boolean;
  /** This guest's share author (``PendingEditView.author``) from bootstrap; null for host. */
  shareAuthor: string | null;
  /** Whether this review link plays a published copy (bootstrap `frozen_review_view`); false for a host. */
  frozenReview: boolean;
  /** The review episode's overview-strip envelope (0..1 columns); empty for a host or until loaded. */
  reviewPeaks: readonly number[];
  playheadSec: number;
  playheadSeekRevision: number;
  zoomPxPerSec: number;
  waveformAmpZoom: number;
  /** Waveform scale: auto (dialogue in dB), linear or log; remembered per project. */
  waveformScale: WaveformScaleMode;
  /** Draw waveforms scaled by each track's output gain (gain_db + fader_db). */
  waveformPostFader: boolean;
  pointerTrackId: string | null;
  /** Split guide time (s) under the pointer while Alt is held over the lanes; null otherwise. */
  splitHoverSec: number | null;
  scrollLeft: number;
  /** Visible time column (px) of the mounted timeline, from its observer; the shell estimate before it measures and after it unmounts. */
  timelineViewportWidth: number;
  /** The one selection: every selected target, one kind. `selection.ts` derives the track and clip sets from it. */
  selection: Selection;
  tappedWord: TappedWord | null;
  setTappedWord: (word: TappedWord | null) => void;
  linkedReveal: LinkedRevealRequest | null;
  rangeArmed: boolean;
  rangeDraft: RangeDraft | null;
  /**
   * The tracks picked before any span exists. A `RangeDraft` needs a span, so
   * it cannot hold them. Kept across agent-region changes, so a pick waits for
   * the range it is for.
   */
  agentRangeScope: readonly string[] | null;
  /** Cut words the Script strikes while `utterances` is the one shown. */
  landedCut: {
    utterances: readonly CombinedUtterance[];
    keys: ReadonlySet<string>;
  } | null;
  rangeBusy: boolean;
  /**
   * The selection the Inspector was opened for (`inspectKeyOf`), or null. It
   * is open only while the selection still has that key, so Inspect (I, the
   * verb, a double-click) opens it and a new selection, Esc or Close shuts it.
   */
  inspectorKey: string | null;
  setInspectorOpen: (open: boolean) => void;
  moreRequest: number;
  requestMore: () => void;
  setRangeArmed: (armed: boolean) => void;
  armRange: (draft: RangeDraft) => void;
  setRangeDraft: (draft: RangeDraft) => void;
  setAgentRangeScope: (ids: readonly string[]) => void;
  /** Adds to the struck words; a new transcript starts a new set. */
  markLandedCut: (
    utterances: readonly CombinedUtterance[],
    keys: readonly string[],
  ) => void;
  /** Without `utterances`, clears whatever is struck. */
  clearLandedCut: (utterances?: readonly CombinedUtterance[]) => void;
  setRangeBusy: (busy: boolean) => void;
  userZoomed: boolean;
  layers: LayerVisibility;
  /** The composer session; `commentDraft` is its anchor while the field is open. */
  composer: ComposerSession;
  commentDraft: CommentDraft | null;
  /** The project's load failed, so the Listen middle shows the failure. */
  listenLoadFailed: boolean;
  transcriptFollowPlayhead: boolean;
  timelineFollowPlayhead: boolean;
  transcriptInlineEditRequest: TranscriptInlineEditRequest | null;
  /** Late failure of an inline word fix; outlives a Script remount. */
  transcriptInlineEditFailure: TranscriptInlineEditFailure | null;
  /** `edit.addChapter` (plus menu, touch create menu) is in flight for the current project; outlives a menu remount, reset by a project switch (hydrate). */
  chapterAddPending: boolean;
  showCutAwayUtterances: boolean;
  pipelineJob: PipelineJobSnapshot | null;
  setupWaitingProject: string | null;
  /** Most recent Studio activity (pipeline or agent) for the stage chrome. */
  activityJob: PipelineJobSnapshot | null;
  /** The latest video render. It runs beside the other jobs, so it has a field of its own. */
  videoJob: PipelineJobSnapshot | null;
  activityRunningCount: number;
  isPlaying: boolean;
  /** Playhead when playback last started; Stop returns here. A seek while not playing and Stop itself reset it to null. */
  playStartSec: number | null;
  auditionMode: AuditionMode;
  editedAudition: EditedAudition;
  viewerMute: Record<string, boolean>;
  soloTracks: Record<string, boolean>;
  soloPreview: boolean;
  timelineFocused: boolean;
  /** A ripple the host refused because it would cut other speech, awaiting the person's choice. */
  audioError: string | null;
  sessionRegion: SessionRegion | null;
  lastAgentQuery: string | null;
  playUntilSec: number | null;
  lastAppliedRevision: number;
  lastAppliedCommandId: string | null;
  /** Newest `agent_selection_seq` this tab has adopted, so an agent selection applies once. */
  lastAppliedAgentSelectionSeq: number;
  lastAppliedAgentAuditionSeq: number;
  /** An agent's play, and what the person listened to before it. Null once it is over. */
  agentAudition: AgentAudition | null;
  suppressPublish: boolean;
  /** A remote selection whose target this client does not have yet; resolved when the project arrives or changes. */
  pendingWireSelection: SessionSelection | null;
  pendingWireReveal: LinkedReveal | null;
  /** Bumped by every selection that arrived from the wire, so a listener can tell it from the person's own navigation. */
  remoteSelectionRevision: number;
  shellBreakpoint: ShellBreakpoint;
  /** A handheld phone held sideways (utils/handheldScreen). */
  handheldLandscape: boolean;
  pointerKind: PointerKind;
  /** The `tickKey`s of the ruler labels a presence flag sits over. */
  rulerCovered: ReadonlySet<string>;
  /** The timeline target the last press went to (touch input grammar). */
  selectionHit: RoutedTarget | null;
  inspectorSelection: Selection;
  /** A timeline drag is under way; the compact inspector stows itself. */
  timelineDragging: boolean;
  snapEnabled: boolean;
  laneHeightMode: LaneHeightMode;
  laneHeightPx: number;
  /** Lane height the mounted timeline last resolved (fit or fixed); null with no timeline. Stepping from fit mode starts here. */
  drawnLaneHeightPx: number | null;
  chrome: ChromeFlags;
  /** Source Prepare shows its split prompt for, set by "Split speakers…"; null otherwise. */
  prepareFocusTrackId: string | null;
  /**
   * A seam's SetClipJoin is in flight: clip edge handles and range gestures wait until it settles
   * (commands/seamCommands.ts); a project switch clears it.
   */
  joinMutationInFlight: boolean;
  /** The suggestion whose Cut or Keep is in flight from the Action bar or a key, or null. */
  pendingDecisionInFlight: string | null;
  /**
   * The suggestion whose edge drag is still settling (snap lookup, then the retime save), or
   * null: Cut and Keep wait for it so they never decide the old bounds.
   */
  pendingRetimeInFlight: string | null;
  /** The suggestion whose Cut the transcript-refine gate refused: its sheet shows the recovery. */
  pendingRefineGate: string | null;
  /**
   * The selected seam's right clip as the length Scrub is drafting it, or
   * null: the join blend reads its tier and label from it.
   */
  joinDraft: ClipRow | null;
  /** Live seam roll drafted by the inspector Offset ScrubField, or null. */
  rollPreview: SeamRollPreview | null;
  /**
   * The ripple trim a drag or a focused handle's arrows are previewing, or
   * null. Every lane it ripples draws where its later clips go
   * (utils/ripplePreview.ts); a project switch clears it.
   */
  rippleTrim: RippleTrim | null;
  /** Whether ending `rippleTrim` should animate `.is-settling` on rippled lanes. */
  rippleSettle: boolean;
  /** Hover/focus Stale pill → highlight stale lanes on the timeline. */
  highlightStaleRender: boolean;
  /** Refresh-mix / render_preview in flight. */
  renderPreviewBusy: boolean;
  renderPreviewManual: boolean;
  renderPreviewOwnJobId: string | null;
  mixRefreshFailed: MixRefreshFailure | null;
  recordSessionsRev: number;
  renderPreviewCancelledJob: string | null;
  /** Audio import / track ingest in flight. */
  ingestBusy: boolean;
  /** Files being imported while `ingestBusy`. */
  ingestFileCount: number;
  /** Track id highlighted while dragging audio over a lane (TCP sync). */
  ingestDropTrackId: string | null;
  /** Polite live-region status: the last announcement. */
  statusAnnouncement: string;
  /**
   * Counts announcements. `StatusLiveRegion` keys its text on it, so a
   * repeated message is spoken again; the toast uses it as its id.
   */
  statusAnnouncementSeq: number;
  /** Visible twin of the last announcement that has one; null once dismissed. */
  feedbackToast: FeedbackToast | null;
  /** Whether an Editor share link can currently start a guest export from Deliver (`Mod+E` gate). */
  guestExportGate: GuestExportGate | null;
  /**
   * People the Person picker keeps after a track was switched away from them,
   * so one can be picked again. Reset with the project.
   */
  knownPeople: readonly KnownPerson[];
  jobResultStarts: ReadonlyMap<JobStartToken, AnnouncedJobKind>;
  jobFeedback: ReadonlyMap<string, JobFeedback>;
  /**
   * Jobs whose own result copy `useJobStatusAnnouncement` has spoken, oldest
   * first, capped at `SPOKEN_JOB_RESULT_LIMIT`. This is a list, not one slot,
   * for two reasons: one pass can speak several results, and a later result
   * for another job must not un-mark the chip's own job. It is kept in the
   * store rather than the hook, so a remount (desktop <-> phone shell) does
   * not speak the generic headline over a result already spoken (#704).
   * Reset by a project switch (hydrate).
   */
  spokenJobResultIds: readonly string[];
  /** Presence roster from session Snapshot / Presence events, keyed by `client_id`
   * (#598: a `PresenceDelta` replaces only its own entry). */
  sessionClients: SessionRoster;
  /** One process-wide monotonic roster version (#598's client apply rule). */
  sessionRosterVersion: number;
  setSessionClients: (clients: SessionClient[], rosterVersion?: number) => void;
  /** True from a full roster off the session socket until that socket closes. */
  sessionRosterLive: boolean;
  setSessionRosterOffline: () => void;
  /** Leaders whose leave Follow announced, until the roster announcer sees each one. */
  followedLeftClientIds: string[];
  /** Apply one `PresenceDelta`. Returns `true` when the caller should send a
   * `RosterRequest` (a stale/unknown version - `presence/roster.ts`'s `applyPresenceDelta`). */
  applyPresenceDelta: (
    authorClientId: string,
    changes: PresenceDeltaChanges,
    rosterVersion: number,
  ) => boolean;
  localClientId: string | null;
  setLocalClientId: (id: string | null) => void;
  followingClientId: string | null;
  followingName: string | null;
  followingSrName: string | null;
  startFollow: (clientId: string) => void;
  stopFollow: (reason?: string) => void;
  followDegraded: { tab?: DawTab; audition?: "fx" | "raw" };
  setFollowDegraded: (d: DawState["followDegraded"]) => void;
  transcriptViewAnchor: string | null;
  setTranscriptViewAnchor: (id: string | null) => void;
  transcriptScrollRequest: string | null;
  setTranscriptScrollRequest: (id: string | null) => void;
  setViewerMuteMap: (map: Record<string, boolean>) => void;
  setSoloMap: (map: Record<string, boolean>) => void;
  setSoloPreview: (on: boolean) => void;
  playbackRate: number;
  setPlaybackRate: (rate: number) => void;
  /** The listening speed this device chose (#3816); a device preference that survives a project switch. `playbackRate` is what engines play now, so any other value is a scan or a followed leader's rate. */
  chosenPlaybackRate: PlaybackSpeed;
  setPlaybackSpeed: (rate: number) => void;
  /** Take a speed another tab of this browser chose, without saving or announcing it again. */
  adoptPlaybackSpeed: (rate: PlaybackSpeed) => void;
  cyclePlaybackSpeed: () => void;
  setProject: (project: ProjectView) => void;
  setGuestMode: (mode: string | null) => void;
  setReviewPeaks: (peaks: readonly number[]) => void;
  setPlayheadSec: (
    sec: number,
    origin?: "seek" | "playback",
    reveal?: LinkedReveal | SeekMerge | null,
  ) => void;
  /** Set zoom, clamped to the session-aware ceiling. */
  setZoomPxPerSec: (z: number) => void;
  setScrollLeft: (x: number) => void;
  setSelection: (sel: Selection, reveal: LinkedReveal | null) => void;
  requestSelectionReveal: (reveal: LinkedReveal) => void;
  followChapter: (from: ChapterSelection, to: ChapterSelection) => void;
  selectFromInspector: (sel: Selection) => void;
  selectClip: (
    clipId: string,
    trackId: string,
    mods: { shift?: boolean; mod?: boolean } | undefined,
    reveal: LinkedReveal | null,
  ) => void;
  setTranscriptFollowPlayhead: (on: boolean) => void;
  setTimelineFollowPlayhead: (on: boolean) => void;
  toggleTranscriptFollowPlayhead: () => void;
  setTranscriptInlineEditRequest: (
    request: TranscriptInlineEditRequest | null,
  ) => void;
  setTranscriptInlineEditFailure: (
    failure: TranscriptInlineEditFailure | null,
  ) => void;
  setChapterAddPending: (pending: boolean) => void;
  setShowCutAwayUtterances: (on: boolean) => void;
  toggleShowCutAwayUtterances: () => void;
  setPipelineJob: (job: PipelineJobSnapshot | null) => void;
  setActivityJob: (job: PipelineJobSnapshot | null) => void;
  setVideoJob: (job: PipelineJobSnapshot | null) => void;
  setActivityRunningCount: (count: number) => void;
  beginSourcePreview: (request: SourcePreviewStartRequest) => void;
  updateSourcePreview: (
    ownerId: string,
    generation: number,
    positionSec: number,
    stopped?: boolean,
    error?: SourcePreviewError,
  ) => void;
  releaseSourcePreview: (ownerId: string) => void;
  setIsPlaying: (playing: boolean) => void;
  togglePlaying: () => void;
  /** Stop: halt and return to playStartSec clamped to the timeline, then forget it (Pause keeps the position). */
  stopPlayback: () => void;
  setAuditionMode: (mode: AuditionMode) => void;
  setTimelineFocused: (focused: boolean) => void;
  setAudioError: (msg: string | null) => void;
  applyAgentSession: (state: SessionState) => void;
  /** Adopt a selection another client or the agent made; not the person's own navigation. */
  adoptRemoteSelection: (
    selection: Selection,
    pendingWireSelection?: SessionSelection | null,
    pendingWireReveal?: LinkedReveal | null,
  ) => void;
  clearSessionRegion: () => void;
  setPlayUntilSec: (sec: number | null) => void;
  beginAudition: (opts: { playheadSec: number; untilSec: number }) => void;
  buildViewerSnapshot: () => ViewerSessionSnapshot;
  markUserZoomed: () => void;
  /**
   * Clamp zoom and keep time under clientX stable. Without clientX (command
   * zoom) it anchors on the playhead when it is inside the time viewport, else
   * the last noted timeline pointer X (`noteZoomPointerClientX`), then viewport
   * center.
   * On a fixed playhead (a lead is registered), command zoom with no clientX
   * centers on the playhead instead, and every zoom stays within the session.
   */
  applyAnchoredZoom: (nextZoom: number, clientX?: number) => void;
  /** Clamp zoom and scroll so the span's midpoint is centered in the time viewport. */
  zoomToSpan: (startSec: number, endSec: number, nextZoom: number) => void;
  setWaveformAmpZoom: (amp: number) => void;
  nudgeWaveformAmp: (direction: "in" | "out") => void;
  setWaveformScale: (mode: WaveformScaleMode) => void;
  setWaveformPostFader: (on: boolean) => void;
  setPointerTrackId: (trackId: string | null) => void;
  setSplitHoverSec: (sec: number | null) => void;
  /** Stores a measured width; 0 or less stores the shell estimate instead. */
  setTimelineViewportWidth: (px: number) => void;
  /** Back to the current shell's estimate (the timeline unmounted). */
  resetTimelineViewportWidth: () => void;
  setLayerVisible: (key: keyof LayerVisibility, visible: boolean) => void;
  setListenLoadFailed: (failed: boolean) => void;
  selectTracks: (
    trackIds: readonly string[],
    reveal: LinkedReveal | null,
  ) => void;
  commitRange: (target: ExactRangeTarget, reveal: LinkedReveal | null) => void;
  toggleTrackSelected: (
    trackId: string,
    additive: boolean,
    reveal: LinkedReveal | null,
  ) => void;
  fitToWindow: (viewportWidth: number) => void;
  measureTimelineViewport: () => number;
  /** Also re-stores `timelineViewportWidth` from the live timeline or the new shell's estimate. */
  setShellBreakpoint: (bp: ShellBreakpoint) => void;
  setHandheldLandscape: (handheld: boolean) => void;
  setPointerKind: (kind: PointerKind) => void;
  /** Keeps the current set when `covered` has the same members, so a subscriber does not render for it. */
  setRulerCovered: (covered: ReadonlySet<string>) => void;
  setSelectionHit: (hit: RoutedTarget | null) => void;
  setTimelineDragging: (on: boolean) => void;
  setSnapEnabled: (enabled: boolean) => void;
  setLaneHeightMode: (mode: LaneHeightMode) => void;
  toggleFitTracksHeight: () => void;
  stepLaneHeight: (direction: "up" | "down") => void;
  setDrawnLaneHeightPx: (px: number | null) => void;
  setCommandPaletteOpen: (on: boolean) => void;
  toggleCommandPalette: () => void;
  setTranscriptFindReplaceOpen: (on: boolean) => void;
  setExportRequested: (on: boolean) => void;
  setPrepareFocusTrackId: (trackId: string | null) => void;
  setGuestExportGate: (gate: GuestExportGate | null) => void;
  setHostMcpDialogOpen: (on: boolean) => void;
  setHelpDialogOpen: (on: boolean, step?: HelpStep) => void;
  setModelsSheetOpen: (on: boolean) => void;
  setSegmentLibraryOpen: (on: boolean) => void;
  setStorageSheetOpen: (on: boolean) => void;
  setSaveSegmentOpen: (on: boolean) => void;
  setInsertSegmentOpen: (on: boolean) => void;
  setSettingsSheetOpen: (on: boolean) => void;
  setJoinMutationInFlight: (on: boolean) => void;
  setPendingDecisionInFlight: (editId: string | null) => void;
  setPendingRetimeInFlight: (editId: string | null) => void;
  setPendingRefineGate: (editId: string | null) => void;
  setJoinDraft: (draft: ClipRow | null) => void;
  setRollPreview: (preview: SeamRollPreview | null) => void;
  setRippleTrim: (trim: RippleTrim | null, settle?: boolean) => void;
  setHighlightStaleRender: (on: boolean) => void;
  setRenderPreviewBusy: (on: boolean, manual?: boolean) => void;
  setRenderPreviewOwnJobId: (id: string | null) => void;
  setMixRefreshFailed: (failure: MixRefreshFailure | null) => void;
  bumpRecordSessions: () => void;
  setRenderPreviewCancelledJob: (jobId: string | null) => void;
  setIngestBusy: (on: boolean, fileCount?: number) => void;
  setIngestDropTrackId: (trackId: string | null) => void;
  rememberPerson: (person: KnownPerson) => void;
  /** Speak `message` in the live region and show it as a toast (see `AnnounceOptions`). */
  announceStatus: (message: string, options?: AnnounceOptions) => void;
  /** Clears the toast a gesture raised, when that gesture ends. */
  endGestureFeedback: () => void;
  /** Close the toast if it is still `id`. */
  dismissFeedbackToast: (id: number) => void;
  /** Remove the toast's Undo once history has moved past its change. */
  dropFeedbackUndo: (id: number, undone?: boolean) => void;
  /** Mark a job whose caller will post its own result copy (holds back its generic "ok" headline). */
  expectJobResult: (jobId: string) => void;
  beginJobResultStart: (kind: AnnouncedJobKind) => JobStartToken;
  bindJobResultStart: (owner: JobResultOwner) => boolean;
  finishJobResult: (
    owner: JobResultOwner,
    outcome: JobResultOutcome,
  ) => boolean;
  releaseJobResultStart: (start: JobStartToken, owner?: JobResultOwner) => void;
  reconcileJobAnnouncements: (
    observation: JobChipObservation | null,
    chipId: string | undefined,
    chipTerminal: boolean,
  ) => void;
  /** Release Prepare's known-ID expectation after failure or cancellation. */
  settleJobResult: (jobId: string) => void;
  /** Consume acknowledged results and remember them across shell remounts. */
  markJobResultsSpoken: (jobIds: readonly string[]) => void;
}

/** Internal state shared by the four slice creators. DOM refs live outside Zustand. */
export interface DawStore
  extends DawState,
    StageSliceState,
    ProgramSessionSliceState,
    AfterCutSliceState {
  _suppressTimer: number | null;
  hydrate: (
    projectPath: string,
    initialProject: ProjectView | null,
    guestMode?: string | null,
    shareCapabilities?: string[] | null,
    shareAuthor?: string | null,
    shareTranscriptWords?: boolean,
    shareVideoEnabled?: boolean,
  ) => void;
}
