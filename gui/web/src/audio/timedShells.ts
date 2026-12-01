import type { ClipRow } from "../types/project";
import { clipVirtualPieces } from "../utils/clipTiming";

export interface TimedShells {
  readonly rows: readonly ClipRow[];
  readonly parentOf: ReadonlyMap<string, string>;
  readonly firstOf: ReadonlyMap<string, string>;
  readonly lastOf: ReadonlyMap<string, string>;
}

/**
 * `engines/timed_pieces.expand_timed_pieces`: a clip with a timing map becomes
 * one ordinary clip per virtual piece, so everything after it plays shells.
 * Shells need distinct ids here (Python shares the parent's), so `parentOf`
 * maps a shell back to its clip and `firstOf` / `lastOf` forward. A list with
 * no timed clip comes back as the same array.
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
    const ids = pieces.map((_, k) =>
      pieces.length > 1 ? `${row.id}\u0001${k}` : row.id,
    );
    pieces.forEach(({ srcA, srcB, tlA }, k) => {
      const first = k === 0;
      const last = k === pieces.length - 1;
      const pieceMs = Math.max(0, Math.floor((srcB - srcA) * 1000));
      const fadeIn = Math.min(first ? row.fade_in_ms : micro, pieceMs);
      const fadeOut = Math.min(
        last ? row.fade_out_ms : micro,
        pieceMs - fadeIn,
      );
      const id = ids[k] as string;
      parentOf.set(id, row.id);
      shells.push({
        ...row,
        id,
        timing: undefined,
        source_start: srcA,
        source_end: srcB,
        timeline_start: tlA,
        timeline_end: tlA + (srcB - srcA),
        fade_in_ms: fadeIn,
        fade_out_ms: fadeOut,
        fade_in_curve: first ? row.fade_in_curve : "linear",
        fade_out_curve: last ? row.fade_out_curve : "linear",
        join_in_mode: first ? row.join_in_mode : "fade",
        join_left_clip_id: first ? row.join_left_clip_id : ids[k - 1],
      });
    });
    if (ids.length > 0) {
      firstOf.set(row.id, ids[0] as string);
      lastOf.set(row.id, ids[ids.length - 1] as string);
    }
  }
  const rewired = shells.map((shell) => {
    const left = shell.join_left_clip_id;
    const target = left == null ? undefined : lastOf.get(left);
    return target === undefined || target === left
      ? shell
      : { ...shell, join_left_clip_id: target };
  });
  rewired.sort((a, b) => a.timeline_start - b.timeline_start);
  return { rows: rewired, parentOf, firstOf, lastOf };
}
