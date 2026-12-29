import type { StateCreator } from "zustand";
import { cssViewportWidth, readShell } from "../hooks/useViewportClass";
import { readHandheld } from "../utils/handheldScreen";
import {
  readLaneHeightPref,
  stepLaneHeightPx,
  writeLaneHeightPref,
} from "../utils/laneHeightPref";
import { initialPointerKind } from "../utils/pointerCapability";
import { readSnapPref, writeSnapPref } from "../utils/snapPref";
import {
  fixedLineOffsetPx,
  maxLogicalScrollLeft,
  measureTimelineColumns,
  timelineTimeViewportWidth,
  viewportCenterOffsetPx,
} from "../utils/timelineViewport";
import {
  DEFAULT_WAVEFORM_VIEW_PREF,
  writeWaveformViewPref,
} from "../utils/waveformViewPref";
import {
  anchoredZoomScroll,
  clampWaveformAmp,
  clampZoomPxPerSec,
  discreteZoomFactor,
  fitZoomPxPerSec,
  roundWaveformAmp,
  sessionSecOf,
  visiblePlayheadClientX,
} from "../utils/zoom";
import {
  noteZoomPointerClientX,
  peekZoomPointerClientX,
} from "../utils/zoomPointer";
import { inspectKeyOf } from "./selection";
import { transcriptSelectionFollowPatch } from "./selectionSlice";
import { timelineViewportRegistry } from "./timelineViewportRegistry";
import type {
  ChromeFlags,
  DawStore,
  LaneHeightMode,
  LayerVisibility,
  ShellBreakpoint,
  TranscriptInlineEditFailure,
} from "./types";
import {
  justAnnounced,
  mergedToastLabel,
  resetFeedbackRepeatForTests,
  SPOKEN_JOB_RESULT_LIMIT,
} from "./uiFeedback";
import { createUiFeedbackSlice, type UiFeedbackSlice } from "./uiFeedbackSlice";
import { chromeInitial, uiAlwaysInitial, uiProjectInitial } from "./uiInitial";

export {
  chromeInitial,
  justAnnounced,
  mergedToastLabel,
  resetFeedbackRepeatForTests,
  SPOKEN_JOB_RESULT_LIMIT,
  uiAlwaysInitial,
  uiProjectInitial,
};

/** Time-column width guess (px) for a shell whose timeline has not measured. */
export function estimateTimelineViewportWidth(bp: ShellBreakpoint): number {
  const w = cssViewportWidth();
  if (bp === "phone") return Math.max(200, w);
  if (bp === "tablet") return Math.max(200, w - 200);
  return Math.max(200, w - 500);
}

/** Save the waveform view of the open project (per browser). */
function persistWaveformView(s: DawStore): void {
  if (s.guestMode != null) return;
  writeWaveformViewPref(s.projectPath, {
    scale: s.waveformScale,
    amp: s.waveformAmpZoom,
    postFader: s.waveformPostFader,
  });
}

