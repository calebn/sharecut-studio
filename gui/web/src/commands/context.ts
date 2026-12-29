import {
  SEGMENT_HOST_ONLY,
  SEGMENT_INSERT_HOST_ONLY,
  segmentSelectionOf,
} from "../edit/segmentSelection";
import {
  NO_RECORD_ROOM_REASON,
  type RecordRoomStatus,
  recordRoomStatus,
  useRecordHostStore,
} from "../record/hostStore";
import {
  canApplyPass12,
  canComment,
  canEditEnvelopes,
  canEditMix,
  canIngestMedia,
  canManageProjects,
  canRefreshMix,
  canSuggestStructural,
  type RangeEditMode,
  rangeEditMode,
} from "../shareMode";
import type { AfterCut, AfterCutDirection } from "../state/afterCutSlice";
import { useDawStore } from "../state/dawStore";
import {
  playbackSpeedAvailable,
  SPEED_UNAVAILABLE_REASON,
} from "../state/playbackSpeed";
import { type RoomKeyHandlers, roomKeys } from "../state/roomKeys";
import { stageRoleOf, stagesForRole } from "../state/stageRoutes";
import type {
  DawStore,
  GuestExportGate,
  ShellBreakpoint,
} from "../state/types";
import type { Selection } from "../types/project";
import type { StageId } from "../types/stage";
import { scriptColumnShown } from "../utils/editArrangement";
import { withoutHistoryPreviewGate } from "../utils/historyPreviewGate";
import { editOffReason } from "../utils/pausedShares";
import { splitSpeakersBlocker } from "../utils/speakerSplit";
import { afterCutPick } from "./afterCutHost";
import {
  holdFocusOk,
  scriptBodyFocused,
  transcriptLoading,
} from "./afterCutWindow";
import {
  type FixTextAvailability,
  fixTextAvailability,
} from "./fixTextAvailability";
import { focusedClipHandleKind } from "./focusedClipHandle";
import {
  type HistoryAvailability,
  historyAvailability,
} from "./historyAvailability";
import { isTimelineItemFocused } from "./itemStops";
import {
  evaluateProgramWhen,
  isProgramPredicate,
  type ProgramContext,
  programContext,
} from "./programContext";
import {
  NO_STAGE_HANDOFF_REASON,
  type StageHandoffAction,
  stageHandoffAction,
} from "./stageHandoff";
import type { ContextPredicateId } from "./types";

export type CommandContext = ProgramContext & {
  /** The open stage: timeline-changing commands run only on Edit. */
  stage: StageId;
  focusedFadeHandle: boolean;
  focusedTrimHandle: boolean;
  timelineItemFocused: boolean;
  timelineFocused: boolean;
  transcriptFocused: boolean;
  editorFocused: boolean;
  canSuggestStructural: boolean;
  canApplyPass12: boolean;
  /** What a selected range does here; mirrors shareMode.rangeEditMode / server resolve_range_mode. */
  rangeEditMode: RangeEditMode;
  canRefreshMix: boolean;
  canIngestMedia: boolean;
  /** Host or Editor: may change the saved mix (volume, mute). */
  canEditMix: boolean;
  /** Host or Editor: may change volume envelopes. */
  canEditEnvelopes: boolean;
  /** Host or a guest with the comment capability: may add comments. */
  canComment: boolean;
  canManageProjects: boolean;
  /** Stages the open link's role may enter (all five for the host). */
  allowedStages: readonly StageId[];
  hasProject: boolean;
  /** Whether this link can change playback speed while keeping pitch (false only on a live link whose browser cannot run the pitch processor). */
  playbackSpeedAvailable: boolean;
  historyAvailability: HistoryAvailability;
  fixTextAvailability: FixTextAvailability;
  shellBreakpoint: ShellBreakpoint;
  handheldLandscape: boolean;
  playheadSec: number;
  timelineDurationSec: number;
  projectPath: string;
  guestMode: string | null;
  /** Inspector selection is a track (header clicked). */
  trackInspectorSelected: boolean;
  /** Inspector-selected track has a lane above it. */
  canMoveSelectedTrackUp: boolean;
  /** Inspector-selected track has a lane below it. */
  canMoveSelectedTrackDown: boolean;
  /** Why the inspector-selected track cannot be split by speaker; null when it can. */
  splitSpeakersBlocker: string | null;
  /** Any inspector selection (clip, track, comment, …). */
  hasInspectorSelection: boolean;
  afterCutActive: boolean;
  suggestionSelected: boolean;
  segmentSaveAvailability: () => ReturnType<typeof segmentSelectionOf>;
  following: boolean;
  toastShown: boolean;
  toastUndoMessage: string | null;
  toastUndoHistory: boolean;
  guestExportGate: GuestExportGate | null;
  historyPreviewing: boolean;
  recordStageActive: boolean;
  /** none only when the host socket is up and attached with no room; unknown allows. */
  recordRoom: RecordRoomStatus;
  roomKeys: RoomKeyHandlers | null;
  stageHandoff: StageHandoffAction | null;
};

