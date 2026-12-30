import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import { clipRow } from "../test/fixtures";
import type { ClipRow } from "../types/project";
import { VIRTUALIZE_MIN_CLIPS } from "./useLaneViewportWindow";
import {
  MIN_SEAM_SPACING_PX,
  type SeamItem,
  visibleClipIndices,
  visibleJoinPairs,
  visibleSeamIndices,
} from "./visibleLaneItems";

function makeClips(count: number, durationSec = 2) {
  return Array.from({ length: count }, (_, i) =>
    clipRow({
      id: `c${i}`,
      source_start: i * durationSec,
      source_end: (i + 1) * durationSec,
      timeline_start: i * durationSec,
      timeline_end: (i + 1) * durationSec,
      join_left_clip_id: i > 0 ? `c${i - 1}` : null,
    }),
  );
}

describe("visibleClipIndices", () => {
  it("returns all indices when below VIRTUALIZE_MIN_CLIPS, window is null, or zoom <= 0", () => {
    const atLimit = makeClips(VIRTUALIZE_MIN_CLIPS);
    const allAtLimit = atLimit.map((_, i) => i);
    expect(
      visibleClipIndices({
        clips: atLimit,
        zoomPxPerSec: 50,
        window: { leftPx: 0, rightPx: 100 },
        retainIds: new Set(),
      }),
    ).toEqual(allAtLimit);

    const many = makeClips(VIRTUALIZE_MIN_CLIPS + 10);
    const allMany = many.map((_, i) => i);
    expect(
      visibleClipIndices({
        clips: many,
        zoomPxPerSec: 50,
        window: null,
        retainIds: new Set(),
      }),
    ).toEqual(allMany);

    expect(
      visibleClipIndices({
        clips: many,
        zoomPxPerSec: 0,
        window: { leftPx: 0, rightPx: 100 },
        retainIds: new Set(),
      }),
    ).toEqual(allMany);
  });

  it("keeps first, last, retained, and window-overlapping clips in ascending order", () => {
    // Each clip is 2s * 50px/s = 100px wide: clip i spans [i*100, (i+1)*100].
    const clips = makeClips(80);
    // Window [1050, 1250] overlaps clips 10 ([1000,1100]), 11 ([1100,1200]), 12 ([1200,1300]).
    // Plus first (0), last (79), and retained mid-lane clip c40.
    expect(
      visibleClipIndices({
        clips,
        zoomPxPerSec: 50,
        window: { leftPx: 1050, rightPx: 1250 },
        retainIds: new Set(["c40"]),
      }),
    ).toEqual([0, 10, 11, 12, 40, 79]);
  });

  it("includes clips touching either window boundary without duplicating retained endpoints", () => {
    const clips = makeClips(80);
    // Window [100, 300] touches clip 0 ([0,100]), 1 ([100,200]), 2 ([200,300]), 3 ([300,400]).
    // Retaining c0 and c79 must not duplicate 0 or 79.
    expect(
      visibleClipIndices({
        clips,
        zoomPxPerSec: 50,
        window: { leftPx: 100, rightPx: 300 },
        retainIds: new Set(["c0", "c79"]),
      }),
    ).toEqual([0, 1, 2, 3, 79]);
  });
});

