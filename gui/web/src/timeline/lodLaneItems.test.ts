import { describe, expect, it } from "vitest";
import { clipRow } from "../test/fixtures";
import {
  lodClipPlan,
  MAX_COALESCE_GAP_PX,
  MIN_CLIP_DOM_PX,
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