export const isSuggestionSelected = (
  selection: { kind: string } | null | undefined,
): boolean => selection?.kind === "pending";

function editOff(ctx: Pick<CommandContext, "projectPath">, reason: string) {
  return { ok: false, reason: editOffReason(ctx.projectPath, reason) } as const;
}

function sameWords(a: Selection, b: Selection): boolean {
  if (a === b) return true;
  return (
    a?.kind === "transcriptRange" &&
    b?.kind === "transcriptRange" &&
    a.trackId === b.trackId &&
    (a.sourceId ?? null) === (b.sourceId ?? null) &&
    a.startWordIndex === b.startWordIndex &&
    a.endWordIndex === b.endWordIndex
  );
}

function afterCutInEdit(s: DawStore): boolean {
  return (
    s.afterCut !== null &&
    s.project !== null &&
    s.afterCut.epoch === s.projectEpoch &&
    s.stage === "edit" &&
    s.shellBreakpoint !== "phone" &&
    rangeEditMode(s.projectPath, s.shareCapabilities, s.frozenReview) === "edit"
  );
}

export function afterCutHolds(s: DawStore): boolean {
  const cut = s.afterCut;
  if (
    !cut ||
    cut.holdTabOnly ||
    !s.project ||
    s.rangeBusy ||
    !afterCutInEdit(s)
  )
    return false;
  const history = s.project.history;
  const head = history?.head_id ?? null;
  if (head !== cut.head && head !== cut.baseHead) return false;
  if (head !== cut.head && history?.can_redo) return false;
  return sameWords(s.selection, cut.selected);
}

function heldInTime(cut: AfterCut): boolean {
  return Date.now() < cut.holdUntil && holdFocusOk();
}

function afterCutActive(s: DawStore, direction: AfterCutDirection): boolean {
  const cut = s.afterCut;
  if (!cut || !s.project || !afterCutInEdit(s)) return false;
  if (s.rangeBusy) return cut.focused && heldInTime(cut);
  if (!afterCutHolds(s)) return false;
  if (transcriptLoading(s.project)) return cut.focused && heldInTime(cut);
  return (
    scriptBodyFocused() && afterCutPick(s.project, cut, direction) !== null
  );
}