describe("visibleJoinPairs", () => {
  const clips = makeClips(8);
  const joins = clips.slice(1).map((right, idx) => ({
    id: `j-${clips[idx]!.id}-${right.id}`,
    left: clips[idx]!,
    right,
  }));

  it("returns joins unmodified when window is null or zoom <= 0", () => {
    expect(
      visibleJoinPairs({
        joins,
        zoomPxPerSec: 50,
        window: null,
        retainClipIds: new Set(),
      }),
    ).toBe(joins);
    expect(
      visibleJoinPairs({
        joins,
        zoomPxPerSec: 0,
        window: { leftPx: 0, rightPx: 100 },
        retainClipIds: new Set(),
      }),
    ).toBe(joins);
  });

  it("retains joins in window plus retained endpoints, activeJoinRightClipId, and rollPreview", () => {
    // Joins sit at x = 100, 200, 300, 400, 500, 600, 700 (c1..c7 starts at 2s..14s * 50).
    // Window [190, 210] keeps j-c1-c2 (at 200).
    // retainClipIds has "c4" -> keeps j-c3-c4 (right=c4) and j-c4-c5 (left=c4).
    // activeJoinRightClipId = "c6" -> keeps j-c5-c6.
    // rollPreview = { leftClipId: "c6", rightClipId: "c7" } -> keeps j-c5-c6 and j-c6-c7.
    const out = visibleJoinPairs({
      joins,
      zoomPxPerSec: 50,
      window: { leftPx: 190, rightPx: 210 },
      retainClipIds: new Set(["c4"]),
      activeJoinRightClipId: "c6",
      rollPreview: { leftClipId: "c6", rightClipId: "c7" },
    });
    expect(out.map((j) => j.id)).toEqual([
      "j-c1-c2",
      "j-c3-c4",
      "j-c4-c5",
      "j-c5-c6",
      "j-c6-c7",
    ]);
  });

  it("culls dense occluded joins at fit-to-window while retaining spaced and active joins", () => {
    // 70 clips -> 69 joins (> VIRTUALIZE_MIN_CLIPS). At zoom 0.25, 10s clips place joins 2.5px apart (< 12px).
    const denseClips = makeClips(70, 10);
    // Insert a wide 120s clip at index 35 so joins around c35 have 30px spacing (>= 12px).
    const shift = 110;
    denseClips[35] = clipRow({
      ...denseClips[35]!,
      timeline_end: denseClips[35]!.timeline_end + shift,
      source_end: denseClips[35]!.source_end + shift,
    });
    for (let i = 36; i < denseClips.length; i += 1) {
      denseClips[i] = clipRow({
        ...denseClips[i]!,
        timeline_start: denseClips[i]!.timeline_start + shift,
        timeline_end: denseClips[i]!.timeline_end + shift,
      });
    }
    const denseJoins = denseClips.slice(1).map((right, idx) => ({
      id: `j-${denseClips[idx]!.id}-${right.id}`,
      left: denseClips[idx]!,
      right,
    }));

    const out = visibleJoinPairs({
      joins: denseJoins,
      zoomPxPerSec: 0.25,
      window: null,
      retainClipIds: new Set(["c10"]),
      activeJoinRightClipId: "c20",
      rollPreview: { leftClipId: "c30", rightClipId: "c31" },
    });
    const ids = out.map((j) => j.id);
    // Retained clips/joins always stay mounted:
    expect(ids).toContain("j-c9-c10");
    expect(ids).toContain("j-c10-c11");
    expect(ids).toContain("j-c19-c20");
    expect(ids).toContain("j-c30-c31");
    // Occluded dense joins (like j-c2-c3, 2.5px from neighbors) are culled:
    expect(ids).not.toContain("j-c2-c3");
    // j-c35-c36 sits 30px after j-c34-c35 (>= 12px), but only 2.5px before j-c36-c37 (< 12px),
    // so both neighbors must clear MIN_SEAM_SPACING_PX before an unretained join mounts.
    expect(MIN_SEAM_SPACING_PX).toBe(12);
    expect(ids).not.toContain("j-c35-c36");
  });

  it("keeps an isolated dense join whose left and right neighbors are both >= MIN_SEAM_SPACING_PX away", () => {
    const denseClips = makeClips(70, 10);
    // Widen c34 and c35 by +100s each so j-c34-c35 has 27.5px spacing on both sides at zoom 0.25.
    denseClips[34] = clipRow({
      ...denseClips[34]!,
      timeline_end: denseClips[34]!.timeline_end + 100,
    });
    for (let i = 35; i < denseClips.length; i += 1) {
      denseClips[i] = clipRow({
        ...denseClips[i]!,
        timeline_start:
          denseClips[i]!.timeline_start + 100 + (i > 35 ? 100 : 0),
        timeline_end: denseClips[i]!.timeline_end + 200,
      });
    }
    const denseJoins = denseClips.slice(1).map((right, idx) => ({
      id: `j-${denseClips[idx]!.id}-${right.id}`,
      left: denseClips[idx]!,
      right,
    }));

    const out = visibleJoinPairs({
      joins: denseJoins,
      zoomPxPerSec: 0.25,
      window: null,
      retainClipIds: new Set(),
    });
    expect(out.map((j) => j.id)).toEqual(["j-c34-c35"]);
  });
});

