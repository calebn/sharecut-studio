import type { StateCreator } from "zustand";
import type {
  DeliverView,
  EditSurface,
  InviteGroup,
  OutputId,
  ReviewSection,
  StageId,
  StageSheet,
  StageView,
} from "../types/stage";
import {
  readScriptCollapsed,
  readScriptFocus,
  writeLastStage,
  writeScriptCollapsed,
  writeScriptFocus,
} from "../utils/stagePref";
import {
  afterTransport,
  composerPatch,
  initialSession,
} from "./composerSession";
import { deliverVisibleOutputs } from "./deliverLinks";
import { stageRoleOf, stagesForRole } from "./stageRoutes";
import { unshuttledRate } from "./transportSlice";
import type { DawStore } from "./types";

/**
 * A Record session target, as `record.setTarget` takes it. Structurally the
 * record module's `SessionTarget`; written out here so the store (which the
 * e2e type-check also loads) does not import the record module.
 */
export type SourceSpan = {
  track_id: string;
  source_id: string | null;
  src_lo_ms: number;
  src_hi_ms: number;
  tl_lo_ms: number;
  tl_hi_ms: number;
};

export type PendingRecordTarget =
  | { kind: "start" }
  | { kind: "end" }
  | {
      kind: "insert";
      at_sec: number;
      source_map?: SourceSpan[];
    }
  | {
      kind: "replace";
      from_sec: number;
      to_sec: number;
      track_ids: string[];
      /** The selected words, so the speaker can read the line; never sent. */
      script?: string;
      source_map?: SourceSpan[];
    };

export type PendingRecordWire =
  | { kind: "start" }
  | { kind: "end" }
  | { kind: "insert"; at_sec: number }
  | { kind: "replace"; from_sec: number; to_sec: number; track_ids: string[] };

/** The line to read for a Replace over words: kept with the open room while its target is that Replace. */
export type RecordScript = {
  fromSec: number;
  toSec: number;
  trackIds: string[];
  text: string;
};

export type EditWordReveal = Readonly<{
  trackId: string;
  sourceId: string | null;
  wordIndex: number;
  focus?: true;
}>;

export type PendingDeliverItem = Readonly<{
  output: OutputId;
  item: string;
  seq: number;
}>;

type StageOpenOptions = {
  section?: ReviewSection;
  /** Open this sheet on the new stage. */
  sheet?: StageSheet;
  /** Deep-linked Deliver output sub-page. */
  output?: OutputId;
  /** Optional item target inside the deep-linked Deliver output (`chapters/<id>`, `clips/<id>`, `intro`, `part`, `transcript`, `daw`). */
  item?: string;
  /** Originating stage when deep-linking into Deliver so back can return. */
  from?: StageId;
  /** True when re-selecting the Deliver stage should return an open page to landing. */
  returnToList?: boolean;
};