export function buildCommandContext(
  key?: Pick<KeyboardEvent, "shiftKey">,
): CommandContext {
  const s = useDawStore.getState();
  const transcriptFocused =
    s.stage === "edit" &&
    (s.shellBreakpoint === "phone"
      ? s.editSurface === "text"
      : scriptColumnShown(s) && (!s.scriptYields || s.scriptFocus));
  const selection = s.selection;
  const selectedTrackIndex =
    selection?.kind === "track"
      ? (s.project?.tracks.findIndex(
          (track) => track.id === selection.trackId,
        ) ?? -1)
      : -1;
  return withoutHistoryPreviewGate(() => ({
    ...programContext(s),
    stage: s.stage,
    focusedFadeHandle: focusedClipHandleKind() === "fade",
    focusedTrimHandle: focusedClipHandleKind() === "trim",
    timelineItemFocused: isTimelineItemFocused(),
    timelineFocused: s.timelineFocused,
    transcriptFocused,
    editorFocused: s.timelineFocused || transcriptFocused,
    canSuggestStructural: canSuggestStructural(
      s.projectPath,
      s.guestMode,
      s.shareCapabilities,
    ),
    rangeEditMode: rangeEditMode(
      s.projectPath,
      s.shareCapabilities,
      s.frozenReview,
    ),
    canApplyPass12: canApplyPass12(
      s.projectPath,
      s.guestMode,
      s.shareCapabilities,
    ),
    canRefreshMix: canRefreshMix(
      s.projectPath,
      s.guestMode,
      s.shareCapabilities,
    ),
    canIngestMedia: canIngestMedia(
      s.projectPath,
      s.guestMode,
      s.shareCapabilities,
    ),
    canEditMix: canEditMix(s.projectPath, s.guestMode, s.shareCapabilities),
    canEditEnvelopes: canEditEnvelopes(
      s.projectPath,
      s.guestMode,
      s.shareCapabilities,
    ),
    canComment: canComment(s.projectPath, s.guestMode, s.shareCapabilities),
    canManageProjects: canManageProjects(s.projectPath),
    allowedStages: stagesForRole(stageRoleOf(s.guestMode)),
    hasProject: s.project != null,
    playbackSpeedAvailable: playbackSpeedAvailable(s.projectPath),
    historyAvailability: historyAvailability(s),
    fixTextAvailability: fixTextAvailability(s),
    shellBreakpoint: s.shellBreakpoint,
    handheldLandscape: s.handheldLandscape,
    playheadSec: s.playheadSec,
    timelineDurationSec: s.project?.timeline_duration_sec ?? Infinity,
    projectPath: s.projectPath,
    guestMode: s.guestMode,
    trackInspectorSelected: selection?.kind === "track",
    canMoveSelectedTrackUp: selectedTrackIndex > 0,
    canMoveSelectedTrackDown:
      selectedTrackIndex >= 0 &&
      selectedTrackIndex < (s.project?.tracks.length ?? 0) - 1,
    splitSpeakersBlocker: splitSpeakersBlocker(
      selection?.kind === "track"
        ? s.project?.tracks.find((track) => track.id === selection.trackId)
        : undefined,
      canManageProjects(s.projectPath),
    ),
    hasInspectorSelection: selection != null || s.rangeArmed,
    afterCutActive: afterCutActive(s, key?.shiftKey ? "prev" : "next"),
    suggestionSelected: isSuggestionSelected(selection),
    segmentSaveAvailability: () => segmentSelectionOf(s.project, selection),
    following: s.followingClientId != null,
    toastShown: s.feedbackToast !== null,
    toastUndoMessage:
      s.feedbackToast &&
      (s.feedbackToast.undo != null || s.feedbackToast.reverse != null)
        ? s.feedbackToast.message
        : null,
    toastUndoHistory: Boolean(s.feedbackToast?.undo != null),
    guestExportGate: s.guestExportGate,
    historyPreviewing: s.historyPreview != null,
    recordStageActive: s.stage === "record",
    recordRoom: recordRoomStatus(useRecordHostStore.getState()),
    roomKeys: roomKeys(),
    stageHandoff: stageHandoffAction(),
  }));
}

function evaluateTrackInspectorSelection(
  ctx: CommandContext,
): { ok: true } | { ok: false; reason: string } {
  if (!ctx.hasProject) {
    return { ok: false, reason: "No project loaded" };
  }
  if (!ctx.canIngestMedia) {
    return { ok: false, reason: "Media ingest not allowed" };
  }
  return ctx.trackInspectorSelected
    ? { ok: true }
    : { ok: false, reason: "No track selected in inspector" };
}

function requireEditStage(
  ctx: CommandContext,
  then: ContextPredicateId,
): { ok: true } | { ok: false; reason: string } {
  if (ctx.stage !== "edit") {
    return { ok: false, reason: "Open Edit to change the timeline" };
  }
  return evaluateWhen(then, ctx);
}

