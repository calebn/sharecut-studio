import { describe, expect, it } from "vitest";
import { clipRow } from "../test/fixtures";
import { VIRTUALIZE_MIN_CLIPS } from "./useLaneViewportWindow";
import {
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
});
