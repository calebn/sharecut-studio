import { edgesFacingGaps } from "../edit/joinRender";
import type { ClipRow } from "../types/project";
import { clipVirtualPieces } from "../utils/clipTiming";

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
    pieces.forEach(({ srcA, srcB, tlA }, k) => {
      const first = k === 0;
      const last = k === pieces.length - 1;
      const id = pieces.length > 1 ? `${row.id}\u0001${k}` : row.id;
      const pieceMs = Math.max(0, Math.floor((srcB - srcA) * 1000));
      const fadeIn = Math.min(first ? row.fade_in_ms : micro, pieceMs);
      const fadeOut = Math.min(
        last ? row.fade_out_ms : micro,
        pieceMs - fadeIn,
      );
      parentOf.set(id, row.id);
      if (first) firstOf.set(row.id, id);
      if (last) lastOf.set(row.id, id);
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

/** Map gaps between authored clips to their external shells. An internal timing hole keeps its own ramps. */
export function shellGapEdges(clips: readonly ClipRow[], shells: TimedShells) {
  const edges = edgesFacingGaps(clips);
  const microFadeMsOf = new Map<string, number>();
  for (const row of clips) {
    if (row.timing && !microFadeMsOf.has(row.track_id))
      microFadeMsOf.set(row.track_id, row.timing.micro_fade_ms);
  }
  return {
    gapIn: new Set([...edges.gapIn].map((id) => shells.firstOf.get(id) ?? id)),
    gapOut: new Set([...edges.gapOut].map((id) => shells.lastOf.get(id) ?? id)),
    microFadeMsOf,
  };
}

/** Mirror timeline_render._gap_edge_fade; preserve a longer authored fade. */
export function gapEdgeFadeSec(
  clip: ClipRow,
  storedMs: number,
  microFadeMs: number,
): number {
  const declick = Math.min(
    microFadeMs / 1000,
    (clip.timeline_end - clip.timeline_start) / 2,
  );
  return Math.max(Math.max(0, storedMs) / 1000, declick);
}
