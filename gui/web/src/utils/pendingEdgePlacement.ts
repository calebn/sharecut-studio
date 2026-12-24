import type { ClipRow } from "../types/project";
import { sourceSecInClipToTimeline } from "./timebase";

export const ENDPOINT_EPSILON_SEC = 1e-5;

export type PendingEdgePlacement =
  { kind: "identity" } | { kind: "clip"; clip: ClipRow };

/** Clips by where they start in the source. `latestEnd` is the latest end up to each one. */
type SourceOrder = { clips: readonly ClipRow[]; latestEnd: readonly number[] };

const sourceOrders = new WeakMap<readonly ClipRow[], SourceOrder>();

function sourceOrderOf(clips: readonly ClipRow[]): SourceOrder {
  let order = sourceOrders.get(clips);
  if (!order) {
    const sorted = [...clips].sort((a, b) => a.source_start - b.source_start);
    let latest = Number.NEGATIVE_INFINITY;
    const latestEnd = sorted.map((clip) => {
      latest = Math.max(latest, clip.source_end);
      return latest;
    });
    order = { clips: sorted, latestEnd };
    sourceOrders.set(clips, order);
  }
  return order;
}

/** The clips whose source holds `sourceSec`, within the endpoint slack. Every suggestion asks, so it doesn't scan them all. */
function clipsHolding(
  clips: readonly ClipRow[],
  sourceSec: number,
): readonly ClipRow[] {
  const { clips: sorted, latestEnd } = sourceOrderOf(clips);
  let lo = 0;
  let hi = sorted.length;
  while (lo < hi) {
    const at = (lo + hi) >> 1;
    if (sourceSec < sorted[at]!.source_start - ENDPOINT_EPSILON_SEC) hi = at;
    else lo = at + 1;
  }
  const holding: ClipRow[] = [];
  for (
    let at = lo - 1;
    at >= 0 && sourceSec <= latestEnd[at]! + ENDPOINT_EPSILON_SEC;
    at--
  ) {
    const clip = sorted[at]!;
    if (sourceSec <= clip.source_end + ENDPOINT_EPSILON_SEC) holding.push(clip);
  }
  return holding;
}

/** Match the unique real placement that projects a stored source endpoint. */
export function pendingEdgePlacement(
  clips: readonly ClipRow[],
  sourceSec: number,
  timelineSec: number,
): PendingEdgePlacement | null {
  if (clips.length === 0) {
    return { kind: "identity" };
  }
  const matches = clipsHolding(clips, sourceSec).filter((clip) => {
    const projected = sourceSecInClipToTimeline(clip, sourceSec);
    return (
      projected != null &&
      Math.abs(projected - timelineSec) <= ENDPOINT_EPSILON_SEC
    );
  });
  const match = matches.length === 1 ? matches[0] : undefined;
  return match ? { kind: "clip", clip: match } : null;
}
