import { edgeFadesSec } from "../audio/gainCurve";
import type { ClipRow } from "../types/project";
import {
  clipGeometryDuringRoll,
  type EditMode,
  type RollPreview,
  type TrimEdge,
} from "../utils/clipEdgePreview";
import {
  clipTimeScale,
  clipTimingDelta,
  livePieces,
  stepsWithin,
  type VirtualPiece,
} from "../utils/clipTiming";

export type FadeEdge = "in" | "out";
export type ClipFadePreview = { edge: FadeEdge; inMs: number; outMs: number };
export type ClipTrimPreview = {
  edge: TrimEdge;
  /** Ripple closes or opens time downstream; gap leaves it where it is. */
  mode: EditMode;
  sourceStart: number;
  sourceEnd: number;
};

export interface ClipBlockGeometry {
  /** A roll preview names this clip. */
  rollActive: boolean;
  /** Live (preview-aware) source range and its length. */
  sourceStart: number;
  sourceEnd: number;
  durationSec: number;
  spanSec: number;
  pieces: VirtualPiece[];
  /** Live (preview-aware) timeline start (s). */
  timelineStart?: number;
  /** Timeline x and width of the clip's border box (css px). */
  left: number;
  width: number;
  /** Width of the committed clip, where a trim ghost starts. */
  committedWidth: number;
  fadeInMs: number;
  fadeOutMs: number;
  /** Fade lengths in timeline px, following a live drag. */
  fadeInPx: number;
  fadeOutPx: number;
  /** Source second at the trim ghost's left edge. */
  ghostSourceStart: number;
  /** Trim ghost width (css px); 0 when no ghost. */
  ghostExtraPx: number;
  /** Edge of the active fade drag (ms readout), else null. */
  fadeDragEdge: FadeEdge | null;
  /** A trim or roll drag is previewing on this clip. */
  trimDragging: boolean;
  /**
   * Where a ripple trim of the start lands the clip (its start stays put),
   * relative to `left` (css px); null when the edge has not moved.
   */
  landing: { left: number; width: number } | null;
  /**
   * The gap a gap-mode trim leaves where the clip was, relative to `left`
   * (css px); null otherwise.
   */
  gap: { left: number; width: number } | null;
  /** How far a previewing trim ripples the later clips (s); 0 when none. */
  rippleSec: number;
}

/** Preview-aware clip geometry shared by the live ClipBlock and its catalog view. */
export function clipBlockGeometry(input: {
  clip: ClipRow;
  zoomPxPerSec: number;
  rollPreview: RollPreview | null;
  trimPreview: ClipTrimPreview | null;
  fadePreview: ClipFadePreview | null;
  previewTimelineStart: number | null;
}): ClipBlockGeometry {
  const { clip, zoomPxPerSec, rollPreview, trimPreview, fadePreview } = input;

  const rollGeom = clipGeometryDuringRoll(clip, rollPreview);
  const rollActive =
    rollPreview != null &&
    (rollPreview.leftClipId === clip.id || rollPreview.rightClipId === clip.id);

  const sourceStart = rollActive
    ? rollGeom.sourceStart
    : (trimPreview?.sourceStart ?? clip.source_start);
  const sourceEnd = rollActive
    ? rollGeom.sourceEnd
    : (trimPreview?.sourceEnd ?? clip.source_end);
  const durationSec = sourceEnd - sourceStart;
  // Source seconds on a drifting clip span `scale` timeline seconds.
  const scale = clipTimeScale(clip);
  // Trim mode Option A (#1135): the grabbed start follows the finger, the
  // audio staying where it is, and the landing outline shows where the
  // ripple puts it.
  const headShift =
    trimPreview?.edge === "in" && !rollActive
      ? trimPreview.sourceStart - clip.source_start
      : 0;
  const timelineStart =
    input.previewTimelineStart != null && !rollActive
      ? input.previewTimelineStart
      : rollGeom.timelineStart + headShift * scale;
  const left = timelineStart * zoomPxPerSec;
  const liveDelta = clip.timing
    ? (sourceEnd - sourceStart) * (scale - 1) +
      stepsWithin(clip.timing, sourceStart, sourceEnd).reduce(
        (sum, step) =>
          sum + (step.delta_sec > 0 ? step.delta_sec : step.delta_sec * scale),
        0,
      )
    : clipTimingDelta(clip);
  const spanSec = durationSec + liveDelta;
  const pieces = clip.timing
    ? livePieces(clip, sourceStart, sourceEnd, 0)
    : [{ srcA: sourceStart, srcB: sourceEnd, tlA: 0, scale: 1 }];
  const width = Math.max(4, spanSec * zoomPxPerSec);
  const committedWidth = Math.max(
    4,
    (clip.source_end - clip.source_start + clipTimingDelta(clip)) *
      zoomPxPerSec,
  );
  const fadeInMs = fadePreview?.inMs ?? clip.fade_in_ms;
  const fadeOutMs = fadePreview?.outMs ?? clip.fade_out_ms;
  // Each edge has one corner handle whatever its length (`.zero` marks a
  // committed 0 ms), so the handle that starts a drag holds pointer capture
  // until it commits.
  const [fadeInSec, fadeOutSec] = edgeFadesSec(
    durationSec,
    fadeInMs / 1000,
    fadeOutMs / 1000,
  );
  const fadeInPx = fadeInSec * zoomPxPerSec;
  const fadeOutPx = fadeOutSec * zoomPxPerSec;
  const growingOut =
    trimPreview != null && trimPreview.sourceEnd > clip.source_end + 1e-9;
  // The start edge moves with the finger and reveals real audio, so only a
  // grown end needs a ghost.
  const ghostSourceStart = clip.source_end;
  const ghostExtraPx = growingOut
    ? (trimPreview.sourceEnd - clip.source_end) * scale * zoomPxPerSec
    : 0;
  const gapMode = trimPreview?.mode === "gap";
  const rippleSec =
    trimPreview != null && !rollActive && !gapMode
      ? spanSec - (clip.source_end - clip.source_start + clipTimingDelta(clip))
      : 0;
  const landing =
    Math.abs(headShift) > 1e-9 && !gapMode
      ? {
          left: -headShift * scale * zoomPxPerSec,
          width: Math.max(4, spanSec * zoomPxPerSec),
        }
      : null;
  // A gap trim that shortens the clip leaves its old start or end empty.
  const tailCut = clip.source_end - sourceEnd;
  const gap = !gapMode
    ? null
    : headShift > 1e-9
      ? {
          left: -headShift * scale * zoomPxPerSec,
          width: headShift * scale * zoomPxPerSec,
        }
      : tailCut > 1e-9
        ? {
            left: spanSec * zoomPxPerSec,
            width: tailCut * scale * zoomPxPerSec,
          }
        : null;

  return {
    rollActive,
    sourceStart,
    sourceEnd,
    durationSec,
    spanSec,
    pieces,
    timelineStart,
    left,
    width,
    committedWidth,
    fadeInMs,
    fadeOutMs,
    fadeInPx,
    fadeOutPx,
    ghostSourceStart,
    ghostExtraPx,
    fadeDragEdge: fadePreview?.edge ?? null,
    trimDragging: trimPreview != null || rollActive,
    landing,
    gap,
    rippleSec,
  };
}