export function evaluateWhen(
  when: ContextPredicateId,
  ctx: CommandContext,
): { ok: true } | { ok: false; reason: string; quiet?: true } {
  if (isProgramPredicate(when)) return evaluateProgramWhen(when, ctx);
  switch (when) {
    case "focusedFadeHandle":
      return ctx.focusedFadeHandle
        ? { ok: true }
        : { ok: false, reason: "No fade handle focused" };
    case "focusedTrimHandle":
      return ctx.focusedTrimHandle
        ? { ok: true }
        : { ok: false, reason: "No trim handle focused" };
    case "timelineItemFocused":
      return ctx.timelineItemFocused
        ? { ok: true }
        : { ok: false, reason: "No clip or suggestion focused" };
    case "always":
      return { ok: true };
    case "editorFocused":
      return ctx.editorFocused
        ? { ok: true }
        : { ok: false, reason: "Timeline or transcript not focused" };
    case "transportKeys":
      return ctx.editorFocused ||
        ctx.programStudioOpen ||
        (ctx.programReviewing &&
          ctx.stage === "edit" &&
          ctx.shellBreakpoint !== "phone")
        ? { ok: true }
        : { ok: false, reason: "Timeline or transcript not focused" };
    case "timelineFocused":
      return ctx.timelineFocused
        ? { ok: true }
        : { ok: false, reason: "Timeline not focused" };
    case "canSuggestStructural":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.canSuggestStructural
        ? { ok: true }
        : { ok: false, reason: "Structural edits not allowed" };
    case "editStage":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.stage === "edit"
        ? { ok: true }
        : { ok: false, reason: "Open Edit to change the timeline" };
    case "editStageSaveSegment":
    case "editStageInsertSegment": {
      const inEdit = evaluateWhen("editStage", ctx);
      if (!inEdit.ok) return inEdit;
      if (!ctx.canManageProjects) {
        return {
          ok: false,
          reason:
            when === "editStageSaveSegment"
              ? SEGMENT_HOST_ONLY
              : SEGMENT_INSERT_HOST_ONLY,
        };
      }
      if (when === "editStageInsertSegment") return { ok: true };
      const availability = ctx.segmentSaveAvailability();
      return availability.ok ? { ok: true } : availability;
    }
    case "suggestionSelected": {
      const inEdit = evaluateWhen("editStage", ctx);
      if (!inEdit.ok) return inEdit;
      return ctx.suggestionSelected
        ? { ok: true }
        : { ok: false, reason: "Select a suggestion to hear it" };
    }
    case "editStageOrRangeSuggest":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.stage === "edit" || ctx.rangeEditMode === "suggest"
        ? { ok: true }
        : { ok: false, reason: "Open Edit to change the timeline" };
    case "editStageStructural":
      if (ctx.stage !== "edit") {
        return { ok: false, reason: "Open Edit to change the timeline" };
      }
      return evaluateWhen("canSuggestStructural", ctx);
    case "editStagePass12":
      if (ctx.stage !== "edit") {
        return { ok: false, reason: "Open Edit to change the timeline" };
      }
      return evaluateWhen("canApplyPass12", ctx);
    case "editStageIngest":
      return requireEditStage(ctx, "canIngestMedia");
    case "editStageTrackInspector":
      return requireEditStage(ctx, "trackInspectorSelected");
    case "editStageMoveSelectedTrackUp":
      return requireEditStage(ctx, "canMoveSelectedTrackUp");
    case "editStageMoveSelectedTrackDown":
      return requireEditStage(ctx, "canMoveSelectedTrackDown");
    case "editStageSplitSpeakers":
      return requireEditStage(ctx, "canSplitSpeakers");
    case "canUndo":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.historyAvailability.undo;
    case "canRedo":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.historyAvailability.redo;
    case "stageAllowed:record":
    case "stageAllowed:prepare":
    case "stageAllowed:edit":
    case "stageAllowed:review":
    case "stageAllowed:deliver": {
      if (!ctx.hasProject) return { ok: false, reason: "No project loaded" };
      const stage = when.slice("stageAllowed:".length) as StageId;
      return ctx.allowedStages.includes(stage)
        ? { ok: true }
        : { ok: false, reason: "Not available on this link" };
    }
    case "hasProject":
      return ctx.hasProject
        ? { ok: true }
        : { ok: false, reason: "No project loaded" };
    case "playbackSpeedAvailable":
      return ctx.playbackSpeedAvailable
        ? { ok: true }
        : { ok: false, reason: SPEED_UNAVAILABLE_REASON };
    case "timelineSurface":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.guestMode !== null && !ctx.allowedStages.includes("edit")
        ? { ok: false, reason: "This link has no timeline" }
        : { ok: true };
    case "canArmRange":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.guestMode !== null && !ctx.canApplyPass12
        ? editOff(ctx, "Needs Editor access")
        : { ok: true };
    case "canApplyPass12":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.canApplyPass12
        ? { ok: true }
        : editOff(ctx, "Pass 1–2 edits not allowed");
    case "canRefreshMix":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.canRefreshMix
        ? { ok: true }
        : editOff(ctx, "Refresh mix not allowed");
    case "canIngestMedia":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.canIngestMedia
        ? { ok: true }
        : { ok: false, reason: "Media ingest not allowed" };
    case "canEditMix":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.canEditMix
        ? { ok: true }
        : editOff(ctx, "Only the host and editors can change the mix");
    case "canEditEnvelopes":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.canEditEnvelopes
        ? { ok: true }
        : editOff(ctx, "Only the host and editors can change envelopes");
    case "canComment":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.canComment
        ? { ok: true }
        : { ok: false, reason: "This link cannot add comments" };
    case "canEditChapters":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.canApplyPass12 && ctx.allowedStages.includes("deliver")
        ? { ok: true }
        : editOff(ctx, "Only the host and editors can edit chapters");
    case "canExportDeliverables":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      if (
        !ctx.canManageProjects &&
        (!ctx.allowedStages.includes("deliver") || !ctx.canApplyPass12)
      ) {
        return editOff(ctx, "Host-only (not available on review links)");
      }
      if (!ctx.canManageProjects && ctx.guestExportGate?.canStart === false) {
        return { ok: false, reason: ctx.guestExportGate.reason };
      }
      return { ok: true };
    case "canManageProjects":
      return ctx.canManageProjects
        ? { ok: true }
        : { ok: false, reason: "Project create/open is host-only" };
    case "canFixText":
      return ctx.fixTextAvailability;
    case "hostProjectLoaded":
      if (!ctx.canManageProjects) {
        return {
          ok: false,
          reason: "Host-only (not available on review links)",
        };
      }
      return ctx.hasProject
        ? { ok: true }
        : { ok: false, reason: "No project loaded" };
    case "trackInspectorSelected":
      return evaluateTrackInspectorSelection(ctx);
    case "canMoveSelectedTrackUp":
      {
        const trackGate = evaluateTrackInspectorSelection(ctx);
        if (!trackGate.ok) {
          return trackGate;
        }
      }
      return ctx.canMoveSelectedTrackUp
        ? { ok: true }
        : { ok: false, reason: "Already at top" };
    case "canMoveSelectedTrackDown":
      {
        const trackGate = evaluateTrackInspectorSelection(ctx);
        if (!trackGate.ok) {
          return trackGate;
        }
      }
      return ctx.canMoveSelectedTrackDown
        ? { ok: true }
        : { ok: false, reason: "Already at bottom" };
    case "canSplitSpeakers":
      if (!ctx.hasProject) {
        return { ok: false, reason: "No project loaded" };
      }
      return ctx.splitSpeakersBlocker == null
        ? { ok: true }
        : { ok: false, reason: ctx.splitSpeakersBlocker };
    case "hasInspectorSelection":
      return ctx.hasInspectorSelection
        ? { ok: true }
        : { ok: false, reason: "Nothing selected" };
    case "afterCutActive":
      return ctx.afterCutActive
        ? { ok: true }
        : { ok: false, reason: "No other matches to jump to" };
    case "following":
      return ctx.following
        ? { ok: true }
        : { ok: false, reason: "Not following" };
    case "historyPreviewing":
      return ctx.historyPreviewing
        ? { ok: true }
        : { ok: false, reason: "Press a step in History to view it first" };
    case "toastShown":
      return ctx.toastShown
        ? { ok: true }
        : { ok: false, reason: "No message to dismiss" };
    case "recordStageActive":
      return ctx.recordStageActive
        ? { ok: true }
        : { ok: false, reason: "Record stage is not open" };
    case "recordRoomOpen": {
      const host = evaluateWhen("hostProjectLoaded", ctx);
      if (!host.ok) return host;
      return ctx.recordRoom === "none"
        ? { ok: false, reason: NO_RECORD_ROOM_REASON }
        : { ok: true };
    }
    case "roomKeysActive":
      return ctx.roomKeys
        ? { ok: true }
        : { ok: false, reason: "No room is open" };
    case "roomTakeIdle":
      return ctx.roomKeys?.take === "idle"
        ? { ok: true }
        : { ok: false, reason: "A take is open" };
    case "roomTakeLive":
      return ctx.roomKeys?.take === "live"
        ? { ok: true }
        : { ok: false, reason: "No take is open" };
    case "stageHandoffReady": {
      const host = evaluateWhen("hostProjectLoaded", ctx);
      if (!host.ok) return host;
      return ctx.stageHandoff
        ? { ok: true }
        : { ok: false, reason: NO_STAGE_HANDOFF_REASON };
    }
    default:
      return { ok: false, reason: `Unknown when: ${String(when)}` };
  }
}

