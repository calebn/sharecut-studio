import { describe, expect, it } from "vitest";
import { clipRow, pendingEditView } from "../test/fixtures";
import { pendingLaneEntries } from "./laneEntries";
import {
  lodClipPlan,
  lodPendingPlan,
  MAX_COALESCE_GAP_PX,
  MAX_PENDING_COALESCE_GAP_PX,
  MIN_CLIP_DOM_PX,
  MIN_PENDING_DOM_PX,
} from "./lodLaneItems";
import { VIRTUALIZE_MIN_CLIPS } from "./useLaneViewportWindow";

function makeDenseClips(
  count: number,
  opts: { durationSec?: number; gapSec?: number; trackId?: string } = {},
) {
  const durationSec = opts.durationSec ?? 12;
  const gapSec = opts.gapSec ?? 0;
  const trackId = opts.trackId ?? "host";
  const step = durationSec + gapSec;
  return Array.from({ length: count }, (_, i) =>
    clipRow({
      id: `c${i}`,
      track_id: trackId,
      source_start: i * durationSec,
      source_end: (i + 1) * durationSec,
      timeline_start: i * step,
      timeline_end: i * step + durationSec,
      source_duration_sec: count * durationSec,
      join_left_clip_id: i > 0 && gapSec === 0 ? `c${i - 1}` : null,
    }),
  );
}

describe("lodClipPlan", () => {
  it("returns full clipIndices and no coalescedRuns at or below VIRTUALIZE_MIN_CLIPS or zoom <= 0", () => {
    const atLimit = makeDenseClips(VIRTUALIZE_MIN_CLIPS);
    expect(
      lodClipPlan({
        clips: atLimit,
        zoomPxPerSec: 0.1,
        window: null,
        retainIds: new Set(),
      }),
    ).toEqual({
      clipIndices: atLimit.map((_, i) => i),
      coalescedRuns: [],
    });

    const dense = makeDenseClips(VIRTUALIZE_MIN_CLIPS + 10);
    expect(
      lodClipPlan({
        clips: dense,
        zoomPxPerSec: 0,
        window: null,
        retainIds: new Set(),
      }),
    ).toEqual({
      clipIndices: dense.map((_, i) => i),
      coalescedRuns: [],
    });
  });

  it("coalesces dense fit-to-window narrow clips while keeping endpoints, retained, and wide clips", () => {
    // 100 clips * 12s at zoom 0.11 px/s => each clip is 1.32px (< MIN_CLIP_DOM_PX = 4px).
    const clips = makeDenseClips(100, { durationSec: 12, gapSec: 0 });
    // Make c50 wide (50s -> 5.5px >= 4px).
    clips[50] = clipRow({
      ...clips[50]!,
      timeline_end: clips[50]!.timeline_start + 50,
      source_end: clips[50]!.source_start + 50,
    });
    const plan = lodClipPlan({
      clips,
      zoomPxPerSec: 0.11,
      window: null,
      retainIds: new Set(["c20"]),
    });

    // Endpoints (0, 99), retained (20), and wide (50) mount as full <ClipBlock>s.
    expect(plan.clipIndices).toEqual([0, 20, 50, 99]);
    // Contiguous runs around c20 and c50: [1..19], [21..49], [51..98].
    expect(plan.coalescedRuns).toHaveLength(3);
    expect(plan.coalescedRuns[0]).toMatchObject({
      key: "lod-c1",
      startSec: clips[1]!.timeline_start,
      endSec: clips[19]!.timeline_end,
      count: 19,
      originTrackId: "host",
    });
    expect(plan.coalescedRuns[1]).toMatchObject({
      key: "lod-c21",
      startSec: clips[21]!.timeline_start,
      endSec: clips[49]!.timeline_end,
      count: 29,
    });
    expect(plan.coalescedRuns[2]).toMatchObject({
      key: "lod-c51",
      startSec: clips[51]!.timeline_start,
      endSec: clips[98]!.timeline_end,
      count: 48,
    });
  });

  it("splits coalesced runs when the gap exceeds MAX_COALESCE_GAP_PX", () => {
    const zoom = 0.2; // 1.5px gap = 7.5s; 10s clip = 2px (< 4px).
    expect(10 * zoom).toBeLessThan(MIN_CLIP_DOM_PX);
    const smallGapSec = (MAX_COALESCE_GAP_PX - 0.1) / zoom;
    const bigGapSec = (MAX_COALESCE_GAP_PX + 1) / zoom;

    const clips = makeDenseClips(70, { durationSec: 10, gapSec: smallGapSec });
    // Shift clips 35..69 by an extra bigGapSec after clip 34 so gap(34->35) > MAX_COALESCE_GAP_PX.
    const extraShift = bigGapSec - smallGapSec;
    for (let i = 35; i < clips.length; i += 1) {
      clips[i] = clipRow({
        ...clips[i]!,
        timeline_start: clips[i]!.timeline_start + extraShift,
        timeline_end: clips[i]!.timeline_end + extraShift,
      });
    }

    const plan = lodClipPlan({
      clips,
      zoomPxPerSec: zoom,
      window: null,
      retainIds: new Set(),
    });
    expect(plan.clipIndices).toEqual([0, 69]);
    expect(plan.coalescedRuns).toHaveLength(2);
    expect(plan.coalescedRuns[0]).toMatchObject({
      key: "lod-c1",
      count: 34,
      startSec: clips[1]!.timeline_start,
      endSec: clips[34]!.timeline_end,
    });
    expect(plan.coalescedRuns[1]).toMatchObject({
      key: "lod-c35",
      count: 34,
      startSec: clips[35]!.timeline_start,
      endSec: clips[68]!.timeline_end,
    });
  });

  it("respects the active viewport window before coalescing", () => {
    // 100 clips * 10s at zoom 0.2 px/s => 2px each.
    const clips = makeDenseClips(100, { durationSec: 10, gapSec: 0 });
    // Window [40, 100] px at 0.2 px/s covers 200s..500s => clips 19..50 (plus endpoints 0, 99).
    const plan = lodClipPlan({
      clips,
      zoomPxPerSec: 0.2,
      window: { leftPx: 40, rightPx: 100 },
      retainIds: new Set(),
    });
    expect(plan.clipIndices).toEqual([0, 99]);
    expect(plan.coalescedRuns).toHaveLength(1);
    expect(plan.coalescedRuns[0]).toMatchObject({
      key: "lod-c19",
      startSec: 190,
      endSec: 510,
      count: 32,
    });
  });
});

