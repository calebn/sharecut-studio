import { describe, expect, it } from "vitest";
import { CASES as FIXTURE_CASES, type ShellCase } from "../test/timedCases";
import { TIME_EPS_SEC } from "../types/limits.generated";
import type { ClipRow } from "../types/project";
import {
  clipSourceToTimeline,
  clipSourceToTimelineNearest,
  clipTimelineEnd,
  clipTimelineToSource,
  clipTimingDelta,
  clipVirtualPieces,
  stepsWithin,
} from "./clipTiming";
import {
  sourcePointToTimeline,
  sourceSecInClipToTimeline,
  timelinePointToSource,
} from "./timebase";

const CASES = FIXTURE_CASES;

/** Exact on an unscaled clip; a drifting clip's products round in the last bits. */
function expectTime(
  c: ShellCase,
  actual: number | null,
  expected: number | null,
) {
  if (expected === null || !c.clip.timing?.drift_ppm) {
    expect(actual).toBe(expected);
  } else {
    expect(actual).toBeCloseTo(expected, 9);
  }
}

function timedClip(c: ShellCase) {
  const { timing, ...rest } = c.clip;
  return {
    ...rest,
    timeline_end: c.timeline_end,
    ...(timing
      ? { timing: { method: "x", micro_fade_ms: 10, ...timing } }
      : {}),
  } as ClipRow;
}

describe("clip timing pinned to Clip in models/timeline.py (#2862)", () => {
  it.each(CASES)("virtual pieces and timeline end: $name", (c) => {
    const clip = timedClip(c);
    const pieces = clipVirtualPieces(clip);
    expect(pieces.map((p) => [p.srcA, p.srcB])).toEqual(
      c.pieces.map(([a, b]) => [a, b]),
    );
    pieces.forEach((p, i) => {
      expectTime(c, p.tlA, c.pieces[i]![2]);
    });
    expect(clipTimelineEnd(clip)).toBeCloseTo(c.timeline_end, 9);
  });

  it.each(CASES)("source to timeline: $name", (c) => {
    const clip = timedClip(c);
    for (const [source, expected] of c.source_to_timeline) {
      expectTime(c, clipSourceToTimeline(clip, source), expected);
    }
  });

  it.each(CASES)("timeline to source: $name", (c) => {
    const clip = timedClip(c);
    for (const [timeline, expected] of c.timeline_to_source) {
      expectTime(c, clipTimelineToSource(clip, timeline), expected);
    }
  });
});

describe("untimed clips keep the linear map", () => {
  const untimed = timedClip(CASES[0]!);

  it("is one piece with the linear shift", () => {
    expect(clipVirtualPieces(untimed)).toEqual([
      { srcA: 10, srcB: 40, tlA: 100, scale: 1 },
    ]);
    expect(clipTimelineEnd(untimed)).toBe(130);
  });

  it("agrees with the wrappers at every checked point", () => {
    for (const [source, expected] of CASES[0]!.source_to_timeline) {
      if (expected !== null && source < 40) {
        expect(sourcePointToTimeline([untimed], source)).toBe(expected);
      }
    }
    expect(timelinePointToSource([untimed], 115)).toBe(25);
  });
});

describe("wrappers follow the pieces of a timed clip", () => {
  const hole = timedClip(CASES.find((c) => c.name === "hole")!);
  const skip = timedClip(CASES.find((c) => c.name === "skip")!);

  it("timelinePointToSource is null in a hole and exact after it", () => {
    expect(timelinePointToSource([hole], 105)).toBe(15);
    expect(timelinePointToSource([hole], 110.5)).toBeNull();
    expect(timelinePointToSource([hole], 112)).toBe(20);
    expect(timelinePointToSource([hole], 131)).toBe(39);
    expect(timelinePointToSource([hole], 132)).toBeNull();
  });

  it("sourcePointToTimeline is null in a skipped span and half-open at the end", () => {
    expect(sourcePointToTimeline([skip], 19)).toBe(109);
    expect(sourcePointToTimeline([skip], 21)).toBeNull();
    expect(sourcePointToTimeline([skip], 23)).toBe(110);
    expect(sourcePointToTimeline([skip], 40)).toBeNull();
  });

  it("sourceSecInClipToTimeline lands a skipped span on the join and keeps the out point", () => {
    expect(sourceSecInClipToTimeline(skip, 21)).toBe(110);
    expect(sourceSecInClipToTimeline(skip, 40)).toBe(127);
    expect(sourceSecInClipToTimeline(hole, 20)).toBe(112);
    expect(sourceSecInClipToTimeline(hole, 40)).toBe(132);
  });

  it("nearest map extends the first piece back and clamps at the end", () => {
    expect(clipSourceToTimelineNearest(skip, 9)).toBe(99);
    expect(clipSourceToTimelineNearest(skip, 41)).toBe(127);
  });
});