describe("visibleSeamIndices", () => {
  const seams = [
    { id: "s0", atSec: 2, leftClipId: "c0", rightClipId: "c1" },
    { id: "s1", joinSec: 4, left: { id: "c1" }, right: { id: "c2" } },
    { id: "s2", atSec: 10, leftClipId: "c4", rightClipId: "c5" },
    { id: "s3", atSec: 20, leftClipId: "c9", rightClipId: "c10" },
  ];

  it("returns all seam indices when window is null or zoom <= 0", () => {
    expect(
      visibleSeamIndices({
        seams,
        zoomPxPerSec: 50,
        window: null,
      }),
    ).toEqual([0, 1, 2, 3]);
    expect(
      visibleSeamIndices({
        seams,
        zoomPxPerSec: -1,
        window: { leftPx: 0, rightPx: 100 },
      }),
    ).toEqual([0, 1, 2, 3]);
  });

  it("keeps seams in window plus selectedSeamId and rollPreview matches", () => {
    // x positions at zoom 50: 100, 200, 500, 1000.
    expect(
      visibleSeamIndices({
        seams,
        zoomPxPerSec: 50,
        window: { leftPx: 150, rightPx: 250 },
        selectedSeamId: "s3",
        rollPreview: { leftClipId: "c4", rightClipId: "c99" },
      }),
    ).toEqual([1, 2, 3]);
  });

  it("culls dense occluded seams at fit-to-window while retaining isolated and active seams", () => {
    const denseSeams = Array.from({ length: 70 }, (_, i) => ({
      id: `s${i}`,
      joinSec: i === 35 ? i * 5 + 100 : i > 35 ? i * 5 + 200 : i * 5,
      leftClipId: `c${i}`,
      rightClipId: `c${i + 1}`,
    }));
    // At zoom 0.5, normal spacing is 2.5px (< 12px); s35 is 52.5px from s34 and 52.5px from s36.
    expect(
      visibleSeamIndices({
        seams: denseSeams,
        zoomPxPerSec: 0.5,
        window: null,
        selectedSeamId: "s5",
        rollPreview: { leftClipId: "c10", rightClipId: "c999" },
        retainClipIds: new Set(["c20"]),
      }),
    ).toEqual([5, 10, 19, 20, 35]);
  });
});

function refVisibleClipIndices(opts: {
  clips: readonly ClipRow[];
  zoomPxPerSec: number;
  window: { leftPx: number; rightPx: number } | null;
  retainIds: ReadonlySet<string>;
}): number[] {
  const { clips, zoomPxPerSec, window, retainIds } = opts;
  if (!window || clips.length <= VIRTUALIZE_MIN_CLIPS || zoomPxPerSec <= 0) {
    return clips.map((_, i) => i);
  }
  const indices: number[] = [];
  for (let i = 0; i < clips.length; i += 1) {
    const clip = clips[i]!;
    if (i === 0 || i === clips.length - 1 || retainIds.has(clip.id)) {
      indices.push(i);
      continue;
    }
    const startPx = clip.timeline_start * zoomPxPerSec;
    const endPx = clip.timeline_end * zoomPxPerSec;
    if (endPx >= window.leftPx && startPx <= window.rightPx) {
      indices.push(i);
    }
  }
  return indices;
}

