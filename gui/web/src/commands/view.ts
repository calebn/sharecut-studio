import { selectionSpan, selectionStartSec } from "../edit/editSelection";
import {
  canApplyPass12,
  canIngestMedia,
  canManageProjects,
} from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { resolveDeliverDeepLink } from "../state/deliverLinks";
import { playheadScrollRegistry } from "../state/playheadScrollRegistry";
import { stageRoleOf, stagesForRole } from "../state/stageRoutes";
import {
  type EditSurface,
  OUTPUT_IDS,
  type OutputId,
  REVIEW_SECTIONS,
  type ReviewSection,
  STAGE_IDS,
  STAGE_SHEETS,
  type StageId,
  type StageSheet,
} from "../types/stage";
import { editOffReason } from "../utils/pausedShares";
import { toastCopy } from "../utils/toastCatalog";
import {
  clampZoomPxPerSec,
  discreteZoomFactor,
  formatWaveformAmp,
} from "../utils/zoom";
import { registerCommand } from "./execute";
import { fixTextAvailability } from "./fixTextAvailability";
import { seekTransport } from "./seek";
import { revealAnchor, selectionAnchor } from "./timelineReveal";

const ZOOM_TO_SELECTION_FILL = 0.9;
const NO_PROJECT = { status: "disabled", reason: "No project" } as const;

const NOT_EDIT = { status: "disabled", reason: "Open Edit" } as const;

const isReviewSection = (v: unknown): v is ReviewSection =>
  (REVIEW_SECTIONS as readonly unknown[]).includes(v);
const isStageSheet = (v: unknown): v is StageSheet =>
  (STAGE_SHEETS as readonly unknown[]).includes(v);
const isEditSurface = (v: unknown): v is EditSurface =>
  v === "lanes" || v === "text";
const isStageId = (v: unknown): v is StageId =>
  (STAGE_IDS as readonly unknown[]).includes(v);
const isOutputId = (v: unknown): v is OutputId =>
  (OUTPUT_IDS as readonly unknown[]).includes(v);

/** The status line of every amplitude change: the zoom commands and the View popover's field. */
export function announceWaveformAmp(): void {
  const s = useDawStore.getState();
  s.announceStatus(
    toastCopy("view.waveformAmplitude", formatWaveformAmp(s.waveformAmpZoom)),
  );
}

/** Zoom, fit and zoom to selection while playing would page the playhead away from what the person is looking at. */
export function suspendTimelineFollow(): void {
  const s = useDawStore.getState();
  if (s.isPlaying) s.setTimelineFollowPlayhead(false);
}

function suspendScriptFollow(): void {
  const s = useDawStore.getState();
  if (s.isPlaying) s.setTranscriptFollowPlayhead(false);
}

