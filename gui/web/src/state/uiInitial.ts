import type { SeamRollPreview } from "../utils/clipEdgePreview";
import { composerPatch, initialSession } from "./composerSession";
import type {
  AnnouncedJobKind,
  ChromeFlags,
  DawStore,
  JobFeedback,
  JobStartToken,
  KnownPerson,
  RangeDraft,
  TranscriptInlineEditRequest,
} from "./types";

/** UI state `hydrate` clears on every call. */
export function uiAlwaysInitial() {
  return {
    transcriptInlineEditRequest: null as TranscriptInlineEditRequest | null,
    ingestBusy: false,
    ingestFileCount: 0,
    ingestDropTrackId: null as string | null,
  };
}

/** UI state tied to one project; `hydrate` clears it when the project path changes. */
export function uiProjectInitial() {
  return {
    ...composerPatch(initialSession),
    highlightStaleRender: false,
    renderPreviewBusy: false,
    renderPreviewManual: false,
    renderPreviewOwnJobId: null,
    chapterAddPending: false,
    timelineFollowPlayhead: true,
    joinMutationInFlight: false,
    pendingDecisionInFlight: null as string | null,
    pendingRetimeInFlight: null as string | null,
    pendingRefineGate: null as string | null,
    joinDraft: null,
    rollPreview: null as SeamRollPreview | null,
    rippleTrim: null,
    rippleSettle: true,
    rangeArmed: false,
    rangeDraft: null as RangeDraft | null,
    agentRangeScope: null as readonly string[] | null,
    rangeBusy: false,
    landedCut: null as DawStore["landedCut"],
    inspectorKey: null as string | null,
    prepareFocusTrackId: null,
    feedbackToast: null,
    guestExportGate: null,
    knownPeople: [] as readonly KnownPerson[],
    jobFeedback: new Map<string, JobFeedback>(),
    jobResultStarts: new Map<JobStartToken, AnnouncedJobKind>(),
    spokenJobResultIds: [] as readonly string[],
  };
}

/** Transient UI dialog/sheet flags reset across project changes. */
export function chromeInitial(): ChromeFlags {
  return {
    commandPaletteOpen: false,
    exportRequested: false,
    hostMcpDialogOpen: false,
    helpDialogOpen: false,
    helpDialogStep: "menu",
    modelsSheetOpen: false,
    segmentLibraryOpen: false,
    storageSheetOpen: false,
    saveSegmentOpen: false,
    insertSegmentOpen: false,
    settingsSheetOpen: false,
    transcriptFindReplaceOpen: false,
  };
}
