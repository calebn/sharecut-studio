import {
  APPLIED_EDGE_EPS_SEC,
  recordAnchors,
  SEAM_MATCH_SEC,
  sourcePairFor,
} from "../timeline/appliedEditTicks";
import type {
  AppliedEditRecord,
  ClipRow,
  EditBoundaryView,
  ProjectView,
} from "../types/project";
import { isRemovalRecord } from "../utils/appliedRecords";
import { lowerBound, upperBound } from "../utils/math";
import { plainReason } from "../utils/pendingEditLabels";
import { formatRulerTime } from "../utils/time";
import { clipsAbut } from "./joinRender";

export type SeamId = `eb:${string}:${string}`;

type SeamBase = {
  id: SeamId;
  trackId: string;
  left: ClipRow;
  right: ClipRow;
  joinSec: number;
  abuts: boolean;
};

export type Seam =
  | (SeamBase & { kind: "split" })
  | (SeamBase & {
      kind: "cut";
      removedSec: number;
      records: readonly AppliedEditRecord[];
    });

export type CutSeam = Extract<Seam, { kind: "cut" }>;

export type KeepPlan =
  | { kind: "restore"; ids: readonly [string, ...string[]]; trackCount: number }
  | { kind: "disabled"; reason: string; openHistory: boolean };

export const UNDO_IN_HISTORY = "Undo this in History";
export const GUEST_HISTORY_ONLY =
  "This cut can't be put back on its own. Undo takes back your own latest change; for anything else, ask the host.";

export function seamIdOf(left: { id: string }, right: { id: string }): SeamId {
  return `eb:${left.id}:${right.id}`;
}

function overlapSec(
  a: readonly [number, number],
  b: readonly [number, number],
): number {
  return Math.min(a[1], b[1]) - Math.max(a[0], b[0]);
}

function recordSecs(record: AppliedEditRecord, trackId: string): number[] {
  const { timelineSecs } = recordAnchors(record, trackId);
  if (timelineSecs && timelineSecs.length > 0) return timelineSecs;
  return [record.timeline_start, record.timeline_end].filter(
    (sec): sec is number => sec != null,
  );
}

type Draft = {
  boundary: EditBoundaryView;
  base: SeamBase;
  records: AppliedEditRecord[];
};

/** The cuts on a track by where they start in the source. `latestEnd` is the latest end up to each one. */
type SourceCuts = {
  cuts: readonly { draft: Draft; order: number }[];
  latestEnd: readonly number[];
};

function sourceCutsOf(drafts: readonly Draft[]): SourceCuts {
  const cuts = drafts
    .map((draft, order) => ({ draft, order }))
    .filter(({ draft }) => draft.boundary.has_cutaway)
    .sort(
      (a, b) =>
        a.draft.boundary.cutaway_source_start -
        b.draft.boundary.cutaway_source_start,
    );
  let latest = Number.NEGATIVE_INFINITY;
  const latestEnd = cuts.map(({ draft }) => {
    latest = Math.max(latest, draft.boundary.cutaway_source_end);
    return latest;
  });
  return { cuts, latestEnd };
}

/**
 * The cut that took out some of `pair` and joins nearest `sec`; the first on
 * the track when two are as near, or when there is no `sec`. It stops once no
 * earlier cut can reach the pair: an episode can hold a thousand cuts and as
 * many records.
 */
function nearestOverlap(
  { cuts, latestEnd }: SourceCuts,
  pair: readonly [number, number],
  sec: number | null,
): Draft | null {
  let lo = 0;
  let hi = cuts.length;
  while (lo < hi) {
    const at = (lo + hi) >> 1;
    if (cuts[at]!.draft.boundary.cutaway_source_start < pair[1]) lo = at + 1;
    else hi = at;
  }
  let best: { draft: Draft; order: number; gap: number } | null = null;
  for (let at = lo - 1; at >= 0 && latestEnd[at]! > pair[0]; at--) {
    const { draft, order } = cuts[at]!;
    const { cutaway_source_start, cutaway_source_end } = draft.boundary;
    const shared = overlapSec(pair, [cutaway_source_start, cutaway_source_end]);
    if (shared <= APPLIED_EDGE_EPS_SEC) continue;
    const gap = sec == null ? 0 : Math.abs(draft.base.joinSec - sec);
    if (
      best === null ||
      gap < best.gap ||
      (gap === best.gap && order < best.order)
    )
      best = { draft, order, gap };
  }
  return best?.draft ?? null;
}