export interface StageSliceState {
  stage: StageId;
  editVisit: symbol | null;
  /** Zoom, scroll and pane offsets each stage left behind. */
  stageViews: Partial<Record<StageId, StageView>>;
  reviewSection: ReviewSection;
  editSurface: EditSurface;
  openSheet: StageSheet | null;
  /** Which Invite sheet group to open at: the Record links, from the empty Person tile. Cleared when the sheet closes. */
  inviteAt: InviteGroup | null;
  scriptCollapsed: boolean;
  scriptFocus: boolean;
  /** A short touch screen's lanes took the Script's room: only Script focus draws it. Not stored. */
  scriptYields: boolean;
  /** A command asked for the Script from another stage; the mounted Script opens Script focus if it yields. */
  pendingScriptShow: boolean;
  /** The Script header shows its own Clear selection, so the Action bar leaves Clear to it. */
  scriptHeaderClear: boolean;
  /** The landing stage has been chosen for this project, by rule or by the person. */
  landingSettled: boolean;
  pendingRecordTarget: PendingRecordTarget | null;
  /**
   * The Review item the Record card's Review pickup asked to open on. The
   * Review queue reads it once when it mounts, then clears it. Leaving for any
   * stage but Review and a project switch drop it. Memory only.
   */
  pendingReviewItem: string | null;
  /**
   * The words under the Session target chip while the room's target is the
   * Replace over this span. Set when the pending target is sent, cleared when
   * the host picks a different target, leaves Record or changes project.
   * Memory only.
   */
  recordScript: RecordScript | null;
  pendingEditWordReveal: EditWordReveal | null;
  pendingDeliverItem: PendingDeliverItem | null;
  deliverView: DeliverView;
  /**
   * Switch stage, or deep-link into one with `options`. In one write it saves
   * the leaving stage's view, restores the arriving one's, closes sheets and
   * routes keys; never from an unmount effect.
   */
  openStage: (stage: StageId, options?: StageOpenOptions) => void;
  setPendingRecordTarget: (target: PendingRecordTarget | null) => void;
  setPendingReviewItem: (id: string | null) => void;
  setRecordScript: (script: RecordScript | null) => void;
  requestEditWordReveal: (word: EditWordReveal) => EditWordReveal;
  consumeEditWordReveal: (request: EditWordReveal) => boolean;
  setReviewSection: (section: ReviewSection) => void;
  setEditSurface: (surface: EditSurface) => void;
  setOpenSheet: (sheet: StageSheet | null) => void;
  /** Opens the Invite sheet, at a group when asked. */
  openInvite: (at?: InviteGroup) => void;
  setScriptCollapsed: (on: boolean) => void;
  setScriptFocus: (on: boolean) => void;
  /**
   * For whatever needs the Script on screen: one with no room
   * ({@link scriptYields}) opens in Script focus. True when this opened it.
   */
  showScript: () => boolean;
  setScriptYields: (on: boolean) => void;
  setPendingScriptShow: (on: boolean) => void;
  setScriptHeaderClear: (shown: boolean) => void;
  setPanelScroll: (stage: StageId, key: string, top: number) => void;
  markLandingSettled: () => void;
  setDeliverView: (patch: Partial<DeliverView>) => void;
  requestBenchFocus: () => void;
  setPendingDeliverItem: (item: PendingDeliverItem | null) => void;
}

let deliverItemSeq = 1;

const DELIVER_VIEW_INITIAL: DeliverView = {
  open: null,
  pageOpen: false,
  personOpened: false,
  fromFeed: false,
  origin: null,
  expanded: { transcript: false, daw: false },
  readinessOpen: null,
  benchFocus: 0,
  rowFocus: 0,
};

/** Stage state tied to one project; `hydrate` clears it when the project path changes. */
export function stageProjectInitial(guestMode: string | null = null) {
  const stage =
    guestMode == null ? "edit" : stagesForRole(stageRoleOf(guestMode))[0]!;
  return {
    stage,
    editVisit: stage === "edit" ? Symbol() : null,
    afterCut: null,
    stageViews: {} as Partial<Record<StageId, StageView>>,
    openSheet: null as StageSheet | null,
    inviteAt: null as InviteGroup | null,
    landingSettled: false,
    pendingRecordTarget: null as PendingRecordTarget | null,
    pendingReviewItem: null as string | null,
    recordScript: null as RecordScript | null,
    pendingEditWordReveal: null as EditWordReveal | null,
    pendingScriptShow: false,
    pendingDeliverItem: null as PendingDeliverItem | null,
    deliverView: DELIVER_VIEW_INITIAL,
  };
}

export const createStageSlice: StateCreator<
  DawStore,
  [],
  [],
  StageSliceState
