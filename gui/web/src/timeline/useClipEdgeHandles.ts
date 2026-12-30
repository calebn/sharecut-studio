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
import { clampFadeMs, edgeFadeMaxMs, playedFadesMs } from "../edit/fadeLimits";
import { nudgeAxis, nudgeStep } from "../edit/nudge";
import { softBoundaries } from "../edit/nudgeBoundaries";
import { useInterruptCancel } from "../hooks/useInterruptCancel";
import { canApplyPass12 } from "../shareMode";
import { useDawStore } from "../state/dawStore";
import { RIPPLE_EDGE_EPS_SEC, TIME_EPS_SEC } from "../types/limits.generated";
import type { ClipRow } from "../types/project";
import { errorMessage } from "../utils/apiError";
import { clampTrimSourceSec, type TrimEdge } from "../utils/clipEdgePreview";
import { clipTimeScale } from "../utils/clipTiming";
import { assertTrimWithinTimeline } from "../utils/ripplePreview";
import { rippleTrackIds } from "../utils/rippleScope";
import { toastCopy } from "../utils/toastCatalog";
import {
  clampToTrimLimits,
  hasTrimRange,
  type TrimLimits,
  trimEdgeLimits,
  trimNeighborBounds,
} from "../utils/trimLimits";
import type { ClipHandle } from "./ClipBlockView";
import type { ClipFadePreview, ClipTrimPreview } from "./clipBlockGeometry";
import { HIT_KINDS } from "./inputContract";
import { laneTravel } from "./lanePointer";
import {
  driverKey,
  registerPrecisionDriver,
} from "./precision/precisionDrivers";
import { magnetSec, snapActive } from "./snapOverlay";

type Context = {
  clip: ClipRow;
  trackId: string;
  neighborSourceLo: number;
  neighborSourceHi: number;
  zoomPxPerSec: number;
  getTicks(): readonly number[];
  onSelect(clipId: string): void;
};
type EdgeLimits = Record<TrimEdge, TrimLimits>;
type Capture = Omit<Context, "getTicks" | "onSelect"> & {
  /** Both trim edges' full limits when the gesture began; null without a project lane. */
  limits: EdgeLimits | null;
  projectPath: string;
  projectEpoch: number;
  ticks: number[];
};
type Input =
  | { kind: "pointer"; pointerId: number; originX: number }
  | { kind: "keyboard"; key: "ArrowLeft" | "ArrowRight" }
  | { kind: "precision" };
type Draft = {
  phase: "preview" | "committing";
  capture: Capture;
  input: Input;
} & (
  | { kind: "fade"; edge: TrimEdge; preview: ClipFadePreview }
  | { kind: "trim"; edge: TrimEdge; preview: ClipTrimPreview }
);

function sameGeometry(a: ClipRow, b: ClipRow): boolean {
  return (
    a.id === b.id &&
    a.track_id === b.track_id &&
    a.origin_track_id === b.origin_track_id &&
    a.source_id === b.source_id &&
    a.source_start === b.source_start &&
    a.source_end === b.source_end &&
    a.timeline_start === b.timeline_start &&
    a.timeline_end === b.timeline_end &&
    a.fade_in_ms === b.fade_in_ms &&
    a.fade_out_ms === b.fade_out_ms &&
    a.join_in_mode === b.join_in_mode
  );
}

/** The full limits of both trim edges of `lane[index]`, as the server applies them. */
function edgeLimits(lane: readonly ClipRow[], index: number): EdgeLimits {
  return {
    in: trimEdgeLimits(lane, index, "in", TRIM_MODE),
    out: trimEdgeLimits(lane, index, "out", TRIM_MODE),
  };
}

function sameLimits(a: TrimLimits, b: TrimLimits): boolean {
  return a.lo === b.lo && a.hi === b.hi;
}

/** The lane still gives the clip the bounds the gesture captured. */
function sameTrimBounds(
  lane: readonly ClipRow[],
  index: number,
  capture: Capture,
): boolean {
  const { neighborLo, neighborHi } = trimNeighborBounds(lane, index, TRIM_MODE);
  const limits = capture.limits;
  const now = limits ? edgeLimits(lane, index) : null;
  return (
    neighborLo === capture.neighborSourceLo &&
    neighborHi === capture.neighborSourceHi &&
    (!limits ||
      !now ||
      (sameLimits(now.in, limits.in) && sameLimits(now.out, limits.out)))
  );
}

/**
 * Both trim edges' full limits for `clip` from the edit basis, or null without
 * a project lane (the handle then keeps the neighbour bounds it was given).
 */
