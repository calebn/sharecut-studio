import { TRIM_MODE } from "../edit/clipEdgeSave";
import { clampFadeMs, edgeFadeMaxMs, playedFadesMs } from "../edit/fadeLimits";
import { useDawStore } from "../state/dawStore";
import { RIPPLE_EDGE_EPS_SEC, TIME_EPS_SEC } from "../types/limits.generated";
import type { ClipRow } from "../types/project";
import {
  clampTrimSourceSec,
  type EditMode,
  type TrimEdge,
} from "../utils/clipEdgePreview";
import { clipTimeScale } from "../utils/clipTiming";
import { rippleTrackIds } from "../utils/rippleScope";
import {
  clampToTrimLimits,
  type TrimLimits,
  trimEdgeLimits,
  trimNeighborBounds,
} from "../utils/trimLimits";
import type { ClipHandle } from "./ClipBlockView";
import type { ClipFadePreview, ClipTrimPreview } from "./clipBlockGeometry";
import type { PrecisionHandleFactory } from "./clipLaneEnv";
import { magnetSec, snapActive } from "./snapOverlay";

export type Context = {
  clip: ClipRow;
  trackId: string;
  neighborSourceLo: number;
  neighborSourceHi: number;
  zoomPxPerSec: number;
  getTicks(): readonly number[];
  onSelect(clipId: string): void;
  registerPrecision?: (
    clipId: string,
    getDriver: PrecisionHandleFactory,
  ) => () => void;
};

export type EdgeLimits = Record<TrimEdge, TrimLimits>;

export type Capture = Omit<
  Context,
  "getTicks" | "onSelect" | "registerPrecision"
> & {
  /** Both trim edges' full limits when the gesture began; null without a project lane. */
  limits: EdgeLimits | null;
  projectPath: string;
  projectEpoch: number;
  ticks: number[];
};

export type Input =
  | { kind: "pointer"; pointerId: number; originX: number }
  | { kind: "keyboard"; key: "ArrowLeft" | "ArrowRight" }
  | { kind: "precision" };

export type Draft = {
  phase: "preview" | "committing";
  capture: Capture;
  input: Input;
} & (
  | { kind: "fade"; edge: TrimEdge; preview: ClipFadePreview }
  | { kind: "trim"; edge: TrimEdge; preview: ClipTrimPreview }
);

export function sameGeometry(a: ClipRow, b: ClipRow): boolean {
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
export function edgeLimits(
  lane: readonly ClipRow[],
  index: number,
): EdgeLimits {
  return {
    in: trimEdgeLimits(lane, index, "in", TRIM_MODE),
    out: trimEdgeLimits(lane, index, "out", TRIM_MODE),
  };
}

function sameLimits(a: TrimLimits, b: TrimLimits): boolean {
  return a.lo === b.lo && a.hi === b.hi;
}

/** The lane still gives the clip the bounds the gesture captured. */
export function sameTrimBounds(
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
export function captureLimits(clip: ClipRow): EdgeLimits | null {
  const lane = useDawStore.getState().projectEditBasis()?.clips.tracks[
    clip.track_id
  ];
  const index = lane?.findIndex((row) => row.id === clip.id) ?? -1;
  return lane && index >= 0 ? edgeLimits(lane, index) : null;
}

/** Source seconds where `clip`'s trimmed `edge` lands on another clip's edge or playhead. */
export function clipEdgeTicks(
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
  const scale = clipTimeScale(clip);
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

export function projectEdge(draft: Draft, candidate: number): Draft {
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

export function pointerCandidate(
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

export type ClipEdgeEditMode = EditMode;
export type ClipEdgeHandleName = ClipHandle;