function makeDensePending(
  count: number,
  opts: {
    durationSec?: number;
    stepSec?: number;
    type?: string;
    trackId?: string;
  } = {},
) {
  const durationSec = opts.durationSec ?? 2;
  const stepSec = opts.stepSec ?? 12;
  const trackId = opts.trackId ?? "host";
  const type = opts.type ?? "remove";
  return Array.from({ length: count }, (_, i) =>
    pendingEditView({
      id: `p${i}`,
      track_id: trackId,
      track_ids: [trackId],
      type,
      source_start: i * stepSec + 1,
      source_end: i * stepSec + 1 + durationSec,
      timeline_spans: [
        { start: i * stepSec + 1, end: i * stepSec + 1 + durationSec },
      ],
    }),
  );
}

describe("lodPendingPlan", () => {
  it("returns original entries and empty coalescedRuns when drawn pending items <= VIRTUALIZE_MIN_CLIPS, zoom <= 0, or no pending items", () => {
    const atLimit = pendingLaneEntries(
      makeDensePending(VIRTUALIZE_MIN_CLIPS, { type: "split", durationSec: 0 }),
      "host",
    );
    const manyClips = Array.from({ length: 70 }, (_, i) => ({
      kind: "clip" as const,
      id: `c${i}`,
      start: i * 10,
      index: i,
    }));
    const mixedAtLimit = [...manyClips, ...atLimit];
    const planAtLimit = lodPendingPlan({
      entries: mixedAtLimit,
      zoomPxPerSec: 200,
      retainEditIds: new Set(),
      focusedId: null,
    });
    expect(planAtLimit.entries).toBe(mixedAtLimit);
    expect(planAtLimit.coalescedRuns).toEqual([]);

    const dense = pendingLaneEntries(
      makeDensePending(VIRTUALIZE_MIN_CLIPS + 10),
      "host",
    );
    const planZeroZoom = lodPendingPlan({
      entries: dense,
      zoomPxPerSec: 0,
      retainEditIds: new Set(),
      focusedId: null,
    });
    expect(planZeroZoom.entries).toBe(dense);
    expect(planZeroZoom.coalescedRuns).toEqual([]);

    const clipOnly = [{ kind: "clip" as const, id: "c0", start: 0, index: 0 }];
    const planClipOnly = lodPendingPlan({
      entries: clipOnly,
      zoomPxPerSec: 0.1,
      retainEditIds: new Set(),
      focusedId: null,
    });
    expect(planClipOnly.entries).toBe(clipOnly);
    expect(planClipOnly.coalescedRuns).toEqual([]);
  });

  it("coalesces dense narrow pending edits while keeping endpoints, retained, focused neighbors, wide items, and clips", () => {
    // 100 pending edits spaced 12s apart, width 5s * 0.11 px/s = 0.55px (< MIN_PENDING_DOM_PX = 4px).
    // Gap between consecutive spans is 7s * 0.11 = 0.77px (<= MAX_PENDING_COALESCE_GAP_PX = 6px).
    const edits = makeDensePending(100, { durationSec: 5, stepSec: 12 });
    // Wide edit p50: 50s * 0.11 = 5.5px (>= MIN_PENDING_DOM_PX = 4px).
    edits[50] = pendingEditView({
      ...edits[50]!,
      timeline_spans: [
        {
          start: edits[50]!.timeline_spans[0]!.start,
          end: edits[50]!.timeline_spans[0]!.start + 50,
        },
      ],
    });
    expect(5 * 0.11).toBeLessThan(MIN_PENDING_DOM_PX);
    expect(50 * 0.11).toBeGreaterThanOrEqual(MIN_PENDING_DOM_PX);

    const clipEntry = {
      kind: "clip" as const,
      id: "c0",
      start: 0,
      index: 0,
    };
    const rawEntries = [clipEntry, ...pendingLaneEntries(edits, "host")];
    const plan = lodPendingPlan({
      entries: rawEntries,
      zoomPxPerSec: 0.11,
      retainEditIds: new Set(["p20"]),
      focusedId: "p80",
    });

    const keptPendingIds = plan.entries
      .filter((e) => e.kind === "pending")
      .map((e) => e.edits[0]!.id);
    // Endpoints (p0, p99), retained (p20), wide (p50), and focused p80 +- 10 (p70..p90) stay interactive.
    expect(keptPendingIds).toEqual([
      "p0",
      "p20",
      "p50",
      ...Array.from({ length: 21 }, (_, k) => `p${70 + k}`),
      "p99",
    ]);
    expect(plan.entries[0]).toBe(clipEntry);
    // Coalesced runs around kept pending items: [p1..p19], [p21..p49], [p51..p69], [p91..p98].
    expect(plan.coalescedRuns).toHaveLength(4);
    expect(plan.coalescedRuns.map((r) => r.count)).toEqual([19, 29, 19, 8]);
    expect(plan.coalescedRuns[0]).toMatchObject({
      key: "lod-p-p1:0",
      startSec: edits[1]!.timeline_spans[0]!.start,
      endSec: edits[19]!.timeline_spans[0]!.end,
      count: 19,
    });
  });

  it("coalesces by variant independently and splits when gap exceeds MAX_PENDING_COALESCE_GAP_PX", () => {
    const zoom = 0.2;
    const smallStepSec = 2 + (MAX_PENDING_COALESCE_GAP_PX - 0.5) / zoom;
    const bigGapSec = (MAX_PENDING_COALESCE_GAP_PX + 2) / zoom;
    const edits = makeDensePending(70, {
      durationSec: 2,
      stepSec: smallStepSec,
    });
    // Interleave a mute suggestion in the middle and shift edits[40..] by bigGapSec after edit 39.
    edits[15] = pendingEditView({
      ...edits[15]!,
      type: "mute",
      source_start: edits[15]!.source_start,
    });
    const extraShift = bigGapSec - (smallStepSec - 2);
    for (let i = 40; i < edits.length; i += 1) {
      const s = edits[i]!.timeline_spans[0]!;
      edits[i] = pendingEditView({
        ...edits[i]!,
        timeline_spans: [
          { start: s.start + extraShift, end: s.end + extraShift },
        ],
      });
    }

    const entries = pendingLaneEntries(edits, "host");
    const plan = lodPendingPlan({
      entries,
      zoomPxPerSec: zoom,
      retainEditIds: new Set(),
      focusedId: null,
    });

    // Endpoints p0 and p69 kept.
    expect(
      plan.entries.map((e) => (e.kind === "pending" ? e.edits[0]!.id : e.id)),
    ).toEqual(["p0", "p69"]);
    // "remove" runs split on p14->p16 (> MAX_PENDING_COALESCE_GAP_PX across p15) and p39->p40; "mute" coalesces independently.
    expect(
      plan.coalescedRuns
        .filter((r) => r.variant === "remove")
        .map((r) => r.count),
    ).toEqual([14, 24, 29]);
    expect(
      plan.coalescedRuns
        .filter((r) => r.variant === "mute")
        .map((r) => r.count),
    ).toEqual([1]);
  });
});
