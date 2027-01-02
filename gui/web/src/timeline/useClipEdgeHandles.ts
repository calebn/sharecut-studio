import {
  type FocusEvent,
  type KeyboardEvent,
  type PointerEvent,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { execute } from "../commands/execute";
import {
  type ClipHandleAction,
  registerFocusedClipHandle,
} from "../commands/focusedClipHandle";
import { keptLine } from "../comments/keptLine";
import { redisplayDrafts } from "../document/applyDocumentUpdate";
import { hasPendingLaneGeometry } from "../document/pendingDrafts";
import { saveClipEdge, TRIM_MODE, TRIM_WAITS_LINE } from "../edit/clipEdgeSave";
import { CLIP_HANDLE_STEPS } from "../edit/clipHandleSteps";
import { isHandleDrag } from "../edit/dragThreshold";
import { nudgeAxis, nudgeStep } from "../edit/nudge";
import { softBoundaries } from "../edit/nudgeBoundaries";
import { listenForDragInterrupt } from "../hooks/useInterruptCancel";
import { canApplyPass12 } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { TIME_EPS_SEC } from "../types/limits.generated";
import { errorMessage } from "../utils/apiError";
import { assertTrimWithinTimeline } from "../utils/ripplePreview";
import { toastCopy } from "../utils/toastCatalog";
import { hasTrimRange } from "../utils/trimLimits";
import type { ClipHandle } from "./ClipBlockView";
import {
  type Capture,
  type Context,
  captureLimits,
  clipEdgeTicks,
  type Draft,
  type Input,
  pointerCandidate,
  projectEdge,
  sameGeometry,
  sameTrimBounds,
} from "./clipEdgeHandleMath";
import type { PrecisionHandleFactory } from "./clipLaneEnv";
import { HIT_KINDS } from "./inputContract";
import { laneTravel } from "./lanePointer";
import {
  driverKey,
  registerPrecisionDriver,
} from "./precision/precisionDrivers";
import { mergeTicks } from "./snapOverlay";

export function useClipEdgeHandles(context: Context) {
  const projectPath = useDawStore((s) => s.projectPath);
  const projectEpoch = useDawStore((s) => s.projectEpoch);
  return useClipEdgeHandlesWithEnv({ ...context, projectPath, projectEpoch });
}

type EdgeViewState = {
  draft: Draft | null;
  bumped: ClipHandle | null;
  altHeld: boolean;
};

const IDLE_EDGE_VIEW: EdgeViewState = {
  draft: null,
  bumped: null,
  altHeld: false,
};

type EdgeContext = Context & {
  projectPath: string;
  projectEpoch: number;
  registerPrecision?: (
    clipId: string,
    getDriver: PrecisionHandleFactory,
  ) => () => void;
};

type EdgeFocus = {
  handle: ClipHandle;
  element: HTMLButtonElement;
  path: string;
  epoch: number;
  clipId: string;
  trackId: string;
  dispose(): void;
};

type EdgeEngine = ReturnType<typeof createEdgeEngine>;

type EdgeState = {
  context: EdgeContext;
  mounted: boolean;
  draft: Draft | null;
  watch: AbortController | null;
  travel: (clientX: number) => number;
  keyStopped: boolean;
  atLimit: boolean;
  focus: EdgeFocus | null;
  engine: EdgeEngine | null;
  setEdgeView: React.Dispatch<React.SetStateAction<EdgeViewState>>;
};

function commandForEdgeHandle(handle: ClipHandle) {
  return handle.startsWith("fade") ? "edit.setClipFade" : "edit.trimClipEdge";
}

function createEdgeDraftOps(state: EdgeState) {
  const setBumped = (nextBumped: ClipHandle | null) => {
    if (!state.mounted) return;
    state.setEdgeView((prev) =>
      prev.bumped === nextBumped ? prev : { ...prev, bumped: nextBumped },
    );
  };
  const setAltHeld = (nextAltHeld: boolean) => {
    if (!state.mounted) return;
    state.setEdgeView((prev) =>
      prev.altHeld === nextAltHeld ? prev : { ...prev, altHeld: nextAltHeld },
    );
  };
  const cancel = () => {
    if (state.draft?.phase === "preview") {
      useDawStore.getState().endGestureFeedback();
      publish(null);
    }
  };
  const publish = (next: Draft | null) => {
    const watching = next?.phase === "preview" && next.input.kind === "pointer";
    if (!watching && state.watch) {
      state.watch.abort();
      state.watch = null;
    } else if (watching && !state.watch) {
      const watch = new AbortController();
      state.watch = watch;
      listenForDragInterrupt(() => cancel(), watch.signal);
    }
    const clearLimit = !next && state.atLimit;
    if (clearLimit) {
      state.atLimit = false;
    }
    state.draft = next;
    if (state.mounted) {
      state.setEdgeView((prev) =>
        next == null && !clearLimit
          ? prev.draft == null && !prev.altHeld && prev.bumped == null
            ? prev
            : IDLE_EDGE_VIEW
          : {
              draft: next,
              bumped: clearLimit ? null : prev.bumped,
              altHeld: next ? prev.altHeld : false,
            },
      );
    }
  };
  const fresh = (capture: Capture) => {
    const s = useDawStore.getState();
    const c = state.context;
    const project = s.projectEditBasis();
    const lane = project?.clips.tracks[capture.clip.track_id] ?? [];
    const index = lane.findIndex((row) => row.id === capture.clip.id);
    const savedClip = lane[index];
    const savedGeometryMatches =
      (project == null && s.project == null) ||
      (savedClip != null &&
        sameGeometry(savedClip, capture.clip) &&
        sameTrimBounds(lane, index, capture));
    return (
      state.mounted &&
      !s.joinMutationInFlight &&
      savedGeometryMatches &&
      s.projectPath === capture.projectPath &&
      s.projectEpoch === capture.projectEpoch &&
      canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities) &&
      c.trackId === capture.trackId &&
      sameGeometry(c.clip, capture.clip) &&
      c.neighborSourceLo === capture.neighborSourceLo &&
      c.neighborSourceHi === capture.neighborSourceHi
    );
  };
  return { setBumped, setAltHeld, publish, cancel, fresh };
}