/**
 * Whether a guest link can never run a row, whatever the project's state, so
 * the palette leaves it out instead of listing it with a reason. The host
 * (`guestMode` null) and a page with no project yet (role flags can read false
 * for a moment) are never "never". A new predicate must say here whether it is
 * a role (never) or a state (stays, greyed with its reason); the `never` check
 * fails the build until it does.
 */
export function gateNeverRuns(
  when: ContextPredicateId,
  ctx: CommandContext,
): boolean {
  if (isProgramPredicate(when)) return !ctx.programVideo;
  if (ctx.guestMode === null || !ctx.hasProject) return false;
  const noEditStage = !ctx.allowedStages.includes("edit");
  const noTrackInspector = noEditStage || !ctx.canIngestMedia;
  switch (when) {
    case "canManageProjects":
    case "hostProjectLoaded":
    case "recordRoomOpen":
    case "editStageSaveSegment":
    case "editStageInsertSegment":
      return true;
    case "stageHandoffReady":
      return !ctx.allowedStages.includes("prepare");
    case "stageAllowed:deliver":
    case "canEditChapters":
    case "canExportDeliverables":
      return !ctx.allowedStages.includes("deliver");
    case "stageAllowed:record":
    case "stageAllowed:prepare":
    case "stageAllowed:edit":
    case "stageAllowed:review":
      return !ctx.allowedStages.includes(
        when.slice("stageAllowed:".length) as StageId,
      );
    case "recordStageActive":
    case "roomKeysActive":
    case "roomTakeIdle":
    case "roomTakeLive":
      return !ctx.allowedStages.includes("record");
    case "canComment":
      return !ctx.canComment;
    case "canEditMix":
      return !ctx.canEditMix;
    case "canEditEnvelopes":
      return !ctx.canEditEnvelopes;
    case "canIngestMedia":
      return !ctx.canIngestMedia;
    case "canRefreshMix":
      return !ctx.canRefreshMix;
    case "canApplyPass12":
    case "canUndo":
    case "canRedo":
    case "canArmRange":
      return !ctx.canApplyPass12;
    case "canSuggestStructural":
      return !ctx.canSuggestStructural;
    case "canFixText":
    case "editStage":
    case "suggestionSelected":
    case "timelineFocused":
    case "timelineItemFocused":
    case "timelineSurface":
      return noEditStage;
    case "editStageStructural":
      return noEditStage || !ctx.canSuggestStructural;
    case "editStagePass12":
      return noEditStage || !ctx.canApplyPass12;
    case "editStageOrRangeSuggest":
      return noEditStage && ctx.rangeEditMode === "none";
    case "editStageIngest":
    case "editStageTrackInspector":
    case "editStageMoveSelectedTrackUp":
    case "editStageMoveSelectedTrackDown":
    case "trackInspectorSelected":
    case "canMoveSelectedTrackUp":
    case "canMoveSelectedTrackDown":
      return noTrackInspector;
    case "editStageSplitSpeakers":
    case "canSplitSpeakers":
      return noEditStage || !ctx.canManageProjects;
    case "focusedFadeHandle":
    case "focusedTrimHandle":
    case "always":
    case "editorFocused":
    case "transportKeys":
    case "hasProject":
    case "hasInspectorSelection":
    case "afterCutActive":
    case "following":
    case "playbackSpeedAvailable":
    case "toastShown":
      return false;
    case "historyPreviewing":
      return !ctx.canManageProjects;
    default: {
      const unclassified: never = when;
      return unclassified;
    }
  }
}
