import {
  type FocusEvent,
  type KeyboardEvent,
  type PointerEvent,
  useLayoutEffect,
  useMemo,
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

export function useClipEdgeHandlesWithEnv(
  context: Context & {
    projectPath: string;
    projectEpoch: number;
    registerPrecision?: (
      clipId: string,
      getDriver: PrecisionHandleFactory,
    ) => () => void;
  },
) {
  const latest = useRef(context);
  const draftRef = useRef<Draft | null>(null);
  const watchRef = useRef<AbortController | null>(null);
  const travel = useRef<(clientX: number) => number>(() => 0);
  const [edgeView, setEdgeView] = useState<EdgeViewState>(IDLE_EDGE_VIEW);
  const { draft, bumped, altHeld } = edgeView;
  /** The key's auto-repeat stopped; only a fresh press steps on. */
  const keyStopped = useRef(false);
  /** A pointer drag is pressed against a hard limit. */
  const atLimit = useRef(false);
  const focusRef = useRef<{
    handle: ClipHandle;
    element: HTMLButtonElement;
    path: string;
    epoch: number;
    clipId: string;
    trackId: string;
    dispose(): void;
  } | null>(null);
  const mounted = useRef(true);

  const setBumped = (nextBumped: ClipHandle | null) => {
    if (!mounted.current) return;
    setEdgeView((prev) =>
      prev.bumped === nextBumped ? prev : { ...prev, bumped: nextBumped },
    );
  };
  const setAltHeld = (nextAltHeld: boolean) => {
    if (!mounted.current) return;
    setEdgeView((prev) =>
      prev.altHeld === nextAltHeld ? prev : { ...prev, altHeld: nextAltHeld },
    );
  };
  const publish = (next: Draft | null) => {
    const watching = next?.phase === "preview" && next.input.kind === "pointer";
    if (!watching && watchRef.current) {
      watchRef.current.abort();
      watchRef.current = null;
    } else if (watching && !watchRef.current) {
      const watch = new AbortController();
      watchRef.current = watch;
      listenForDragInterrupt(() => cancel(), watch.signal);
    }
    const clearLimit = !next && atLimit.current;
    if (clearLimit) {
      atLimit.current = false;
    }
    draftRef.current = next;
    if (mounted.current) {
      setEdgeView((prev) =>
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
  const cancel = () => {
    if (draftRef.current?.phase === "preview") {
      useDawStore.getState().endGestureFeedback();
      publish(null);
    }
  };
  const fresh = (capture: Capture) => {
    const s = useDawStore.getState();
    const c = latest.current;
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
      mounted.current &&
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
  const begin = (handle: ClipHandle, input: Input): Draft | null => {
    if (draftRef.current) return null;
    const s = useDawStore.getState();
    if (
      s.joinMutationInFlight ||
      !canApplyPass12(s.projectPath, s.guestMode, s.shareCapabilities)
    )
      return null;
    const c = latest.current;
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
    if (!fresh(capture)) return null;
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
    publish(next);
    c.onSelect(c.clip.id);
    return next;
  };
  const update = (d: Draft, candidate: number) => {
    if (!fresh(d.capture)) {
      publish(null);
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
      publish(next);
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
    if (limited !== atLimit.current) {
      atLimit.current = limited;
      const handle: ClipHandle = `${d.kind}-${d.edge}`;
      setBumped(limited ? handle : null);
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
  const finish = async () => {
    const d = draftRef.current;
    if (!d || d.phase !== "preview") return;
    useDawStore.getState().endGestureFeedback();
    if (!fresh(d.capture)) {
      publish(null);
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
      publish(null);
      return;
    }
    const owner: Draft = { ...d, phase: "committing" };
    publish(owner);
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
        () => fresh(c),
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
      if (draftRef.current === owner) publish(null);
    }
  };
  const run = (handle: ClipHandle, action: ClipHandleAction) => {
    const focus = focusRef.current;
    const s = useDawStore.getState();
    const c = latest.current;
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
      const d = draftRef.current;
      if (
        d?.input.kind !== "keyboard" ||
        (action.key && action.key !== d.input.key)
      )
        return { status: "ok" as const };
      return finish().then(() => ({ status: "ok" as const }));
    }
    const key = action.direction === -1 ? "ArrowLeft" : "ArrowRight";
    if (!draftRef.current) keyStopped.current = false;
    const d = draftRef.current ?? begin(handle, { kind: "keyboard", key });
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
    if (action.held && keyStopped.current) return { status: "ok" as const };
    keyStopped.current = false;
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
      keyStopped.current = true;
      setBumped(handle);
      return { status: "ok" as const };
    }
    if (next.stop && action.held) {
      keyStopped.current = true;
      setBumped(handle);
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
  const precision = {
    begin: (handle: ClipHandle) => begin(handle, { kind: "precision" }) != null,
    show: (value: number) => {
      const d = draftRef.current;
      if (d?.phase === "preview" && d.input.kind === "precision") {
        update(d, value);
      }
    },
    commit: finish,
    cancel: () => {
      if (draftRef.current?.input.kind === "precision") cancel();
    },
  };
  const actions = useRef({
    run,
    cancel,
    precision,
    begin,
    drag,
    update,
    finish,
  });
  const clipId = context.clip.id;
  const registerPrecision = context.registerPrecision;
  useLayoutEffect(() => {
    mounted.current = true;
    let disposePrecision: () => void;
    if (registerPrecision) {
      disposePrecision = registerPrecision(clipId, (handle) => ({
        begin: () => actions.current.precision.begin(handle as ClipHandle),
        show: (value) => actions.current.precision.show(value),
        commit: () => actions.current.precision.commit(),
        cancel: () => actions.current.precision.cancel(),
      }));
    } else {
      const handles = ["fade-in", "fade-out", "trim-in", "trim-out"] as const;
      const off = handles.map((handle) =>
        registerPrecisionDriver(driverKey(handle, clipId), {
          begin: () => actions.current.precision.begin(handle),
          show: (value) => actions.current.precision.show(value),
          commit: () => actions.current.precision.commit(),
          cancel: () => actions.current.precision.cancel(),
        }),
      );
      disposePrecision = () => {
        for (const unregister of off) unregister();
      };
    }
    return () => {
      disposePrecision();
      mounted.current = false;
      watchRef.current?.abort();
      watchRef.current = null;
      draftRef.current = null;
      focusRef.current?.dispose();
      focusRef.current = null;
    };
  }, [clipId, registerPrecision]);
  const { projectPath: path, projectEpoch: epoch } = context;
  useLayoutEffect(() => {
    latest.current = context;
    actions.current = { run, cancel, precision, begin, drag, update, finish };
    const focus = focusRef.current;
    if (focus) {
      if (
        !focus.element.isConnected ||
        document.activeElement !== focus.element
      ) {
        focus.dispose();
        focusRef.current = null;
      } else {
        focus.path = path;
        focus.epoch = epoch;
        focus.clipId = context.clip.id;
        focus.trackId = context.trackId;
      }
    }
    if (draftRef.current && !fresh(draftRef.current.capture)) publish(null);
  });

  const command = (handle: ClipHandle) =>
    handle.startsWith("fade") ? "edit.setClipFade" : "edit.trimClipEdge";
  const handlers = useMemo(
    () => ({
      onFocus: (handle: ClipHandle, event: FocusEvent<HTMLButtonElement>) => {
        const s = useDawStore.getState();
        const c = latest.current;
        focusRef.current?.dispose();
        const dispose = registerFocusedClipHandle({
          kind: handle.startsWith("fade") ? "fade" : "trim",
          run: (action) => actions.current.run(handle, action),
          cancel: () => actions.current.cancel(),
        });
        focusRef.current = {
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
        if (focusRef.current?.handle !== handle) return;
        void execute(command(handle), { phase: "finish" });
        focusRef.current.dispose();
        focusRef.current = null;
      },
      onKeyUp: (
        handle: ClipHandle,
        event: KeyboardEvent<HTMLButtonElement>,
      ) => {
        if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
          setBumped(null);
          void execute(command(handle), { phase: "finish", key: event.key });
        }
      },
      onKeyDown: (
        _handle: ClipHandle,
        event: KeyboardEvent<HTMLButtonElement>,
      ) => {
        if (event.key === "Escape") {
          event.preventDefault();
          event.stopPropagation();
          actions.current.cancel();
        }
      },
      onPointerDown: (
        handle: ClipHandle,
        event: PointerEvent<HTMLButtonElement>,
      ) => {
        event.stopPropagation();
        event.preventDefault();
        const live = draftRef.current;
        if (
          live?.input.kind === "pointer" &&
          live.input.pointerId !== event.pointerId
        )
          return;
        actions.current.cancel();
        const d = actions.current.begin(handle, {
          kind: "pointer",
          pointerId: event.pointerId,
          originX: event.clientX,
        });
        if (!d) return;
        travel.current = laneTravel(event.currentTarget, event.clientX, latest);
        try {
          event.currentTarget.setPointerCapture(event.pointerId);
        } catch {}
      },
      onPointerMove: (event: PointerEvent<HTMLButtonElement>) => {
        const d = draftRef.current;
        if (
          !d ||
          d.phase !== "preview" ||
          d.input.kind !== "pointer" ||
          d.input.pointerId !== event.pointerId
        )
          return;
        setAltHeld(event.altKey);
        actions.current.drag(
          d,
          pointerCandidate(d, travel.current(event.clientX), event),
        );
      },
      onPointerUp: (event: PointerEvent<HTMLButtonElement>) => {
        const d = draftRef.current;
        if (
          !d ||
          d.input.kind !== "pointer" ||
          d.input.pointerId !== event.pointerId
        )
          return;
        if (!isHandleDrag(d.input.originX, event.clientX)) {
          actions.current.cancel();
          return;
        }
        actions.current.update(
          d,
          pointerCandidate(d, travel.current(event.clientX), event),
        );
        void actions.current.finish();
      },
      onPointerCancel: (event: PointerEvent<HTMLButtonElement>) => {
        const d = draftRef.current;
        if (
          !d ||
          d.input.kind !== "pointer" ||
          d.input.pointerId !== event.pointerId
        )
          return;
        actions.current.cancel();
      },
    }),
    [],
  );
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