function assignRecords(
  drafts: readonly Draft[],
  records: readonly AppliedEditRecord[],
  trackId: string,
): void {
  const cuts = sourceCutsOf(drafts);
  const joinHasNaN = drafts.some((d) => Number.isNaN(d.base.joinSec));
  const draftsByJoin =
    joinHasNaN || drafts.length === 0
      ? null
      : drafts
          .map((draft, order) => ({
            draft,
            order,
            joinSec: draft.base.joinSec,
          }))
          .sort((a, b) => a.joinSec - b.joinSec);
  const joinSecs = draftsByJoin ? draftsByJoin.map((d) => d.joinSec) : null;
  for (const record of records) {
    if (!record.track_ids.includes(trackId) || !isRemovalRecord(record)) {
      continue;
    }
    const pair = sourcePairFor(record, trackId);
    let target: Draft | null = null;
    if (pair) {
      target = nearestOverlap(cuts, pair, record.timeline_start);
    } else if (draftsByJoin && joinSecs) {
      let bestGap = SEAM_MATCH_SEC;
      let bestOrder = -1;
      for (const sec of recordSecs(record, trackId)) {
        if (Number.isNaN(sec)) continue;
        const lo = lowerBound(joinSecs, sec - SEAM_MATCH_SEC - 1e-9);
        const hi = upperBound(joinSecs, sec + SEAM_MATCH_SEC + 1e-9);
        for (let i = lo; i < hi; i++) {
          const entry = draftsByJoin[i]!;
          const gap = Math.abs(entry.joinSec - sec);
          if (
            gap < bestGap ||
            (gap === bestGap && (target === null || entry.order >= bestOrder))
          ) {
            bestGap = gap;
            bestOrder = entry.order;
            target = entry.draft;
          }
        }
      }
    } else {
      let bestGap = SEAM_MATCH_SEC;
      for (const draft of drafts) {
        for (const sec of recordSecs(record, trackId)) {
          const gap = Math.abs(draft.base.joinSec - sec);
          if (gap <= bestGap) {
            bestGap = gap;
            target = draft;
          }
        }
      }
    }
    target?.records.push(record);
  }
}

function removedSecOf(draft: Draft): number {
  const { boundary, records } = draft;
  if (boundary.has_cutaway) {
    return boundary.cutaway_source_end - boundary.cutaway_source_start;
  }
  let longest = 0;
  for (const record of records) {
    const pair = sourcePairFor(record, boundary.track_id);
    if (pair) longest = Math.max(longest, pair[1] - pair[0]);
  }
  return longest;
}

function build(
  boundaries: readonly EditBoundaryView[],
  records: readonly AppliedEditRecord[],
  lane: readonly ClipRow[],
  trackId: string,
): Seam[] {
  const clipById = new Map<string, ClipRow>();
  for (const clip of lane) {
    clipById.set(clip.id, clip);
  }
  const drafts: Draft[] = [];
  for (const boundary of boundaries) {
    if (boundary.track_id !== trackId || boundary.right_clip_id == null) {
      continue;
    }
    const left =
      boundary.left_clip_id != null
        ? clipById.get(boundary.left_clip_id)
        : undefined;
    const right = clipById.get(boundary.right_clip_id);
    if (!left || !right) continue;
    drafts.push({
      boundary,
      records: [],
      base: {
        id: seamIdOf(left, right),
        trackId,
        left,
        right,
        joinSec: left.timeline_end,
        abuts: clipsAbut(left, right),
      },
    });
  }
  assignRecords(drafts, records, trackId);
  return drafts.map((draft): Seam => {
    if (!draft.boundary.has_cutaway && draft.records.length === 0) {
      return { ...draft.base, kind: "split" };
    }
    return {
      ...draft.base,
      kind: "cut",
      removedSec: removedSecOf(draft),
      records: draft.records,
    };
  });
}

type Cached = {
  boundaries: readonly EditBoundaryView[];
  records: readonly AppliedEditRecord[];
  seams: readonly Seam[];
};

const cache = new WeakMap<readonly ClipRow[], Cached>();
const EMPTY_BOUNDARIES: readonly EditBoundaryView[] = [];
const EMPTY_RECORDS: readonly AppliedEditRecord[] = [];
const EMPTY_SEAMS: readonly Seam[] = [];

export function seamsForLane(
  lane: readonly ClipRow[] | undefined,
  rawBoundaries: readonly EditBoundaryView[] | undefined,
  rawRecords: readonly AppliedEditRecord[] | undefined,
  trackId: string,
): readonly Seam[] {
  if (!lane || lane.length === 0) return EMPTY_SEAMS;
  const boundaries = rawBoundaries ?? EMPTY_BOUNDARIES;
  const records = rawRecords ?? EMPTY_RECORDS;
  const hit = cache.get(lane);
  if (hit && hit.boundaries === boundaries && hit.records === records) {
    return hit.seams;
  }
  const seams = build(boundaries, records, lane, trackId);
  cache.set(lane, { boundaries, records, seams });
  return seams;
}

export function seamsOnTrack(
  project: ProjectView,
  trackId: string,
): readonly Seam[] {
  return seamsForLane(
    project.clips.tracks[trackId],
    project.edit_boundaries,
    project.applied_edits.records,
    trackId,
  );
}

export function cutSeamsWithin(
  project: ProjectView,
  trackId: string,
  startSec: number,
  endSec: number,
): CutSeam[] {
  return seamsOnTrack(project, trackId).filter(
    (seam): seam is CutSeam =>
      seam.kind === "cut" &&
      seam.joinSec > startSec + APPLIED_EDGE_EPS_SEC &&
      seam.joinSec < endSec - APPLIED_EDGE_EPS_SEC,
  );
}