type UiSlice = UiFeedbackSlice &
  Pick<
    DawStore,
    | "highlightStaleRender"
    | "renderPreviewBusy"
    | "renderPreviewManual"
    | "renderPreviewOwnJobId"
    | "ingestBusy"
    | "ingestFileCount"
    | "ingestDropTrackId"
    | "feedbackToast"
    | "knownPeople"
    | "jobFeedback"
    | "jobResultStarts"
    | "spokenJobResultIds"
    | "zoomPxPerSec"
    | "waveformAmpZoom"
    | "waveformScale"
    | "waveformPostFader"
    | "pointerTrackId"
    | "setPointerTrackId"
    | "splitHoverSec"
    | "setSplitHoverSec"
    | "scrollLeft"
    | "timelineViewportWidth"
    | "setTimelineViewportWidth"
    | "resetTimelineViewportWidth"
    | "rangeArmed"
    | "rangeBusy"
    | "landedCut"
    | "markLandedCut"
    | "clearLandedCut"
    | "inspectorKey"
    | "setInspectorOpen"
    | "moreRequest"
    | "requestMore"
    | "setRangeArmed"
    | "rangeDraft"
    | "armRange"
    | "setRangeDraft"
    | "agentRangeScope"
    | "setAgentRangeScope"
    | "setRangeBusy"
    | "userZoomed"
    | "layers"
    | "commentDraft"
    | "composer"
    | "listenLoadFailed"
    | "transcriptFollowPlayhead"
    | "timelineFollowPlayhead"
    | "transcriptInlineEditRequest"
    | "setTranscriptInlineEditRequest"
    | "transcriptInlineEditFailure"
    | "chapterAddPending"
    | "chrome"
    | "setTranscriptFindReplaceOpen"
    | "showCutAwayUtterances"
    | "timelineFocused"
    | "shellBreakpoint"
    | "handheldLandscape"
    | "pointerKind"
    | "rulerCovered"
    | "selectionHit"
    | "inspectorSelection"
    | "timelineDragging"
    | "snapEnabled"
    | "laneHeightMode"
    | "laneHeightPx"
    | "drawnLaneHeightPx"
    | "setZoomPxPerSec"
    | "setWaveformAmpZoom"
    | "nudgeWaveformAmp"
    | "setWaveformScale"
    | "setWaveformPostFader"
    | "setScrollLeft"
    | "selectFromInspector"
    | "setTranscriptFollowPlayhead"
    | "setTimelineFollowPlayhead"
    | "toggleTranscriptFollowPlayhead"
    | "setTranscriptInlineEditFailure"
    | "setChapterAddPending"
    | "setShowCutAwayUtterances"
    | "toggleShowCutAwayUtterances"
    | "setTimelineFocused"
    | "markUserZoomed"
    | "applyAnchoredZoom"
    | "zoomToSpan"
    | "setLayerVisible"
    | "setListenLoadFailed"
    | "setShellBreakpoint"
    | "setHandheldLandscape"
    | "setPointerKind"
    | "setRulerCovered"
    | "setSelectionHit"
    | "setTimelineDragging"
    | "setSnapEnabled"
    | "setLaneHeightMode"
    | "toggleFitTracksHeight"
    | "stepLaneHeight"
    | "setDrawnLaneHeightPx"
    | "setCommandPaletteOpen"
    | "toggleCommandPalette"
    | "setExportRequested"
    | "prepareFocusTrackId"
    | "setPrepareFocusTrackId"
    | "guestExportGate"
    | "setGuestExportGate"
    | "setHostMcpDialogOpen"
    | "setHelpDialogOpen"
    | "setModelsSheetOpen"
    | "setSegmentLibraryOpen"
    | "setStorageSheetOpen"
    | "setSaveSegmentOpen"
    | "setInsertSegmentOpen"
    | "setSettingsSheetOpen"
    | "joinMutationInFlight"
    | "setJoinMutationInFlight"
    | "pendingDecisionInFlight"
    | "setPendingDecisionInFlight"
    | "pendingRetimeInFlight"
    | "setPendingRetimeInFlight"
    | "pendingRefineGate"
    | "setPendingRefineGate"
    | "joinDraft"
    | "setJoinDraft"
    | "rollPreview"
    | "setRollPreview"
    | "rippleTrim"
    | "rippleSettle"
    | "setRippleTrim"
    | "fitToWindow"
    | "measureTimelineViewport"
  >;