type EdgeDraftOps = ReturnType<typeof createEdgeDraftOps>;

function createEdgeBegin(state: EdgeState, ops: EdgeDraftOps) {
  return (handle: ClipHandle, input: Input): Draft | null => {
    if (state.draft) return null;
    const s = useDawStore.getState();
    if (
      s.joinMutationInFlight ||
      !canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities)
    )
      return null;
    const c = state.context;
    if (handle.startsWith("trim") && hasPendingLaneGeometry(c.trackId)) {
      s.announceStatus(TRIM_WAITS_LINE);
      return null;
    }
    const limits = captureLimits(c.clip);
    const edge = handle.endsWith("in") ? "in" : "out";
    // A timing correction can leave an edge no legal range (`trim_no_legal_range`):
    // the handle then neither previews nor saves.
    if (handle.startsWith("trim") && limits && !hasTrimRange(limits[edge]))
      return null;
    const capture: Capture = {
      limits,
      clip: c.clip,
      trackId: c.trackId,
      neighborSourceLo: c.neighborSourceLo,
      neighborSourceHi: c.neighborSourceHi,
      zoomPxPerSec: c.zoomPxPerSec,
      // A trim also snaps to other clips' edges and the playhead, where the
      // same Snap switch and magnet apply.
      ticks: handle.startsWith("trim")
        ? mergeTicks(
            c.getTicks(),
            clipEdgeTicks(c.clip, edge, limits?.[edge] ?? null),
            TIME_EPS_SEC,
          )
        : [...c.getTicks()],
      projectPath: s.projectPath,
      projectEpoch: s.projectEpoch,
    };
    if (!ops.fresh(capture)) return null;
    const next: Draft = handle.startsWith("fade")
      ? {
          phase: "preview",
          kind: "fade",
          edge,
          capture,
          input,
          preview: { edge, inMs: c.clip.fade_in_ms, outMs: c.clip.fade_out_ms },
        }
      : {
          phase: "preview",
          kind: "trim",
          edge,
          capture,
          input,
          preview: {
            edge,
            mode: TRIM_MODE,
            sourceStart: c.clip.source_start,
            sourceEnd: c.clip.source_end,
          },
        };
    ops.publish(next);
    c.onSelect(c.clip.id);
    return next;
  };
}