function captureLimits(clip: ClipRow): EdgeLimits | null {
  const lane = useDawStore.getState().projectEditBasis()?.clips.tracks[
    clip.track_id
  ];
  const index = lane?.findIndex((row) => row.id === clip.id) ?? -1;
  return lane && index >= 0 ? edgeLimits(lane, index) : null;
}

/**
 * The source seconds where `clip`'s trimmed `edge` lands on a place that stays
 * put during this trim: the playhead, as a move snaps to it, and the edges of
 * other clips. A ripple trim moves every later clip on the lanes it ripples,
 * so on those lanes only the end of a clip that ends before the edited point
 * (the clip's start for an in edge, its end for an out edge) is offered. A
 * start there is either moved by the ripple or cut into by a shortening out
 * edge, and an end at the edited point is a peer that moves with the trim.
 * Every edge of a clip on a lane the trim does not ripple stays put. A ripple
 * trim of the in edge keeps the clip's start where it is and moves its end,
 * so a target there is the place the saved end lands on, which the landing
 * outline shows. An out edge, and a gap trim's in edge, land the edge itself
 * on the target. A clip with a timing map cannot cross a correction at either
 * edge, so a source second moves its edge by `clipTimeScale` timeline seconds. Only
 * targets inside the edge's limits are offered, so none pulls a drag against
 * a limit.
 */
function clipEdgeTicks(
  clip: ClipRow,
  edge: TrimEdge,
  limits: TrimLimits | null,
): number[] {
  const { playheadSec: playhead, projectEditBasis } = useDawStore.getState();
  const project = projectEditBasis();
  if (!project || !limits) return [];
  const rippled =
    TRIM_MODE === "ripple"
      ? new Set(rippleTrackIds(project, [clip.track_id]))
      : new Set<string>();
  const edited = edge === "in" ? clip.timeline_start : clip.timeline_end;
  const times = [playhead];
  for (const [trackId, lane] of Object.entries(project.clips.tracks)) {
    for (const other of lane) {
      if (other.id === clip.id) continue;
      if (!rippled.has(trackId)) {
        times.push(other.timeline_start, other.timeline_end);
      } else if (other.timeline_end < edited - RIPPLE_EDGE_EPS_SEC) {
        times.push(other.timeline_end);
      }
    }
  }
  const scale = clipTimeScale(clip); // timeline seconds per source second
  const toSource = (t: number) =>
    edge === "out"
      ? clip.source_end + (t - clip.timeline_end) / scale
      : TRIM_MODE === "ripple"
        ? clip.source_start - (t - clip.timeline_end) / scale
        : clip.source_start + (t - clip.timeline_start) / scale;
  const out: number[] = [];
  for (const sec of times.map(toSource).sort((a, b) => a - b)) {
    if (sec < limits.lo - TIME_EPS_SEC || sec > limits.hi + TIME_EPS_SEC)
      continue;
    const last = out[out.length - 1];
    if (last == null || sec - last > TIME_EPS_SEC) out.push(sec);
  }
  return out;
}

/** `ticks` with each of `extra` that none of them already holds, sorted ascending. */
function mergeTicks(ticks: readonly number[], extra: number[]): number[] {
  const out = [...ticks];
  for (const sec of extra) {
    if (!ticks.some((t) => Math.abs(t - sec) <= TIME_EPS_SEC)) out.push(sec);
  }
  return out.sort((a, b) => a - b);
}

function projectEdge(draft: Draft, candidate: number): Draft {
  const c = draft.capture;
  const clip = c.clip;
  if (draft.kind === "fade") {
    const { inMs, outMs } = playedFadesMs(clip);
    const other = draft.edge === "in" ? outMs : inMs;
    const value = clampFadeMs(
      candidate,
      edgeFadeMaxMs(clip.source_end - clip.source_start, other),
    );
    return {
      ...draft,
      preview: {
        edge: draft.edge,
        inMs: draft.edge === "in" ? value : clip.fade_in_ms,
        outMs: draft.edge === "out" ? value : clip.fade_out_ms,
      },
    };
  }
  // The edge's full pair, so a timing correction stops a contraction too.
  const limits = c.limits?.[draft.edge];
  const value = limits
    ? clampToTrimLimits(candidate, limits)
    : clampTrimSourceSec(
        draft.edge,
        candidate,
        clip.source_start,
        clip.source_end,
        c.neighborSourceLo,
        c.neighborSourceHi,
      );
  return {
    ...draft,
    preview: {
      edge: draft.edge,
      mode: draft.preview.mode,
      sourceStart: draft.edge === "in" ? value : clip.source_start,
      sourceEnd: draft.edge === "out" ? value : clip.source_end,
    },
  };
}