export function seamById(project: ProjectView, id: string): Seam | null {
  const boundary = project.edit_boundaries?.find((row) => row.id === id);
  if (!boundary) return null;
  return (
    seamsOnTrack(project, boundary.track_id).find((seam) => seam.id === id) ??
    null
  );
}

export function keepPlan(seam: CutSeam, audience: "host" | "guest"): KeepPlan {
  return keepPlanFor(seam.records, audience);
}

export function keepPlanFor(
  records: readonly AppliedEditRecord[],
  audience: "host" | "guest",
): KeepPlan {
  if (
    records.length === 0 ||
    records.some((record) => record.restore.state === "history_only")
  ) {
    return audience === "guest"
      ? { kind: "disabled", reason: GUEST_HISTORY_ONLY, openHistory: false }
      : { kind: "disabled", reason: UNDO_IN_HISTORY, openHistory: true };
  }
  const ids = records.map((record) => record.id);
  const idSet = new Set(ids);
  for (const record of records) {
    if (
      record.restore.state === "blocked" &&
      (record.restore.blocked_by.length === 0 ||
        !record.restore.blocked_by.every((id) => idSet.has(id)))
    ) {
      return {
        kind: "disabled",
        reason: record.restore.message,
        openHistory: false,
      };
    }
  }
  const trackIds = new Set(records.flatMap((record) => record.track_ids));
  return {
    kind: "restore",
    ids: ids as [string, ...string[]],
    trackCount: trackIds.size,
  };
}

export type SeamKeepPlan =
  | (Extract<KeepPlan, { kind: "restore" }> & {
      restored: CutSeam[];
      skipped: CutSeam[];
    })
  | Extract<KeepPlan, { kind: "disabled" }>;

function blockersInCounts(
  seam: CutSeam,
  idCount: ReadonlyMap<string, number>,
): boolean {
  return seam.records.every(
    (record) =>
      record.restore.state !== "blocked" ||
      (record.restore.blocked_by.length > 0 &&
        record.restore.blocked_by.every((id) => (idCount.get(id) ?? 0) > 0)),
  );
}

export function keepPlanForSeams(
  seams: readonly CutSeam[],
  audience: "host" | "guest",
): SeamKeepPlan {
  const eligible = seams.filter(
    (seam) =>
      seam.records.length > 0 &&
      !seam.records.some((record) => record.restore.state === "history_only"),
  );
  const keepSet = new Set<CutSeam>(eligible);
  const idCount = new Map<string, number>();
  const dependents = new Map<string, CutSeam[]>();
  for (const seam of eligible) {
    for (const record of seam.records) {
      idCount.set(record.id, (idCount.get(record.id) ?? 0) + 1);
      if (record.restore.state === "blocked") {
        for (const blockerId of record.restore.blocked_by) {
          let list = dependents.get(blockerId);
          if (!list) {
            list = [];
            dependents.set(blockerId, list);
          }
          list.push(seam);
        }
      }
    }
  }
  const dropQueue: CutSeam[] = [];
  for (const seam of eligible) {
    if (!blockersInCounts(seam, idCount)) {
      keepSet.delete(seam);
      dropQueue.push(seam);
    }
  }
  while (dropQueue.length > 0) {
    const dropped = dropQueue.pop()!;
    for (const record of dropped.records) {
      const nextCount = (idCount.get(record.id) ?? 0) - 1;
      if (nextCount > 0) {
        idCount.set(record.id, nextCount);
        continue;
      }
      idCount.delete(record.id);
      const deps = dependents.get(record.id);
      if (!deps) continue;
      for (const dep of deps) {
        if (keepSet.has(dep) && !blockersInCounts(dep, idCount)) {
          keepSet.delete(dep);
          dropQueue.push(dep);
        }
      }
    }
  }
  const keep = eligible.filter((seam) => keepSet.has(seam));
  if (keep.length > 0) {
    const plan = keepPlanFor(
      keep.flatMap((seam) => seam.records),
      audience,
    );
    if (plan.kind === "restore") {
      return {
        ...plan,
        restored: keep,
        skipped: seams.filter((seam) => !keepSet.has(seam)),
      };
    }
    return plan;
  }
  const fallback = keepPlanFor(
    seams.find((seam) => seam.records.length > 0)?.records ?? [],
    audience,
  );
  return fallback.kind === "disabled"
    ? fallback
    : { kind: "disabled", reason: UNDO_IN_HISTORY, openHistory: true };
}

export function seamTitle(seam: Seam): string {
  if (seam.kind === "split") {
    return `Split at ${formatRulerTime(seam.joinSec, 0.1)}`;
  }
  const length =
    seam.removedSec > 0 ? `${seam.removedSec.toFixed(1)} s cut` : "Cut";
  const reason = plainReason(seam.records[0]?.reason, undefined, {
    author: false,
  });
  return reason ? `${length} · ${reason}` : length;
}