function createEdgeUpdateDrag(state: EdgeState, ops: EdgeDraftOps) {
  const update = (d: Draft, candidate: number) => {
    if (!ops.fresh(d.capture)) {
      ops.publish(null);
      return;
    }
    const next = projectEdge(d, candidate);
    const project = useDawStore.getState().projectEditBasis();
    try {
      if (next.kind === "trim" && project) {
        assertTrimWithinTimeline(
          project,
          next.capture.trackId,
          next.capture.clip.id,
          next.edge,
          next.edge === "in"
            ? next.preview.sourceStart
            : next.preview.sourceEnd,
          next.preview.mode,
        );
      }
      ops.publish(next);
      return true;
    } catch (error) {
      useDawStore
        .getState()
        .announceStatus(
          toastCopy("action.failed", "Clip edit", errorMessage(error)),
          { tone: "error" },
        );
      return false;
    }
  };
  /**
   * A pointer drag to `candidate`: past a hard limit (the source's start or
   * end, a neighbour, a fade's clip) it stops there, with the nudge's bump
   * and note, as a held nudge does (#1135).
   */
  const drag = (d: Draft, candidate: number) => {
    const next = projectEdge(d, candidate);
    const value =
      next.kind === "fade"
        ? next.edge === "in"
          ? next.preview.inMs
          : next.preview.outMs
        : next.edge === "in"
          ? next.preview.sourceStart
          : next.preview.sourceEnd;
    const limited = Math.abs(value - candidate) > 1e-6;
    if (limited !== state.atLimit) {
      state.atLimit = limited;
      const handle: ClipHandle = `${d.kind}-${d.edge}`;
      ops.setBumped(limited ? handle : null);
      if (limited) {
        useDawStore
          .getState()
          .announceStatus(
            toastCopy("timeline.targetAtLimit", HIT_KINDS[handle].label),
            { gesture: true },
          );
      }
    }
    update(d, candidate);
  };
  return { update, drag };
}

function createEdgeFinish(state: EdgeState, ops: EdgeDraftOps) {
  return async () => {
    const d = state.draft;
    if (!d || d.phase !== "preview") return;
    useDawStore.getState().endGestureFeedback();
    if (!ops.fresh(d.capture)) {
      ops.publish(null);
      return;
    }
    const c = d.capture;
    const clip = c.clip;
    const changed =
      d.kind === "fade"
        ? d.preview.inMs !== clip.fade_in_ms ||
          d.preview.outMs !== clip.fade_out_ms
        : Math.abs(d.preview.sourceStart - clip.source_start) > 1e-9 ||
          Math.abs(d.preview.sourceEnd - clip.source_end) > 1e-9;
    if (!changed) {
      ops.publish(null);
      return;
    }
    const owner: Draft = { ...d, phase: "committing" };
    ops.publish(owner);
    try {
      const saved = await saveClipEdge(
        c.projectPath,
        clip,
        d.kind === "fade"
          ? { kind: "fade", inMs: d.preview.inMs, outMs: d.preview.outMs }
          : {
              kind: "trim",
              edge: d.edge,
              mode: d.preview.mode,
              sourceSec:
                d.edge === "in" ? d.preview.sourceStart : d.preview.sourceEnd,
            },
        () => ops.fresh(c),
      );
      if (!saved) return;
      // The saved reply has replaced the clip's geometry by now, so freshness
      // would always read stale: only a switched project silences the toast.
      const after = useDawStore.getState();
      if (
        after.projectPath === c.projectPath &&
        after.projectEpoch === c.projectEpoch
      ) {
        if (d.kind === "fade" && saved.queued) redisplayDrafts();
        const noun = d.kind === "fade" ? "Fade" : "Trim";
        after.announceStatus(
          saved.queued
            ? keptLine(noun, null)
            : toastCopy("timeline.edgeSaved", noun),
          { undo: saved.undo },
        );
      }
    } catch (error) {
      // A fade or trim that is still in flight is shown over the saved clip, so
      // the clip the gesture captured no longer matches what is on screen:
      // only a switched project silences the failure.
      const after = useDawStore.getState();
      if (
        after.projectPath === c.projectPath &&
        after.projectEpoch === c.projectEpoch
      )
        useDawStore
          .getState()
          .announceStatus(
            toastCopy("action.failed", "Clip edit", errorMessage(error)),
            { tone: "error" },
          );
    } finally {
      if (state.draft === owner) ops.publish(null);
    }
  };
}