function refVisibleJoinPairs<
  T extends { id: string; left: ClipRow; right: ClipRow },
>(opts: {
  joins: readonly T[];
  zoomPxPerSec: number;
  window: { leftPx: number; rightPx: number } | null;
  retainClipIds: ReadonlySet<string>;
  activeJoinRightClipId?: string | null;
  rollPreview?: { leftClipId: string; rightClipId: string } | null;
}): readonly T[] {
  const {
    joins,
    zoomPxPerSec,
    window,
    retainClipIds,
    activeJoinRightClipId,
    rollPreview,
  } = opts;
  const dense = joins.length > VIRTUALIZE_MIN_CLIPS;
  if (zoomPxPerSec <= 0 || (!window && !dense)) {
    return joins;
  }
  return joins.filter((j, i) => {
    if (
      retainClipIds.has(j.left.id) ||
      retainClipIds.has(j.right.id) ||
      j.right.id === activeJoinRightClipId ||
      (rollPreview != null &&
        (rollPreview.leftClipId === j.left.id ||
          rollPreview.rightClipId === j.right.id))
    ) {
      return true;
    }
    const joinPx = j.right.timeline_start * zoomPxPerSec;
    if (window && (joinPx < window.leftPx || joinPx > window.rightPx)) {
      return false;
    }
    if (dense) {
      const prevPx =
        i > 0 ? joins[i - 1]!.right.timeline_start * zoomPxPerSec : null;
      const nextPx =
        i + 1 < joins.length
          ? joins[i + 1]!.right.timeline_start * zoomPxPerSec
          : null;
      if (
        (prevPx !== null && Math.abs(joinPx - prevPx) < MIN_SEAM_SPACING_PX) ||
        (nextPx !== null && Math.abs(nextPx - joinPx) < MIN_SEAM_SPACING_PX)
      ) {
        return false;
      }
    }
    return true;
  });
}

function refVisibleSeamIndices(opts: {
  seams: readonly SeamItem[];
  zoomPxPerSec: number;
  window: { leftPx: number; rightPx: number } | null;
  selectedSeamId?: string | null;
  rollPreview?: { leftClipId: string; rightClipId: string } | null;
  retainClipIds?: ReadonlySet<string>;
}): number[] {
  const {
    seams,
    zoomPxPerSec,
    window,
    selectedSeamId,
    rollPreview,
    retainClipIds,
  } = opts;
  const dense = seams.length > VIRTUALIZE_MIN_CLIPS;
  if (zoomPxPerSec <= 0 || (!window && !dense)) {
    return seams.map((_, i) => i);
  }
  const indices: number[] = [];
  for (let i = 0; i < seams.length; i += 1) {
    const seam = seams[i]!;
    const leftId = seam.leftClipId ?? seam.left?.id;
    const rightId = seam.rightClipId ?? seam.right?.id;
    if (
      seam.id === selectedSeamId ||
      (rollPreview != null &&
        (leftId === rollPreview.leftClipId ||
          rightId === rollPreview.rightClipId)) ||
      (retainClipIds != null &&
        ((leftId != null && retainClipIds.has(leftId)) ||
          (rightId != null && retainClipIds.has(rightId))))
    ) {
      indices.push(i);
      continue;
    }
    const xPx = (seam.atSec ?? seam.joinSec ?? 0) * zoomPxPerSec;
    if (window && (xPx < window.leftPx || xPx > window.rightPx)) {
      continue;
    }
    if (dense) {
      const prevPx =
        i > 0
          ? (seams[i - 1]!.atSec ?? seams[i - 1]!.joinSec ?? 0) * zoomPxPerSec
          : null;
      const nextPx =
        i + 1 < seams.length
          ? (seams[i + 1]!.atSec ?? seams[i + 1]!.joinSec ?? 0) * zoomPxPerSec
          : null;
      if (
        (prevPx !== null && Math.abs(xPx - prevPx) < MIN_SEAM_SPACING_PX) ||
        (nextPx !== null && Math.abs(nextPx - xPx) < MIN_SEAM_SPACING_PX)
      ) {
        continue;
      }
    }
    indices.push(i);
  }
  return indices;
}