export const createUiSlice: StateCreator<DawStore, [], [], UiSlice> = (
  set,
  get,
) => {
  const lanePref = readLaneHeightPref();
  const setChrome = (patch: Partial<ChromeFlags>) =>
    set((s) => ({ chrome: { ...s.chrome, ...patch } }));
  return {
    ...uiAlwaysInitial(),
    ...uiProjectInitial(),
    ...createUiFeedbackSlice(set, get),

    zoomPxPerSec: 40,
    waveformAmpZoom: 1,
    waveformScale: DEFAULT_WAVEFORM_VIEW_PREF.scale,
    waveformPostFader: DEFAULT_WAVEFORM_VIEW_PREF.postFader,
    pointerTrackId: null as string | null,
    setPointerTrackId: (pointerTrackId) => set({ pointerTrackId }),
    splitHoverSec: null as number | null,
    setSplitHoverSec: (splitHoverSec) => {
      if (splitHoverSec !== get().splitHoverSec) {
        set({ splitHoverSec });
      }
    },
    scrollLeft: 0,
    // The shell's estimate until the timeline measures, so first-render
    // readers never see 0.
    timelineViewportWidth: estimateTimelineViewportWidth(readShell()),
    setTimelineViewportWidth: (px) => {
      // A hidden or zero-width scrollport measures 0: keep the shell estimate.
      const timelineViewportWidth =
        px > 0 ? px : estimateTimelineViewportWidth(get().shellBreakpoint);
      if (timelineViewportWidth !== get().timelineViewportWidth) {
        set({ timelineViewportWidth });
      }
    },
    resetTimelineViewportWidth: () =>
      get().setTimelineViewportWidth(
        estimateTimelineViewportWidth(get().shellBreakpoint),
      ),
    setRangeArmed: (rangeArmed) =>
      set({ rangeArmed, rangeDraft: null, agentRangeScope: null }),
    armRange: (rangeDraft) =>
      set({ rangeArmed: true, rangeDraft, agentRangeScope: null }),
    setRangeDraft: (rangeDraft) => set({ rangeDraft }),
    setAgentRangeScope: (agentRangeScope) => set({ agentRangeScope }),
    markLandedCut: (utterances, keys) =>
      set((s) => ({
        landedCut: {
          utterances,
          keys: new Set([
            ...(s.landedCut?.utterances === utterances ? s.landedCut.keys : []),
            ...keys,
          ]),
        },
      })),
    clearLandedCut: (utterances) =>
      set((s) =>
        s.landedCut !== null &&
        (utterances === undefined || s.landedCut.utterances === utterances)
          ? { landedCut: null }
          : s,
      ),
    setRangeBusy: (rangeBusy) =>
      set((s) => ({
        rangeBusy,
        afterCut: !rangeBusy && s.afterCut?.holdTabOnly ? null : s.afterCut,
        ...(rangeBusy
          ? {}
          : transcriptSelectionFollowPatch({ ...s, rangeBusy }, s.project)),
      })),
    inspectorKey: null as string | null,
    setInspectorOpen: (open) =>
      set((s) => ({
        inspectorKey: open ? inspectKeyOf(s.selection) : null,
      })),
    moreRequest: 0,
    requestMore: () => set((s) => ({ moreRequest: s.moreRequest + 1 })),
    userZoomed: false,
    layers: {
      showLevels: false,
      showSilence: true,
      showProsody: false,
    } satisfies LayerVisibility,
    listenLoadFailed: false,
    transcriptFollowPlayhead: true,
    transcriptInlineEditFailure: null as TranscriptInlineEditFailure | null,
    showCutAwayUtterances: false,
    timelineFocused: true,
    shellBreakpoint: readShell(),
    handheldLandscape: readHandheld(),
    // The capability baseline, so the first render has nothing to correct;
    // usePointerType() keeps it live from pointer events.
    pointerKind: initialPointerKind(),
    rulerCovered: new Set<string>() as ReadonlySet<string>,
    snapEnabled: readSnapPref(),
    laneHeightMode: lanePref.mode,
    laneHeightPx: lanePref.px,
    drawnLaneHeightPx: null as number | null,
    selectionHit: null,
    inspectorSelection: null,
    timelineDragging: false,
    setZoomPxPerSec: (zoomPxPerSec) =>
      set({
        zoomPxPerSec: clampZoomPxPerSec(zoomPxPerSec, sessionSecOf(get())),
      }),
    setWaveformAmpZoom: (waveformAmpZoom) => {
      set({ waveformAmpZoom: clampWaveformAmp(waveformAmpZoom) });
      persistWaveformView(get());
    },
    nudgeWaveformAmp: (direction) => {
      const cur = get().waveformAmpZoom;
      const next =
        direction === "in"
          ? cur * discreteZoomFactor("in")
          : cur * discreteZoomFactor("out");
      set({
        waveformAmpZoom: clampWaveformAmp(roundWaveformAmp(next)),
      });
      persistWaveformView(get());
    },
    setWaveformScale: (waveformScale) => {
      set({ waveformScale });
      persistWaveformView(get());
    },
    setWaveformPostFader: (waveformPostFader) => {
      set({ waveformPostFader });
      persistWaveformView(get());
    },
    setScrollLeft: (scrollLeft) => set({ scrollLeft }),
    selectFromInspector: (selection) => {
      set({ inspectorSelection: selection });
      get().setSelection(selection, { shownOn: [] });
    },
    setTranscriptFollowPlayhead: (transcriptFollowPlayhead) =>
      set({ transcriptFollowPlayhead }),
    setTimelineFollowPlayhead: (timelineFollowPlayhead) =>
      set((s) =>
        s.timelineFollowPlayhead === timelineFollowPlayhead
          ? s
          : { timelineFollowPlayhead },
      ),
    toggleTranscriptFollowPlayhead: () =>
      set((s) => ({ transcriptFollowPlayhead: !s.transcriptFollowPlayhead })),
    setTranscriptInlineEditRequest: (transcriptInlineEditRequest) =>
      set({ transcriptInlineEditRequest }),
    setTranscriptInlineEditFailure: (transcriptInlineEditFailure) =>
      set({ transcriptInlineEditFailure }),
    setChapterAddPending: (chapterAddPending) => set({ chapterAddPending }),
    setShowCutAwayUtterances: (showCutAwayUtterances) =>
      set({ showCutAwayUtterances }),
    toggleShowCutAwayUtterances: () =>
      set((s) => ({ showCutAwayUtterances: !s.showCutAwayUtterances })),
    setTimelineFocused: (timelineFocused) => set({ timelineFocused }),
    markUserZoomed: () => set({ userZoomed: true }),
    applyAnchoredZoom: (nextZoom, clientX) => {
      if (get().followingClientId) {
        get().stopFollow("local");
      }
      const el = timelineViewportRegistry.getTimelineElement();
      const currentZoom = get().zoomPxPerSec;
      const sessionSec = sessionSecOf(get());
      const z = clampZoomPxPerSec(nextZoom, sessionSec);
      if (!el) {
        set({ zoomPxPerSec: z, userZoomed: true });
        return;
      }
      const rect = el.getBoundingClientRect();
      const { headerOffsetPx: headerW, timeViewportPx: timeWidth } =
        measureTimelineColumns(el);
      // Sticky headers sit in the scrollport; time origin is to their right.
      const rectLeft = rect.left + headerW;
      if (clientX != null) {
        noteZoomPointerClientX(clientX);
      }
      const lead = timelineViewportRegistry.getLeadPx();
      // A fixed playhead's view may sit before time 0 (a scrub back from a
      // centered playhead); a zoom keeps that scroll but never opens it.
      const minScrollLeft = lead > 0 ? Math.min(0, get().scrollLeft) : 0;
      const endSec = get().project?.timeline_duration_sec ?? 0;
      if (lead > 0 && clientX == null) {
        // Command zoom (menu, keys) on a fixed playhead keeps the playhead's
        // time and its place in the view.
        const lineX = fixedLineOffsetPx(
          get().playheadSec,
          currentZoom,
          get().scrollLeft,
          timeWidth,
        );
        const scrollLeft = Math.min(
          maxLogicalScrollLeft(endSec, z),
          Math.max(minScrollLeft, get().playheadSec * z - lineX),
        );
        set({ zoomPxPerSec: z, scrollLeft, userZoomed: true });
        return;
      }
      const center = rectLeft + viewportCenterOffsetPx(timeWidth);
      // Command zoom keeps a visible playhead still (#533); pointer, then center.
      const playheadX =
        clientX == null
          ? visiblePlayheadClientX({
              playheadSec: get().playheadSec,
              zoomPxPerSec: currentZoom,
              scrollLeft: get().scrollLeft,
              rectLeft,
              viewportWidthPx: timeWidth,
            })
          : null;
      const anchorX =
        clientX ?? playheadX ?? peekZoomPointerClientX() ?? center;
      // Use store scroll/zoom so rapid pinch ticks do not re-anchor from a stale
      // DOM scrollLeft before useLayoutEffect applies the pending value.
      const { zoom, scrollLeft } = anchoredZoomScroll({
        currentZoom,
        nextZoom: z,
        clientX: anchorX,
        rectLeft,
        scrollLeft: get().scrollLeft,
        sessionSec,
        minScrollLeft,
        // A padded view's range ends with the session end at the left edge.
        maxScrollLeft: lead > 0 ? maxLogicalScrollLeft(endSec, z) : undefined,
      });
      // Store first; TimelineView applies el.scrollLeft in useLayoutEffect after
      // the wider (duration * zoom) content commits — avoids browser clamp.
      set({
        zoomPxPerSec: zoom,
        scrollLeft,
        userZoomed: true,
      });
    },
    zoomToSpan: (startSec, endSec, nextZoom) => {
      const el = timelineViewportRegistry.getTimelineElement();
      if (!el) {
        get().applyAnchoredZoom(nextZoom);
        return;
      }
      const { headerOffsetPx, timeViewportPx } = measureTimelineColumns(el);
      const centerPx = viewportCenterOffsetPx(timeViewportPx);
      // Center the span at the current zoom, then zoom about that center.
      set({
        scrollLeft: ((startSec + endSec) / 2) * get().zoomPxPerSec - centerPx,
      });
      get().applyAnchoredZoom(
        nextZoom,
        el.getBoundingClientRect().left + headerOffsetPx + centerPx,
      );
    },
    setLayerVisible: (key, visible) =>
      set((s) => ({ layers: { ...s.layers, [key]: visible } })),
    setListenLoadFailed: (listenLoadFailed) => set({ listenLoadFailed }),
    setHandheldLandscape: (handheldLandscape) => set({ handheldLandscape }),
    setShellBreakpoint: (shellBreakpoint) => {
      set({ shellBreakpoint });
      // Re-derive from the live timeline: a registered scrollport that measures
      // 0 (a remount mid shell switch) and no timeline at all both store the
      // new shell's estimate, never the previous shell's.
      get().setTimelineViewportWidth(get().measureTimelineViewport());
    },
    setPointerKind: (pointerKind) =>
      set((s) => (s.pointerKind === pointerKind ? s : { pointerKind })),
    setRulerCovered: (rulerCovered) =>
      set((s) =>
        rulerCovered.size === s.rulerCovered.size &&
        [...rulerCovered].every((key) => s.rulerCovered.has(key))
          ? s
          : { rulerCovered },
      ),
    setSelectionHit: (selectionHit) => set({ selectionHit }),
    setTimelineDragging: (timelineDragging) => {
      if (get().timelineDragging !== timelineDragging)
        set({ timelineDragging });
    },
    setSnapEnabled: (snapEnabled) => {
      set({ snapEnabled });
      writeSnapPref(snapEnabled);
    },
    setLaneHeightMode: (laneHeightMode: LaneHeightMode) => {
      set({ laneHeightMode });
      writeLaneHeightPref({ mode: laneHeightMode, px: get().laneHeightPx });
    },
    toggleFitTracksHeight: () =>
      get().setLaneHeightMode(get().laneHeightMode === "fit" ? "fixed" : "fit"),
    stepLaneHeight: (direction: "up" | "down") => {
      // From fit mode, step from the height the lanes are drawn at, so
      // Increase never shrinks them and Decrease never grows them.
      const { laneHeightMode, laneHeightPx: saved, drawnLaneHeightPx } = get();
      const from =
        laneHeightMode === "fit" && drawnLaneHeightPx != null
          ? drawnLaneHeightPx
          : saved;
      const laneHeightPx = stepLaneHeightPx(from, direction);
      set({ laneHeightMode: "fixed", laneHeightPx });
      writeLaneHeightPref({ mode: "fixed", px: laneHeightPx });
    },
    setDrawnLaneHeightPx: (drawnLaneHeightPx) => {
      if (get().drawnLaneHeightPx !== drawnLaneHeightPx) {
        set({ drawnLaneHeightPx });
      }
    },
    chrome: chromeInitial(),
    setTranscriptFindReplaceOpen: (on) =>
      setChrome({ transcriptFindReplaceOpen: on }),
    setCommandPaletteOpen: (on) => setChrome({ commandPaletteOpen: on }),
    toggleCommandPalette: () =>
      set((s) => ({
        chrome: {
          ...s.chrome,
          commandPaletteOpen: !s.chrome.commandPaletteOpen,
        },
      })),
    setExportRequested: (on) => setChrome({ exportRequested: on }),
    setPrepareFocusTrackId: (prepareFocusTrackId) =>
      set({ prepareFocusTrackId }),
    setGuestExportGate: (guestExportGate) => set({ guestExportGate }),
    setHostMcpDialogOpen: (on) => setChrome({ hostMcpDialogOpen: on }),
    setHelpDialogOpen: (on, step = "menu") =>
      setChrome({ helpDialogOpen: on, helpDialogStep: step }),
    setModelsSheetOpen: (on) => setChrome({ modelsSheetOpen: on }),
    setSegmentLibraryOpen: (on) => setChrome({ segmentLibraryOpen: on }),
    setStorageSheetOpen: (on) => setChrome({ storageSheetOpen: on }),
    setSaveSegmentOpen: (on) => setChrome({ saveSegmentOpen: on }),
    setInsertSegmentOpen: (on) => setChrome({ insertSegmentOpen: on }),
    setSettingsSheetOpen: (on) => setChrome({ settingsSheetOpen: on }),
    setJoinMutationInFlight: (joinMutationInFlight) =>
      set({ joinMutationInFlight }),
    setPendingDecisionInFlight: (pendingDecisionInFlight) =>
      set({ pendingDecisionInFlight }),
    setPendingRetimeInFlight: (pendingRetimeInFlight) =>
      set({ pendingRetimeInFlight }),
    setPendingRefineGate: (pendingRefineGate) => set({ pendingRefineGate }),
    setJoinDraft: (joinDraft) => set({ joinDraft }),
    setRollPreview: (rollPreview) => set({ rollPreview }),
    setRippleTrim: (rippleTrim, settle = true) =>
      set({ rippleTrim, rippleSettle: settle }),
    fitToWindow: (viewportWidth) => {
      const duration = sessionSecOf(get());
      if (duration > 0 && viewportWidth > 0) {
        timelineViewportRegistry.setVisualPan(null);
        timelineViewportRegistry.setLayoutProjection(null);
        const zoom = fitZoomPxPerSec(viewportWidth, duration);
        // The whole session fits, so a fit starts at time 0 and the playhead
        // sits at its place in it, fixed playhead or not.
        set({ zoomPxPerSec: zoom, scrollLeft: 0, userZoomed: false });
      }
    },
    measureTimelineViewport: () => {
      const el = timelineViewportRegistry.getTimelineElement();
      return el
        ? timelineTimeViewportWidth(el)
        : estimateTimelineViewportWidth(get().shellBreakpoint);
    },
  };
};
