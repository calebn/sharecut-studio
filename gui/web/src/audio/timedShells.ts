import type { ClipRow } from "../types/project";
import { clipVirtualPieces, pieceTimelineEnd } from "../utils/clipTiming";

export interface TimedShells {
  readonly rows: readonly ClipRow[];
  readonly parentOf: ReadonlyMap<string, string>;
  readonly firstOf: ReadonlyMap<string, string>;
  readonly lastOf: ReadonlyMap<string, string>;
}

/**
 * Port of `engines/timed_pieces.expand_timed_pieces`. Python gives every piece
 * its parent's id; shells need distinct ones here, so `parentOf` maps a shell
 * back to its clip and `firstOf` / `lastOf` forward.
 */
export function expandTimedRows(rows: readonly ClipRow[]): TimedShells {
  const parentOf = new Map<string, string>();
  const firstOf = new Map<string, string>();
  const lastOf = new Map<string, string>();
  if (rows.every((row) => !row.timing)) {
    return { rows, parentOf, firstOf, lastOf };
  }
  const shells: ClipRow[] = [];
  for (const row of rows) {
    if (!row.timing) {
      shells.push(row);
      continue;
    }
    const micro = row.timing.micro_fade_ms;
    const pieces = clipVirtualPieces(row);
    let prevId: string | undefined;
    // A piece keeps the clip's clock drift, as `ClipTiming.drift_only` does.
    const driftOnly = row.timing.drift_ppm
      ? { ...row.timing, steps: [] }
      : undefined;
    pieces.forEach((piece, k) => {
      const { srcA, srcB, tlA } = piece;
      const first = k === 0;
      const last = k === pieces.length - 1;
      const id = pieces.length > 1 ? `${row.id}\u0001${k}` : row.id;
      const pieceMs = Math.max(0, Math.floor((srcB - srcA) * 1000));
      let fadeIn = first ? row.fade_in_ms : micro;
      let fadeOut = last ? row.fade_out_ms : micro;
      if (pieces.length > 1) {
        fadeIn = Math.min(fadeIn, pieceMs);
        fadeOut = Math.min(fadeOut, pieceMs - fadeIn);
      }
      parentOf.set(id, row.id);
      if (first) firstOf.set(row.id, id);
      if (last) lastOf.set(row.id, id);
      shells.push({
        ...row,
        id,
        timing: driftOnly,
        source_start: srcA,
        source_end: srcB,
        timeline_start: tlA,
        timeline_end: pieceTimelineEnd(piece),
        fade_in_ms: fadeIn,
        fade_out_ms: fadeOut,
        fade_in_curve: first ? row.fade_in_curve : "linear",
        fade_out_curve: last ? row.fade_out_curve : "linear",
        join_in_mode: first ? row.join_in_mode : "fade",
        join_left_clip_id: first ? row.join_left_clip_id : prevId,
      });
      prevId = id;
    });
  }
  const rewired = shells.map((shell) => {
    const left = shell.join_left_clip_id;
    const target = left == null ? undefined : lastOf.get(left);
    return target === undefined
      ? shell
      : { ...shell, join_left_clip_id: target };
  });
  rewired.sort((a, b) => a.timeline_start - b.timeline_start);
  return { rows: rewired, parentOf, firstOf, lastOf };
}