function createEdgeRun(
  state: EdgeState,
  ops: EdgeDraftOps,
  begin: ReturnType<typeof createEdgeBegin>,
  update: (d: Draft, candidate: number) => boolean | undefined,
  finish: () => Promise<void>,
) {
  return (handle: ClipHandle, action: ClipHandleAction) => {
    const focus = state.focus;
    const s = useDawStore.getState();
    const c = state.context;
    if (
      !focus ||
      focus.handle !== handle ||
      focus.path !== s.projectPath ||
      focus.epoch !== s.projectEpoch ||
      focus.clipId !== c.clip.id ||
      focus.trackId !== c.trackId
    ) {
      return { status: "disabled" as const, reason: "Clip focus changed" };
    }
    if (action.phase === "finish") {
      const d = state.draft;
      if (
        d?.input.kind !== "keyboard" ||
        (action.key && action.key !== d.input.key)
      )
        return { status: "ok" as const };
      return finish().then(() => ({ status: "ok" as const }));
    }
    const key = action.direction === -1 ? "ArrowLeft" : "ArrowRight";
    if (!state.draft) state.keyStopped = false;
    const d = state.draft ?? begin(handle, { kind: "keyboard", key });
    if (!d || d.phase !== "preview" || d.input.kind !== "keyboard")
      return { status: "disabled" as const, reason: "Clip edit in progress" };
    const current =
      d.kind === "fade"
        ? d.edge === "in"
          ? d.preview.inMs
          : d.preview.outMs
        : d.edge === "in"
          ? d.preview.sourceStart
          : d.preview.sourceEnd;
    const step = CLIP_HANDLE_STEPS[d.kind][action.shift ? "large" : "small"];
    const direction =
      d.kind === "fade" && d.edge === "out"
        ? -action.direction
        : action.direction;
    // The sheet's held nudges and these keys share one step: hard limits
    // always stop it, and a held key stops at a soft boundary that a fresh
    // press then crosses (#1115).
    if (action.held && state.keyStopped) return { status: "ok" as const };
    state.keyStopped = false;
    const project = s.projectEditBasis();
    const axis = project
      ? nudgeAxis(project, {
          kind: d.kind,
          trackId: c.trackId,
          clipId: c.clip.id,
          edge: d.edge,
        })
      : null;
    if (!project || !axis) {
      update(d, current + direction * step);
      return { status: "ok" as const };
    }
    const boundaries = axis.mover
      ? softBoundaries(project, axis.mover, useDawStore.getState().playheadSec)
      : [];
    const next = nudgeStep(
      axis,
      boundaries,
      current,
      direction * step,
      action.held,
    );
    if (update(d, next.value) === false) {
      state.keyStopped = true;
      ops.setBumped(handle);
      return { status: "ok" as const };
    }
    if (next.stop && action.held) {
      state.keyStopped = true;
      ops.setBumped(handle);
      const name = HIT_KINDS[handle].label;
      s.announceStatus(
        next.stop.kind === "boundary"
          ? toastCopy(
              "timeline.targetStoppedAt",
              name,
              next.stop.boundary.label,
            )
          : toastCopy("timeline.targetAtLimit", name),
        { gesture: true },
      );
    }
    return { status: "ok" as const };
  };
}