export function registerViewCommands(): void {
  registerCommand("view.zoomIn", () => {
    const s = useDawStore.getState();
    if (!s.project) return NO_PROJECT;
    suspendTimelineFollow();
    s.applyAnchoredZoom(s.zoomPxPerSec * discreteZoomFactor("in"));
    return { status: "ok" };
  });

  registerCommand("view.zoomOut", () => {
    const s = useDawStore.getState();
    if (!s.project) return NO_PROJECT;
    suspendTimelineFollow();
    s.applyAnchoredZoom(s.zoomPxPerSec * discreteZoomFactor("out"));
    return { status: "ok" };
  });

  registerCommand("view.fit", () => {
    const s = useDawStore.getState();
    if (!s.project) return NO_PROJECT;
    suspendTimelineFollow();
    s.fitToWindow(s.measureTimelineViewport());
    return { status: "ok" };
  });

  registerCommand("view.zoomToSelection", () => {
    const s = useDawStore.getState();
    if (!s.project) return NO_PROJECT;
    const span = selectionSpan(s.selection, s.project);
    const len = span ? span.end - span.start : 0;
    if (!span || !(len > 0)) {
      return { status: "disabled", reason: "Select something to zoom to" };
    }
    const viewport = s.measureTimelineViewport();
    if (!(viewport > 0)) {
      return {
        status: "disabled",
        reason: "Open the timeline to zoom to a selection",
      };
    }
    const zoom = clampZoomPxPerSec(
      (viewport * ZOOM_TO_SELECTION_FILL) / len,
      s.project.timeline_duration_sec,
    );
    suspendTimelineFollow();
    s.zoomToSpan(span.start, span.end, zoom);
    return { status: "ok" };
  });

  registerCommand("view.followPlayhead", () => {
    const s = useDawStore.getState();
    if (!s.project) return NO_PROJECT;
    s.setTimelineFollowPlayhead(true);
    if (playheadScrollRegistry.scrollToPlayhead("timeline")) {
      s.announceStatus(toastCopy("view.followingPlayhead"));
    }
    return { status: "ok" };
  });

  registerCommand("view.revealSelection", async () => {
    const s = useDawStore.getState();
    if (!s.project) return NO_PROJECT;
    if (!s.selection) return { status: "disabled", reason: "Nothing selected" };
    const anchor = selectionAnchor.get();
    if (!anchor) return { status: "disabled", reason: "Nothing to show" };
    const phone = s.shellBreakpoint === "phone";
    // The phone's playhead is fixed and the view scrubs, so the way back is
    // the same seek as Seek to start (the selection stays as it is).
    const at = phone ? selectionStartSec(s.selection, s.project) : null;
    if (phone && at === null && s.selection.kind === "pending")
      return {
        status: "disabled",
        reason: "This edit has no place on the timeline",
      };
    // Playback follow would page the view straight back off the anchor.
    suspendTimelineFollow();
    suspendScriptFollow();
    const tag = { shownOn: [], force: true } as const;
    s.requestSelectionReveal(tag);
    if (at !== null) return seekTransport(at, tag);
    revealAnchor(anchor);
    return { status: "ok" };
  });

  for (const stage of STAGE_IDS) {
    registerCommand(`stage.${stage}`, (args) => {
      const s = useDawStore.getState();
      if (!s.project) return NO_PROJECT;
      const role = stageRoleOf(s.guestMode);
      if (stage === "deliver" && typeof args.target === "string") {
        const resolved = resolveDeliverDeepLink(args.target, role);
        if (resolved.kind === "redirect") {
          s.openStage(resolved.stage);
          return { status: "ok" };
        }
        s.openStage("deliver", {
          ...(resolved.output ? { output: resolved.output } : {}),
          ...(resolved.item ? { item: resolved.item } : {}),
          ...(isStageId(args.from) ? { from: args.from } : {}),
        });
        return { status: "ok" };
      }
      if (!stagesForRole(role).includes(stage)) {
        return { status: "disabled", reason: "This link cannot open that" };
      }
      const section = args.section;
      const sheet = args.sheet;
      const options = {
        ...(isReviewSection(section) ? { section } : {}),
        ...(isStageSheet(sheet) ? { sheet } : {}),
        ...(stage === "deliver" && isOutputId(args.output)
          ? { output: args.output }
          : {}),
        ...(stage === "deliver" && typeof args.item === "string" && args.item
          ? { item: args.item }
          : {}),
        ...(stage === "deliver" && isStageId(args.from)
          ? { from: args.from }
          : {}),
      };
      const reselectEdit =
        stage === "edit" &&
        s.stage === "edit" &&
        !isEditSurface(args.surface) &&
        Object.keys(options).length === 0;
      const reselectDeliver =
        stage === "deliver" &&
        s.stage === "deliver" &&
        Object.keys(options).length === 0;
      s.openStage(
        stage,
        reselectDeliver ? { ...options, returnToList: true } : options,
      );
      if (reselectEdit && playheadScrollRegistry.scrollAllToPlayhead()) {
        s.announceStatus(toastCopy("view.scrolledToPlayhead"));
      }
      // The phone's Timeline or Script, which only Edit has.
      if (stage === "edit" && isEditSurface(args.surface)) {
        useDawStore.getState().setEditSurface(args.surface);
      }
      return { status: "ok" };
    });
  }

  for (const entry of [
    { id: "stage.deliverEpisode", output: "episode", hostOnly: false },
    { id: "stage.deliverChapters", output: "chapters", hostOnly: false },
    { id: "stage.deliverListen", output: "listen", hostOnly: true },
    { id: "stage.deliverFeed", output: "feed", hostOnly: false },
    { id: "stage.deliverClips", output: "clips", hostOnly: true },
  ] as const) {
    registerCommand(entry.id, () => {
      const s = useDawStore.getState();
      if (!s.project) return NO_PROJECT;
      if (entry.hostOnly && !canManageProjects(s.projectPath)) {
        return {
          status: "disabled",
          reason: "Host-only (not available on review links)",
        };
      }
      const role = stageRoleOf(s.guestMode);
      if (!stagesForRole(role).includes("deliver")) {
        return { status: "disabled", reason: "This link cannot open that" };
      }
      s.openStage("deliver", { output: entry.output });
      return { status: "ok" };
    });
  }

  registerCommand("edit.history", () => {
    const s = useDawStore.getState();
    if (!s.project) return NO_PROJECT;
    if (!canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities)) {
      return {
        status: "disabled",
        reason: editOffReason(s.projectPath, "This link cannot edit"),
      };
    }
    s.openStage("edit", { sheet: "history" });
    return { status: "ok" };
  });

  registerCommand("view.toggleScript", () => {
    const s = useDawStore.getState();
    if (!s.project) return NO_PROJECT;
    if (s.stage !== "edit") return NOT_EDIT;
    // With no room for the pane, or in Script focus, the toggle is Script
    // focus: nothing to store.
    if (s.scriptYields || s.scriptFocus) {
      s.setScriptFocus(!s.scriptFocus);
      s.announceStatus(toastCopy("view.scriptFocus", !s.scriptFocus));
      return { status: "ok" };
    }
    s.setScriptCollapsed(!s.scriptCollapsed);
    s.announceStatus(toastCopy("view.scriptVisibility", s.scriptCollapsed));
    return { status: "ok" };
  });

  registerCommand("view.scriptFocus", () => {
    const s = useDawStore.getState();
    if (!s.project) return NO_PROJECT;
    if (s.stage !== "edit") return NOT_EDIT;
    if (
      s.project.tracks.length === 0 &&
      canIngestMedia(s.projectPath, s.guestMode, s.shareCapabilities)
    )
      return { status: "disabled", reason: "Import audio first." };
    s.setScriptFocus(!s.scriptFocus);
    s.announceStatus(toastCopy("view.scriptFocus", !s.scriptFocus));
    return { status: "ok" };
  });

  registerCommand("view.waveformZoomIn", () => {
    const s = useDawStore.getState();
    if (!s.project) return NO_PROJECT;
    s.nudgeWaveformAmp("in");
    announceWaveformAmp();
    return { status: "ok" };
  });

  registerCommand("view.waveformZoomOut", () => {
    const s = useDawStore.getState();
    if (!s.project) return NO_PROJECT;
    s.nudgeWaveformAmp("out");
    announceWaveformAmp();
    return { status: "ok" };
  });

  registerCommand("view.fitTracksHeight", () => {
    const s = useDawStore.getState();
    s.toggleFitTracksHeight();
    const mode = useDawStore.getState().laneHeightMode;
    s.announceStatus(toastCopy("view.trackHeightMode", mode === "fit"));
    return { status: "ok" };
  });

  registerCommand("view.toggleSnap", () => {
    const s = useDawStore.getState();
    if (!s.project) return NO_PROJECT;
    const snapEnabled = !s.snapEnabled;
    s.setSnapEnabled(snapEnabled);
    s.announceStatus(toastCopy("view.snap", snapEnabled));
    return { status: "ok" };
  });

  registerCommand("view.trackHeightIncrease", () => {
    const s = useDawStore.getState();
    s.stepLaneHeight("up");
    const px = useDawStore.getState().laneHeightPx;
    s.announceStatus(toastCopy("view.trackHeight", px));
    return { status: "ok" };
  });

  registerCommand("view.trackHeightDecrease", () => {
    const s = useDawStore.getState();
    s.stepLaneHeight("down");
    const px = useDawStore.getState().laneHeightPx;
    s.announceStatus(toastCopy("view.trackHeight", px));
    return { status: "ok" };
  });

  // A volume still in its save delay goes first, so undo takes it back
  // instead of the step before it.
}

export function registerTranscriptViewCommands(): void {
  registerCommand("transcript.findReplace", () => {
    const state = useDawStore.getState();
    const available = fixTextAvailability(state);
    if (!available.ok) return { status: "disabled", reason: available.reason };
    state.openStage("edit");
    state.setScriptCollapsed(false);
    // A Script with no room opens in Script focus; Find opens there, never shuts unseen.
    const unseen = state.showScript();
    const opening = unseen || !state.chrome.transcriptFindReplaceOpen;
    // From another stage, whether the Script has room is not known yet.
    if (opening && state.stage !== "edit") state.setPendingScriptShow(true);
    useDawStore.getState().setTranscriptFindReplaceOpen(opening);
    return { status: "ok" };
  });

  registerCommand("view.showCutAway", () => {
    useDawStore.getState().toggleShowCutAwayUtterances();
    return { status: "ok" };
  });
}

export function registerPaletteCommands(): void {
  registerCommand("ui.toggleCommandPalette", () => {
    useDawStore.getState().toggleCommandPalette();
    return { status: "ok" };
  });
}