describe("visibleLaneItems randomized parity", () => {
  it("matches linear reference on dense, sparse, boundary-exact, duplicate-ID, and unsorted inputs", async () => {
    await fc.assert(
      fc.property(
        fc.integer({ min: 65, max: 110 }),
        fc.boolean(),
        fc.boolean(),
        fc.constantFrom(0.2, 2.5, 50),
        fc.double({ min: -10, max: 400, noNaN: true, noDefaultInfinity: true }),
        fc.double({ min: -5, max: 250, noNaN: true, noDefaultInfinity: true }),
        fc.array(fc.integer({ min: 0, max: 109 }), { maxLength: 6 }),
        (count, sorted, dupIds, zoom, leftSec, spanSec, retainPick) => {
          const clips: ClipRow[] = [];
          let t = 0;
          for (let i = 0; i < count; i += 1) {
            const start = sorted ? t : ((i * 37) % count) * 3;
            const dur = i % 7 === 0 ? 30 : 2;
            t = start + dur + (i % 5 === 0 ? 15 : 0);
            clips.push(
              clipRow({
                id: dupIds && i % 11 === 0 ? "dup-clip" : `c${i}`,
                timeline_start: start,
                timeline_end: start + dur,
              }),
            );
          }
          const joins = clips.slice(1).map((right, idx) => ({
            id: `j-${idx}`,
            left: clips[idx]!,
            right,
          }));
          const seams: SeamItem[] = clips.slice(1).map((right, idx) => ({
            id: dupIds && idx % 13 === 0 ? "dup-seam" : `s-${idx}`,
            atSec: right.timeline_start,
            leftClipId: clips[idx]!.id,
            rightClipId: right.id,
          }));
          const window = {
            leftPx: leftSec * zoom,
            rightPx: (leftSec + spanSec) * zoom,
          };
          const retainIds = new Set(
            retainPick.map((idx) => clips[idx % clips.length]!.id),
          );
          const activeJoinRightClipId =
            clips[Math.min(5, clips.length - 1)]!.id;
          const rollPreview = {
            leftClipId: clips[Math.min(10, clips.length - 1)]!.id,
            rightClipId: clips[Math.min(20, clips.length - 1)]!.id,
          };
          const selectedSeamId = seams[Math.min(15, seams.length - 1)]!.id;

          expect(
            visibleClipIndices({
              clips,
              zoomPxPerSec: zoom,
              window,
              retainIds,
            }),
          ).toEqual(
            refVisibleClipIndices({
              clips,
              zoomPxPerSec: zoom,
              window,
              retainIds,
            }),
          );
          expect(
            visibleJoinPairs({
              joins,
              zoomPxPerSec: zoom,
              window,
              retainClipIds: retainIds,
              activeJoinRightClipId,
              rollPreview,
            }),
          ).toEqual(
            refVisibleJoinPairs({
              joins,
              zoomPxPerSec: zoom,
              window,
              retainClipIds: retainIds,
              activeJoinRightClipId,
              rollPreview,
            }),
          );
          expect(
            visibleSeamIndices({
              seams,
              zoomPxPerSec: zoom,
              window,
              selectedSeamId,
              rollPreview,
              retainClipIds: retainIds,
            }),
          ).toEqual(
            refVisibleSeamIndices({
              seams,
              zoomPxPerSec: zoom,
              window,
              selectedSeamId,
              rollPreview,
              retainClipIds: retainIds,
            }),
          );
        },
      ),
      { numRuns: 120 },
    );
  });
});