function createEdgePointerHandlers(
  state: EdgeState,
  ops: ReturnType<typeof createEdgeDraftOps>,
  begin: ReturnType<typeof createEdgeBegin>,
  update: ReturnType<typeof createEdgeUpdateDrag>["update"],
  drag: ReturnType<typeof createEdgeUpdateDrag>["drag"],
  finish: ReturnType<typeof createEdgeFinish>,
) {
  const latestAdapter = {
    get current() {
      return state.context;
    },
  };
  return {
    onPointerDown: (
      handle: ClipHandle,
      event: PointerEvent<HTMLButtonElement>,
    ): boolean => {
      event.stopPropagation();
      event.preventDefault();
      const live = state.draft;
      if (
        live?.input.kind === "pointer" &&
        live.input.pointerId !== event.pointerId
      )
        return false;
      ops.cancel();
      const d = begin(handle, {
        kind: "pointer",
        pointerId: event.pointerId,
        originX: event.clientX,
      });
      if (!d) return false;
      state.travel = laneTravel(
        event.currentTarget,
        event.clientX,
        latestAdapter,
      );
      try {
        event.currentTarget.setPointerCapture(event.pointerId);
      } catch {}
      return true;
    },
    onPointerMove: (event: PointerEvent<HTMLButtonElement>) => {
      const d = state.draft;
      if (
        !d ||
        d.phase !== "preview" ||
        d.input.kind !== "pointer" ||
        d.input.pointerId !== event.pointerId
      )
        return;
      ops.setAltHeld(event.altKey);
      drag(d, pointerCandidate(d, state.travel(event.clientX), event));
    },
    onPointerUp: (event: PointerEvent<HTMLButtonElement>) => {
      const d = state.draft;
      if (
        !d ||
        d.input.kind !== "pointer" ||
        d.input.pointerId !== event.pointerId
      )
        return;
      if (!isHandleDrag(d.input.originX, event.clientX)) {
        ops.cancel();
        return;
      }
      update(d, pointerCandidate(d, state.travel(event.clientX), event));
      void finish();
    },
    onPointerCancel: (event: PointerEvent<HTMLButtonElement>) => {
      const d = state.draft;
      if (
        !d ||
        d.input.kind !== "pointer" ||
        d.input.pointerId !== event.pointerId
      )
        return;
      ops.cancel();
    },
  };
}

function createEdgeFocusHandlers(
  state: EdgeState,
  ops: ReturnType<typeof createEdgeDraftOps>,
  run: ReturnType<typeof createEdgeRun>,
) {
  return {
    onFocus: (handle: ClipHandle, event: FocusEvent<HTMLButtonElement>) => {
      const s = useDawStore.getState();
      const c = state.context;
      state.focus?.dispose();
      const dispose = registerFocusedClipHandle({
        kind: handle.startsWith("fade") ? "fade" : "trim",
        run: (action) => run(handle, action),
        cancel: () => ops.cancel(),
      });
      state.focus = {
        handle,
        element: event.currentTarget,
        path: s.projectPath,
        epoch: s.projectEpoch,
        clipId: c.clip.id,
        trackId: c.trackId,
        dispose,
      };
    },
    onBlur: (handle: ClipHandle) => {
      if (state.focus?.handle !== handle) return;
      void execute(commandForEdgeHandle(handle), { phase: "finish" });
      state.focus.dispose();
      state.focus = null;
    },
    onKeyUp: (handle: ClipHandle, event: KeyboardEvent<HTMLButtonElement>) => {
      if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        ops.setBumped(null);
        void execute(commandForEdgeHandle(handle), {
          phase: "finish",
          key: event.key,
        });
      }
    },
    onKeyDown: (
      _handle: ClipHandle,
      event: KeyboardEvent<HTMLButtonElement>,
    ) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        ops.cancel();
      }
    },
  };
}

function createEdgeEngine(state: EdgeState) {
  const ops = createEdgeDraftOps(state);
  const begin = createEdgeBegin(state, ops);
  const { update, drag } = createEdgeUpdateDrag(state, ops);
  const finish = createEdgeFinish(state, ops);
  const run = createEdgeRun(state, ops, begin, update, finish);
  return {
    ops,
    precision: {
      begin: (handle: ClipHandle) =>
        begin(handle, { kind: "precision" }) != null,
      show: (value: number) => {
        const d = state.draft;
        if (d?.phase === "preview" && d.input.kind === "precision") {
          update(d, value);
        }
      },
      commit: finish,
      cancel: () => {
        if (state.draft?.input.kind === "precision") ops.cancel();
      },
    },
    ...createEdgeFocusHandlers(state, ops, run),
    ...createEdgePointerHandlers(state, ops, begin, update, drag, finish),
  };
}

function ensureEdgeEngine(state: EdgeState): EdgeEngine {
  return (state.engine ??= createEdgeEngine(state));
}