function pointerCandidate(
  d: Draft,
  delta: number,
  event: { altKey: boolean },
): number {
  const clip = d.capture.clip;
  if (d.kind === "fade") {
    const { inMs, outMs } = playedFadesMs(clip);
    return d.edge === "in" ? inMs + delta * 1000 : outMs - delta * 1000;
  }
  return magnetSec(
    (d.edge === "in" ? clip.source_start : clip.source_end) +
      delta / clipTimeScale(clip),
    snapActive(useDawStore.getState().snapEnabled, event.altKey)
      ? d.capture.ticks
      : [],
    d.capture.zoomPxPerSec,
  );
}

export function useClipEdgeHandles(context: Context) {
  const latest = useRef(context);
  useLayoutEffect(() => {
    latest.current = context;
  });
  const draftRef = useRef<Draft | null>(null);
  const travel = useRef<(clientX: number) => number>(() => 0);
  const [draft, setDraft] = useState<Draft | null>(null);
  /** A held arrow stopped at a soft boundary or limit: the handle it stopped. */
  const [bumped, setBumped] = useState<ClipHandle | null>(null);
  const [altHeld, setAltHeld] = useState(false);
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

  const publish = (next: Draft | null) => {
    if (!next && atLimit.current) {
      atLimit.current = false;
      setBumped(null);
    }
    draftRef.current = next;
    if (mounted.current) setDraft(next);
  };
  const cancel = () => {
    if (draftRef.current?.phase === "preview") {
      useDawStore.getState().endGestureFeedback();
      publish(null);
    }
  };
  useInterruptCancel(
    cancel,
    draft?.phase === "preview" && draft.input.kind === "pointer",
  );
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
  const actions = useRef({ run, cancel, precision });
  useLayoutEffect(() => {
    actions.current = { run, cancel, precision };
  });
  const clipId = context.clip.id;
  useLayoutEffect(() => {
    const handles = ["fade-in", "fade-out", "trim-in", "trim-out"] as const;
    const off = handles.map((handle) =>
      registerPrecisionDriver(driverKey(handle, clipId), {
        begin: () => actions.current.precision.begin(handle),
        show: (value) => actions.current.precision.show(value),
        commit: () => actions.current.precision.commit(),
        cancel: () => actions.current.precision.cancel(),
      }),
    );
    return () => {
      for (const unregister of off) unregister();
    };
  }, [clipId]);

  useLayoutEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      draftRef.current = null;
      focusRef.current?.dispose();
      focusRef.current = null;
    };
  }, []);
  const path = useDawStore((s) => s.projectPath);
  const epoch = useDawStore((s) => s.projectEpoch);
  useLayoutEffect(() => {
    const focus = focusRef.current;
    if (
      focus &&
      (!focus.element.isConnected || document.activeElement !== focus.element)
    ) {
      focus.dispose();
      focusRef.current = null;
    } else if (focus) {
      focus.path = path;
      focus.epoch = epoch;
      focus.clipId = context.clip.id;
      focus.trackId = context.trackId;
    }
    if (draftRef.current && !fresh(draftRef.current.capture)) publish(null);
  });

  const command = (handle: ClipHandle) =>
    handle.startsWith("fade") ? "edit.setClipFade" : "edit.trimClipEdge";
  return {
    bumped,
    altHeld,
    fadePreview: draft?.kind === "fade" ? draft.preview : null,
    trimPreview: draft?.kind === "trim" ? draft.preview : null,
    trimCommitting: draft?.kind === "trim" && draft.phase === "committing",
    active: draft != null,
    onFocus: (handle: ClipHandle, event: FocusEvent<HTMLButtonElement>) => {
      const s = useDawStore.getState();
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
        clipId: context.clip.id,
        trackId: context.trackId,
        dispose,
      };
    },
    onBlur: (handle: ClipHandle) => {
      if (focusRef.current?.handle !== handle) return;
      void execute(command(handle), { phase: "finish" });
      focusRef.current.dispose();
      focusRef.current = null;
    },
    onKeyUp: (handle: ClipHandle, event: KeyboardEvent<HTMLButtonElement>) => {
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
        cancel();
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
      cancel();
      const d = begin(handle, {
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
      drag(d, pointerCandidate(d, travel.current(event.clientX), event));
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
        cancel();
        return;
      }
      update(d, pointerCandidate(d, travel.current(event.clientX), event));
      void finish();
    },
    onPointerCancel: (event: PointerEvent<HTMLButtonElement>) => {
      const d = draftRef.current;
      if (
        !d ||
        d.input.kind !== "pointer" ||
        d.input.pointerId !== event.pointerId
      )
        return;
      cancel();
    },
  };
}