describe("wrappers snap within the time epsilon", () => {
  const hole = timedClip(CASES.find((c) => c.name === "hole")!);
  const skip = timedClip(CASES.find((c) => c.name === "skip")!);
  const half = TIME_EPS_SEC / 2;

  it("lands a point just before a piece start on that piece", () => {
    expect(timelinePointToSource([hole], 112 - half)).toBeCloseTo(20, 8);
    expect(timelinePointToSource([hole], 112 - 2 * TIME_EPS_SEC)).toBeNull();
    expect(sourcePointToTimeline([skip], 23 - half)).toBeCloseTo(110, 8);
    expect(sourcePointToTimeline([skip], 23 - 2 * TIME_EPS_SEC)).toBeNull();
  });
});

describe("nearest map past a trailing skip", () => {
  const trailing = {
    source_start: 10,
    source_end: 40,
    timeline_start: 0,
    timing: {
      steps: [{ at: 38, delta_sec: -2 }],
      method: "bleed_lag",
      micro_fade_ms: 10,
    },
  };

  it("clamps the out point to the timeline end like Python", () => {
    expect(clipTimelineEnd(trailing)).toBe(28);
    expect(clipSourceToTimelineNearest(trailing, 40)).toBe(28);
    expect(clipSourceToTimelineNearest(trailing, 39)).toBe(28);
    expect(clipSourceToTimelineNearest(trailing, 37)).toBe(27);
  });
});

describe("steps inside a live range", () => {
  const timing = {
    method: "bleed_lag",
    micro_fade_ms: 10,
    steps: [
      { at: 20, delta_sec: 1 },
      { at: 35, delta_sec: -3 },
    ],
  };

  it("keeps a skip only when it ends inside the range", () => {
    expect(stepsWithin(timing, 10, 38).map((s) => s.at)).toEqual([20, 35]);
    expect(stepsWithin(timing, 10, 37).map((s) => s.at)).toEqual([20]);
  });

  it("drops a step at or outside either bound", () => {
    expect(stepsWithin(timing, 20, 40).map((s) => s.at)).toEqual([35]);
    expect(stepsWithin(timing, 10, 20)).toEqual([]);
  });
});

describe("a row that names steps but carries none", () => {
  const row = (over: Partial<ClipRow>) =>
    ({
      source_start: 10,
      source_end: 40,
      timeline_start: 100,
      timeline_end: 130,
      ...over,
    }) as ClipRow;

  it("reads the extra timeline length from its own end", () => {
    expect(clipTimingDelta(row({ timeline_end: 132, timing_steps: 1 }))).toBe(
      2,
    );
    expect(clipTimingDelta(row({ timeline_end: 127, timing_steps: 1 }))).toBe(
      -3,
    );
  });

  it("adds nothing without steps", () => {
    expect(clipTimingDelta(row({}))).toBe(0);
  });

  it("reads a drift-only row's extra length from its own end (#5589)", () => {
    // `timing_steps: 0` is a clip whose timing holds only a clock drift.
    expect(
      clipTimingDelta(row({ timeline_end: 130.03, timing_steps: 0 })),
    ).toBeCloseTo(0.03, 9);
  });
});

describe("a timed clip beside another covering clip", () => {
  const hole = timedClip(CASES.find((c) => c.name === "hole")!);
  const skip = timedClip(CASES.find((c) => c.name === "skip")!);
  const other = {
    ...timedClip(CASES[0]!),
    id: "other",
    source_start: 0,
    source_end: 200,
    timeline_start: 50,
    timeline_end: 250,
  } as ClipRow;

  it("falls through to the next clip when a hole has no source", () => {
    expect(timelinePointToSource([hole, other], 110.5)).toBe(60.5);
    expect(timelinePointToSource([other, hole], 110.5)).toBe(60.5);
  });

  it("keeps the earliest timeline point when a skip has no timeline", () => {
    expect(sourcePointToTimeline([skip, other], 21)).toBe(71);
    expect(sourcePointToTimeline([other, skip], 21)).toBe(71);
  });
});