> = (set, get) => {
  const openStage = (requested: StageId, options: StageOpenOptions = {}) => {
    const prev = get().stage;
    const role = stageRoleOf(get().guestMode);
    const allowedStages = stagesForRole(role);
    const next = allowedStages.includes(requested)
      ? requested
      : (allowedStages[0] ?? "review");
    const visibleOutputs =
      next === "deliver" ? deliverVisibleOutputs(role) : [];
    const resolvedOutput =
      next === "deliver" &&
      options.output &&
      visibleOutputs.includes(options.output)
        ? options.output
        : undefined;
    const resolvedItem =
      resolvedOutput && options.item
        ? {
            output: resolvedOutput,
            item: options.item,
            seq: deliverItemSeq++,
          }
        : null;
    const expandedPatchForTarget = (
      current: DeliverView["expanded"],
    ): DeliverView["expanded"] => {
      if (resolvedOutput !== "episode" || !options.item) return current;
      if (options.item === "transcript")
        return { ...current, transcript: true };
      if (options.item === "daw") return { ...current, daw: true };
      return current;
    };
    if (next === "record" && next !== prev) get().stopFollow("local");
    set((s) => {
      const sheet = options.sheet ?? null;
      const section = options.section ?? s.reviewSection;
      const revealWord = next === "edit" ? s.pendingEditWordReveal : null;
      const revealPatch = revealWord
        ? { editSurface: "text" as const, scriptCollapsed: false }
        : {};
      const savedEditView = s.stageViews.edit;
      const stageViews =
        revealWord && savedEditView
          ? {
              ...s.stageViews,
              edit: {
                ...savedEditView,
                panelScroll: Object.fromEntries(
                  Object.entries(savedEditView.panelScroll).filter(
                    ([key]) => key !== "script",
                  ),
                ),
              },
            }
          : s.stageViews;
      if (next === prev) {
        const deliverPatch =
          next === "deliver"
            ? resolvedOutput
              ? {
                  pendingDeliverItem: resolvedItem,
                  deliverView: {
                    ...s.deliverView,
                    open: resolvedOutput,
                    pageOpen: true,
                    personOpened: true,
                    fromFeed: false,
                    origin: options.from ?? null,
                    expanded: expandedPatchForTarget(s.deliverView.expanded),
                    benchFocus: s.deliverView.benchFocus + 1,
                  },
                }
              : !options.sheet && options.returnToList && s.deliverView.pageOpen
                ? {
                    pendingDeliverItem: null,
                    deliverView: {
                      ...s.deliverView,
                      pageOpen: false,
                      personOpened: false,
                      fromFeed: false,
                      origin: null,
                      rowFocus: s.deliverView.rowFocus + 1,
                    },
                  }
                : options.output
                  ? {
                      pendingDeliverItem: null,
                      deliverView: {
                        ...s.deliverView,
                        fromFeed: false,
                        origin: options.from ?? null,
                      },
                    }
                  : {}
            : {};
        return {
          reviewSection: section,
          openSheet: sheet,
          inviteAt: null,
          stageViews,
          ...deliverPatch,
          ...revealPatch,
          ...(next === "edit"
            ? {}
            : { pendingEditWordReveal: null, pendingScriptShow: false }),
        };
      }
      const saved = s.stageViews[next];
      const viewsWithOutgoingStage = {
        ...stageViews,
        [prev]: {
          zoomPxPerSec: s.zoomPxPerSec,
          scrollLeft: s.scrollLeft,
          userZoomed: s.userZoomed,
          panelScroll: s.stageViews[prev]?.panelScroll ?? {},
        },
      };
      return {
        // A comment draft belongs to the Review stage it opened.
        ...(prev === "review" ? composerPatch(initialSession) : {}),
        // The pending target waits for Record's room, not for a later visit.
        // So does the line to read: it lives only while Record is open.
        ...(next === "record"
          ? {}
          : { pendingRecordTarget: null, recordScript: null }),
        ...(next === "review" ? {} : { pendingReviewItem: null }),
        ...(next !== "deliver"
          ? {
              pendingDeliverItem: null,
              deliverView: { ...s.deliverView, origin: null },
            }
          : {}),
        ...(next === "record"
          ? {
              isPlaying: false,
              sourcePreview: null,
              sourcePreviewGeneration: s.sourcePreviewGeneration + 1,
              sourcePreviewPositionSec: null,
              playUntilSec: null,
              ...unshuttledRate(s),
              ...(s.isPlaying ? afterTransport(s, false) : {}),
            }
          : {}),
        stage: next,
        ...(next === "deliver" && resolvedOutput
          ? {
              pendingDeliverItem: resolvedItem,
              deliverView: {
                ...s.deliverView,
                open: resolvedOutput,
                pageOpen: true,
                personOpened: true,
                fromFeed: false,
                origin: options.from ?? null,
                expanded: expandedPatchForTarget(s.deliverView.expanded),
                benchFocus: s.deliverView.benchFocus + 1,
              },
            }
          : next === "deliver" && options.output
            ? {
                pendingDeliverItem: null,
                deliverView: {
                  ...s.deliverView,
                  fromFeed: false,
                  origin: options.from ?? null,
                },
              }
            : {}),
        editVisit: next === "edit" ? Symbol() : null,
        afterCut: null,
        reviewSection: section,
        openSheet: sheet,
        inviteAt: null,
        timelineFocused: next === "edit",
        stageViews: viewsWithOutgoingStage,
        ...(saved
          ? {
              zoomPxPerSec: saved.zoomPxPerSec,
              scrollLeft: saved.scrollLeft,
              userZoomed: saved.userZoomed,
            }
          : { scrollLeft: 0, userZoomed: false }),
        landingSettled: true,
        ...revealPatch,
        pendingEditWordReveal: revealWord,
        ...(next === "edit" ? {} : { pendingScriptShow: false }),
      };
    });
    if (next !== prev && get().guestMode == null) {
      writeLastStage(get().projectPath, next);
    }
  };

  return {
    ...stageProjectInitial(),
    reviewSection: "queue",
    editSurface: "lanes",
    scriptCollapsed: readScriptCollapsed(),
    scriptFocus: readScriptFocus(),
    scriptYields: false,
    scriptHeaderClear: false,
    openStage,
    setPendingRecordTarget: (pendingRecordTarget) =>
      set({ pendingRecordTarget }),
    setPendingReviewItem: (pendingReviewItem) => set({ pendingReviewItem }),
    setRecordScript: (recordScript) => set({ recordScript }),
    requestEditWordReveal: (word) => {
      const request = Object.freeze({ ...word });
      set({ pendingEditWordReveal: request });
      return request;
    },
    consumeEditWordReveal: (request) => {
      let consumed = false;
      set((s) => {
        if (s.pendingEditWordReveal !== request) return {};
        consumed = true;
        return { pendingEditWordReveal: null };
      });
      return consumed;
    },
    setReviewSection: (reviewSection) => set({ reviewSection }),
    setEditSurface: (editSurface) => set({ editSurface }),
    setOpenSheet: (openSheet) => set({ openSheet, inviteAt: null }),
    openInvite: (at) => set({ openSheet: "invite", inviteAt: at ?? null }),
    setScriptCollapsed: (scriptCollapsed) => {
      set({ scriptCollapsed });
      writeScriptCollapsed(scriptCollapsed);
    },
    setScriptHeaderClear: (scriptHeaderClear) => set({ scriptHeaderClear }),
    setScriptYields: (scriptYields) => {
      if (get().scriptYields !== scriptYields) set({ scriptYields });
    },
    setPendingScriptShow: (pendingScriptShow) => set({ pendingScriptShow }),
    showScript: () => {
      const { scriptYields, scriptFocus, setScriptFocus } = get();
      if (!scriptYields || scriptFocus) return false;
      setScriptFocus(true);
      return true;
    },
    setScriptFocus: (scriptFocus) => {
      set({ scriptFocus });
      writeScriptFocus(scriptFocus);
    },
    setPanelScroll: (stage, key, top) =>
      set((s) => {
        const view = s.stageViews[stage];
        return {
          stageViews: {
            ...s.stageViews,
            [stage]: {
              zoomPxPerSec: view?.zoomPxPerSec ?? s.zoomPxPerSec,
              scrollLeft: view?.scrollLeft ?? 0,
              userZoomed: view?.userZoomed ?? false,
              panelScroll: { ...view?.panelScroll, [key]: top },
            },
          },
        };
      }),
    markLandingSettled: () => set({ landingSettled: true }),
    setDeliverView: (patch) =>
      set((s) => ({ deliverView: { ...s.deliverView, ...patch } })),
    requestBenchFocus: () =>
      set((s) => ({
        deliverView: {
          ...s.deliverView,
          benchFocus: s.deliverView.benchFocus + 1,
        },
      })),
    setPendingDeliverItem: (pendingDeliverItem) => set({ pendingDeliverItem }),
  };
};
