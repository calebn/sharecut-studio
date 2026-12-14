import type { ProbeTick } from "./transportProbe";

/** A frame may sit this many samples off 1x, one render quantum. */
const SEAM_TOLERANCE_FRAMES = 128;

function timelineFrameAt(
  ticks: readonly ProbeTick[],
  ctxFrame: number,
): number | null {
  const tick = ticks.findLast((t) => t.ctxFrame <= ctxFrame);
  if (tick?.state !== "playing") return null;
  return tick.frame + (ctxFrame - tick.ctxFrame) * tick.rate;
}

/**
 * The tapped frames the transport played wholly between two timeline frames.
 * A frame's position comes from the audio clock it was read at, so when the
 * test copies it out does not matter. Frames that straddle a seek are dropped.
 */
export function framesBetween(
  tap: { frames: readonly number[][]; ends: readonly number[] },
  ticks: readonly ProbeTick[],
  startFrame: number,
  endFrame: number,
): number[][] {
  return tap.frames.filter((samples, index) => {
    const ctxEnd = tap.ends[index]!;
    const from = timelineFrameAt(ticks, ctxEnd - samples.length);
    const to = timelineFrameAt(ticks, ctxEnd);
    if (from === null || to === null) return false;
    if (Math.abs(to - from - samples.length) > SEAM_TOLERANCE_FRAMES)
      return false;
    return from >= startFrame && to <= endFrame;
  });
}