function createEdgeHandlerShell(stateRef: { current: EdgeState }) {
  return {
    onFocus: (handle: ClipHandle, event: FocusEvent<HTMLButtonElement>) =>
      ensureEdgeEngine(stateRef.current).onFocus(handle, event),
    onBlur: (handle: ClipHandle) => stateRef.current.engine?.onBlur(handle),
    onKeyUp: (handle: ClipHandle, event: KeyboardEvent<HTMLButtonElement>) =>
      stateRef.current.engine?.onKeyUp(handle, event),
    onKeyDown: (handle: ClipHandle, event: KeyboardEvent<HTMLButtonElement>) =>
      stateRef.current.engine?.onKeyDown(handle, event),
    onPointerDown: (
      handle: ClipHandle,
      event: PointerEvent<HTMLButtonElement>,
    ) => ensureEdgeEngine(stateRef.current).onPointerDown(handle, event),
    onPointerMove: (event: PointerEvent<HTMLButtonElement>) =>
      stateRef.current.engine?.onPointerMove(event),
    onPointerUp: (event: PointerEvent<HTMLButtonElement>) =>
      stateRef.current.engine?.onPointerUp(event),
    onPointerCancel: (event: PointerEvent<HTMLButtonElement>) =>
      stateRef.current.engine?.onPointerCancel(event),
  };
}

export function useClipEdgeHandlesWithEnv(context: EdgeContext) {
  const [edgeView, setEdgeView] = useState<EdgeViewState>(IDLE_EDGE_VIEW);
  const stateRef = useRef<EdgeState | null>(null);
  if (stateRef.current === null) {
    stateRef.current = {
      context,
      mounted: true,
      draft: null,
      watch: null,
      travel: () => 0,
      keyStopped: false,
      atLimit: false,
      focus: null,
      engine: null,
      setEdgeView,
    };
  } else {
    stateRef.current.context = context;
    stateRef.current.setEdgeView = setEdgeView;
  }
  const [handlers] = useState(() =>
    createEdgeHandlerShell(stateRef as { current: EdgeState }),
  );
  const { draft, bumped, altHeld } = edgeView;

  const clipId = context.clip.id;
  const registerPrecision = context.registerPrecision;
  useLayoutEffect(() => {
    const state = stateRef.current;
    if (!state) return;
    state.mounted = true;
    let disposePrecision: () => void;
    if (registerPrecision) {
      disposePrecision = registerPrecision(clipId, (handle) => ({
        begin: () =>
          ensureEdgeEngine(state).precision.begin(handle as ClipHandle),
        show: (value) => state.engine?.precision.show(value),
        commit: () =>
          state.engine ? state.engine.precision.commit() : Promise.resolve(),
        cancel: () => state.engine?.precision.cancel(),
      }));
    } else {
      const handles = ["fade-in", "fade-out", "trim-in", "trim-out"] as const;
      const off = handles.map((handle) =>
        registerPrecisionDriver(driverKey(handle, clipId), {
          begin: () => ensureEdgeEngine(state).precision.begin(handle),
          show: (value) => state.engine?.precision.show(value),
          commit: () =>
            state.engine ? state.engine.precision.commit() : Promise.resolve(),
          cancel: () => state.engine?.precision.cancel(),
        }),
      );
      disposePrecision = () => {
        for (const unregister of off) unregister();
      };
    }
    return () => {
      disposePrecision();
      state.mounted = false;
      state.watch?.abort();
      state.watch = null;
      state.draft = null;
      state.focus?.dispose();
      state.focus = null;
    };
  }, [clipId, registerPrecision]);

  const { projectPath: path, projectEpoch: epoch } = context;
  useLayoutEffect(() => {
    const state = stateRef.current;
    if (!state || !state.engine) return;
    const focus = state.focus;
    if (focus) {
      if (
        !focus.element.isConnected ||
        document.activeElement !== focus.element
      ) {
        focus.dispose();
        state.focus = null;
      } else {
        focus.path = path;
        focus.epoch = epoch;
        focus.clipId = state.context.clip.id;
        focus.trackId = state.context.trackId;
      }
    }
    if (state.draft && !state.engine.ops.fresh(state.draft.capture)) {
      state.engine.ops.publish(null);
    }
  });

  return {
    bumped,
    altHeld,
    fadePreview: draft?.kind === "fade" ? draft.preview : null,
    trimPreview: draft?.kind === "trim" ? draft.preview : null,
    trimCommitting: draft?.kind === "trim" && draft.phase === "committing",
    active: draft != null,
    ...handlers,
  };
}
