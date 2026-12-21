/** Frontend UX command ids — not SyncCommand / DocumentCommand wire types. */

import type { StageId } from "../types/stage";
import type { CommandContext } from "./context";

export type CommandCategory =
  | "transport"
  | "navigation"
  | "review"
  | "edit"
  | "history"
  | "view"
  | "ui"
  | "presence"
  | "video";

/** Typed when-clause predicates (no string DSL in Phase 1). */
export type ContextPredicateId =
  | "focusedFadeHandle"
  | "focusedTrimHandle"
  | "timelineItemFocused"
  | "always"
  | "editorFocused"
  | "timelineFocused"
  | "canSuggestStructural"
  | "editStage"
  | "suggestionSelected"
  | "editStageStructural"
  | "editStagePass12"
  | "editStageIngest"
  | "editStageTrackInspector"
  | "editStageMoveSelectedTrackUp"
  | "editStageMoveSelectedTrackDown"
  | "editStageSplitSpeakers"
  | "editStageSaveSegment"
  | "editStageInsertSegment"
  | "editStageOrRangeSuggest"
  | "hasProject"
  | "timelineSurface"
  | "canArmRange"
  | "canApplyPass12"
  | "canRefreshMix"
  | "canIngestMedia"
  | "canEditMix"
  | "canEditEnvelopes"
  | "canComment"
  | "canEditChapters"
  | "canExportDeliverables"
  | "canManageProjects"
  | "hostProjectLoaded"
  | "canFixText"
  | "trackInspectorSelected"
  | "canMoveSelectedTrackUp"
  | "canMoveSelectedTrackDown"
  | "canSplitSpeakers"
  | "hasInspectorSelection"
  | "afterCutActive"
  | "following"
  | "playbackSpeedAvailable"
  | "toastShown"
  | "historyPreviewing"
  | "recordStageActive"
  | "recordRoomOpen"
  | "roomTakeIdle"
  | "roomTakeLive"
  | "roomKeysActive"
  | "stageHandoffReady"
  | "canUndo"
  | "canRedo"
  | "programShown"
  | "programKeysActive"
  | "programPreviewActive"
  | "transportKeys"
  | "programLivePin"
  | "shotSelected"
  | "programReviewing"
  | "programHasUnreviewed"
  | "programCanDirect"
  | `stageAllowed:${StageId}`;

export type ExecuteResult =
  | { status: "ok" }
  | {
      status: "disabled";
      reason: string;
      /** The command dealt with this outcome itself (it announced the failure in its own words, or the project changed under it); callers must not announce the reason again. */
      told?: true;
      hint?: true;
      outcome?: "busy" | "cancelled" | "failed";
    }
  | { status: "unknown" };

export type CommandHandler = (
  args: Record<string, unknown>,
  ctx: CommandContext,
) => ExecuteResult | Promise<ExecuteResult>;

export type CommandDef = {
  id: string;
  category: CommandCategory;
  /** The visible name on every surface: button, menu item, palette row, manifest. */
  label: string;
  /**
   * The one short form for a narrow control (a row of chips, a word bar).
   * Declared here once; a control never types its own abbreviation.
   */
  shortLabel?: string;
  /**
   * Other names one control takes for this command when its state or target
   * changes (Ignore turns into Restore, Undo into Undo timing). Declared here
   * once; the label-parity test accepts no other literal.
   */
  variants?: readonly string[];
  /**
   * Extra lowercase words the command palette matches, for what people type
   * instead of the label (file types, synonyms).
   */
  keywords?: readonly string[];
  /** Default when-clause when invoked via keyboard; buttons may bypass. */
  when: ContextPredicateId;
  notes?: string;
  /**
   * The command writes the document or a comment. `commands/undoToast.test.ts`
   * walks these: each one raises a toast whose Undo reverses it, or says why
   * its result needs no toast.
   */
  mutates?: true;
  /** Also listed in the command palette on Home, where no project is open. */
  home?: true;
  /** False for commands that require context-specific arguments from a caller. */
  paletteRunnable?: false;
  /** Strong local navigation: stop following after a successful run. */
  breaksFollow?: true;
  /** A key press the command refuses says why in the live region (`mutates` commands always do). */
  announcesRefusal?: true;
  /** A key press its `when` gate turns away says why in the live region. */
  announcesGate?: true;
};
