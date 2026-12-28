import { describe, expect, it } from "vitest";
import { edgeFadesSec } from "../audio/gainCurve";
import { TIMED_CASES, timedRow } from "../test/timedCases";
import type { ClipRow } from "../types/project";
import { clipGainDips } from "./clipGainOverlay";

function clip(over: Partial<ClipRow>): ClipRow {
  return {
    id: "c1",
    track_id: "t1",
    source_start: 0,
    source_end: 10,
    timeline_start: 0,
    timeline_end: 10,
    fade_in_ms: 0,
    fade_out_ms: 0,
    join_in_mode: "fade",
    join_left_clip_id: null,
    source_id: "s1",
    source_duration_sec: 20,
    recording_key: null,
    ...over,
  } as ClipRow;
}

const unity = [{ time: 0, value: 1 }];

const spans = (dips: ReturnType<typeof clipGainDips>): [number, number][] =>
  dips.map((d) => [d.points[0]?.time ?? NaN, d.points.at(-1)?.time ?? NaN]);

describe("clipGainDips", () => {
  it("draws nothing for a clip with no fade or mute", () => {
    expect(clipGainDips([clip({})], unity)).toEqual([]);
  });

  it("draws a fade-in as a ramp from 0 to the envelope level", () => {
    const [dip] = clipGainDips(
      [clip({ fade_in_ms: 500 })],
      [{ time: 0, value: 0.5 }],
    );
    expect(dip?.points[0]).toEqual({ time: 0, gain: 0 });
    expect(dip?.points.at(-1)?.time).toBeCloseTo(0.5);
    expect(dip?.points.at(-1)?.gain).toBeCloseTo(0.5);
  });

  it("draws a boosted or lowered clip exactly as an unchanged one", () => {
    const plain = clipGainDips([clip({ fade_in_ms: 500 })], unity);
    for (const gain_db of [12, -20])
      expect(clipGainDips([clip({ fade_in_ms: 500, gain_db })], unity)).toEqual(
        plain,
      );
    expect(clipGainDips([clip({ gain_db: 12 })], unity)).toEqual([]);
  });

  it("moves with its clip", () => {
    const [dip] = clipGainDips(
      [clip({ timeline_start: 4, timeline_end: 14, fade_in_ms: 500 })],
      unity,
    );
    expect(dip?.points[0]?.time).toBe(4);
  });

  it("draws a mute region at its place on the timeline", () => {
    const dips = clipGainDips(
      [
        clip({
          source_start: 2,
          source_end: 12,
          mute_regions: [{ start_s: 5, end_s: 6 }] as never,
        }),
      ],
      unity,
    );
    expect(dips).toHaveLength(1);
    expect(dips[0]?.points[0]?.time).toBeCloseTo(3);
    expect(Math.min(...(dips[0]?.points.map((p) => p.gain) ?? []))).toBe(0);
  });

  it("drops the fade-out before a cut and the fade-in after it", () => {
    const left = clip({ id: "a", fade_out_ms: 300, timeline_end: 5 });
    const right = clip({
      id: "b",
      timeline_start: 5,
      timeline_end: 10,
      fade_in_ms: 300,
      join_in_mode: "cut",
      join_left_clip_id: "a",
    });
    expect(clipGainDips([left, right], unity)).toEqual([]);
  });

  it("leaves a crossfade join to the render's blend", () => {
    const left = clip({ id: "a", fade_out_ms: 300, timeline_end: 5 });
    const right = clip({
      id: "b",
      timeline_start: 5,
      timeline_end: 10,
      fade_in_ms: 300,
      join_in_mode: "crossfade",
      join_left_clip_id: "a",
      join_crossfade_ms: 200,
    });
    expect(clipGainDips([left, right], unity)).toEqual([]);
  });

  it("still draws the edge fades of a crossfade that does not blend", () => {
    const left = clip({ id: "a", fade_out_ms: 300, timeline_end: 5 });
    const right = clip({
      id: "b",
      timeline_start: 5,
      timeline_end: 10,
      fade_in_ms: 300,
      join_in_mode: "crossfade",
      join_left_clip_id: "a",
      join_crossfade_ms: 0,
      join_crossfade_blocked: "no_headroom",
    });
    expect(clipGainDips([left, right], unity)).toHaveLength(2);
  });

  it("draws the fade-in of a first clip even when it is set to crossfade", () => {
    const first = clip({ fade_in_ms: 300, join_in_mode: "crossfade" });
    expect(clipGainDips([first], unity)).toHaveLength(1);
  });

  it("draws a fade-in and a mute that start together as two dips", () => {
    const dips = clipGainDips(
      [
        clip({
          fade_in_ms: 500,
          mute_regions: [{ start_s: 0, end_s: 1 }] as never,
        }),
      ],
      unity,
    );
    expect(dips).toHaveLength(2);
    expect(dips[0]?.points[0]?.time).toBe(dips[1]?.points[0]?.time);
  });
});

describe("clipGainDips for a timed clip", () => {
  const timed = (over: Partial<ClipRow> = {}) =>
    clip({
      source_end: 10,
      timeline_end: 12,
      timing: {
        steps: [{ at: 4, delta_sec: 2 }],
        method: "bleed_lag",
        micro_fade_ms: 10,
      },
      ...over,
    });

  it("places a mute after a hole where the timeline plays it", () => {
    const dips = clipGainDips(
      [timed({ mute_regions: [{ start_s: 6, end_s: 7 }] })],
      unity,
    );
    expect(dips).toHaveLength(3);
    const mute = dips.find((d) => d.points[0]?.time === 8);
    expect(mute?.points.at(-1)?.time).toBe(9);
  });

  it("splits a mute that spans a hole into one dip per piece", () => {
    const dips = clipGainDips(
      [timed({ mute_regions: [{ start_s: 3, end_s: 5 }] })],
      unity,
    );
    expect(dips).toHaveLength(4);
    expect(spans(dips)).toEqual(
      expect.arrayContaining([
        [3, 4],
        [6, 7],
      ]),
    );
  });

  it("draws inner micro-fades as well as the outer fades", () => {
    const dips = clipGainDips(
      [timed({ fade_in_ms: 500, fade_out_ms: 500 })],
      unity,
    );
    const got = spans(dips).sort((x, y) => x[0] - y[0]);
    const want = [
      [0, 0.5],
      [3.99, 4],
      [6, 6.01],
      [11.5, 12],
    ];
    expect(got).toHaveLength(want.length);
    got.forEach(([from, to], i) => {
      expect(from).toBeCloseTo(want[i]?.[0] ?? NaN, 9);
      expect(to).toBeCloseTo(want[i]?.[1] ?? NaN, 9);
    });
  });
});

describe("clipGainDips on the timed shells", () => {
  const byName = (name: string) => {
    const found = TIMED_CASES.find((c) => c.name === name);
    if (!found) throw new Error(`missing case ${name}`);
    return found;
  };

  it.each(TIMED_CASES)("draws the fades of $name as the render does", (c) => {
    const dips = clipGainDips([timedRow(c)], unity);
    const expectRows = c.shells?.expect ?? [];
    // A drifting clip's fades last its rate times their length (#5589).
    const scale = 1 + (c.clip.timing?.drift_ppm ?? 0) * 1e-6;
    const want: [number, number][] = [];
    for (const [srcA, srcB, tlA, fi, fo] of expectRows) {
      const len = srcB - srcA;
      const tlB = tlA + len * scale;
      const [fadeIn, fadeOut] = edgeFadesSec(len, fi / 1000, fo / 1000);
      if (fi > 0) want.push([tlA, tlA + fadeIn * scale]);
      if (fo > 0) want.push([tlB - fadeOut * scale, tlB]);
    }
    const got = spans(dips);
    expect(got).toHaveLength(want.length);
    for (const [from, to] of want)
      expect(
        got.some(
          ([a, b]) => Math.abs(a - from) < 1e-9 && Math.abs(b - to) < 1e-9,
        ),
      ).toBe(true);
    for (const dip of dips) {
      expect(dip.clipId).toBe(c.clip.id);
      expect(Math.min(...dip.points.map((p) => p.gain))).toBeCloseTo(0, 9);
    }
  });

  it("draws an inner micro-fade as a linear ramp", () => {
    const hole = byName("hole");
    const dips = clipGainDips(
      [timedRow(hole, { fade_in_ms: 0, fade_out_ms: 0 })],
      unity,
    );
    for (const dip of dips) {
      const [a, b] = [dip.points[0], dip.points.at(-1)];
      expect(Math.abs((a?.gain ?? 0) - (b?.gain ?? 0))).toBeCloseTo(1, 9);
      expect(dip.points.every((p) => p.gain >= 0 && p.gain <= 1)).toBe(true);
    }
  });

  it("widens the inner dips with micro_fade_ms", () => {
    const hole = byName("hole");
    const wide = byName("hole_micro_fade_25");
    const inner = (c: typeof hole) =>
      spans(
        clipGainDips([timedRow(c, { fade_in_ms: 0, fade_out_ms: 0 })], unity),
      );
    expect(inner(hole).map(([a, b]) => b - a)).toEqual([
      expect.closeTo(0.01, 9),
      expect.closeTo(0.01, 9),
    ]);
    expect(inner(wide).map(([a, b]) => b - a)).toEqual([
      expect.closeTo(0.025, 9),
      expect.closeTo(0.025, 9),
    ]);
  });

  const piece = (over: Partial<ClipRow> = {}) =>
    clip({
      source_start: 0,
      source_end: 1,
      timeline_start: 0,
      timeline_end: 1,
      timing: { steps: [], method: "bleed_lag", micro_fade_ms: 10 },
      ...over,
    });

  it("clamps a 15 ms inner piece to 10 ms in and 5 ms out", () => {
    const row = clip({
      source_end: 1,
      timeline_end: 2,
      timing: {
        steps: [
          { at: 0.5, delta_sec: 0.5 },
          { at: 0.515, delta_sec: 0.5 },
        ],
        method: "bleed_lag",
        micro_fade_ms: 10,
      },
    });
    const ms = spans(clipGainDips([row], unity))
      .map(([a, b]) => (b - a) * 1000)
      .sort((x, y) => x - y);
    expect(ms).toHaveLength(4);
    [5, 10, 10, 10].forEach((want, i) => {
      expect(ms[i]).toBeCloseTo(want, 6);
    });
  });

  it("clamps an over-long outer fade of a single piece like the render", () => {
    const dips = clipGainDips(
      [piece({ fade_in_ms: 800, fade_out_ms: 800 })],
      unity,
    );
    const ms = spans(dips)
      .map(([a, b]) => (b - a) * 1000)
      .sort((x, y) => x - y);
    expect(ms).toHaveLength(2);
    expect(ms[0]).toBeCloseTo(500, 6);
    expect(ms[1]).toBeCloseTo(500, 6);
  });

  const holed = (over: Partial<ClipRow> = {}) =>
    clip({
      id: "b",
      source_end: 10,
      timeline_start: 5,
      timeline_end: 17,
      fade_in_ms: 300,
      fade_out_ms: 300,
      timing: {
        steps: [{ at: 4, delta_sec: 2 }],
        method: "bleed_lag",
        micro_fade_ms: 10,
      },
      ...over,
    });

  it("draws no outer dip into a cut but keeps the inner ones", () => {
    const left = clip({ id: "a", timeline_end: 5, fade_out_ms: 300 });
    const right = holed({
      join_in_mode: "cut",
      join_left_clip_id: "a",
    });
    const into = spans(clipGainDips([left, right], unity));
    expect(into).toHaveLength(3);
    expect(into.some(([a]) => Math.abs(a - 5) < 1e-9)).toBe(false);
  });

  it("draws no outer dip out of a cut but keeps the inner ones", () => {
    const cutOut = holed({ id: "a", timeline_start: 0, timeline_end: 12 });
    const next = clip({
      id: "n",
      timeline_start: 12,
      timeline_end: 20,
      join_in_mode: "cut",
      join_left_clip_id: "a",
    });
    const out = spans(clipGainDips([cutOut, next], unity));
    expect(out).toHaveLength(3);
    expect(out.some(([, b]) => Math.abs(b - 12) < 1e-9)).toBe(false);
  });

  it("keeps the parent id on the inner dips of a timed clip beside an untimed cut", () => {
    const left = clip({ id: "a", timeline_end: 5, fade_out_ms: 300 });
    const into = clipGainDips(
      [left, holed({ join_in_mode: "cut", join_left_clip_id: "a" })],
      unity,
    );
    expect(into.map((d) => d.clipId)).toEqual(["b", "b", "b"]);
    const cutOut = holed({ id: "a", timeline_start: 0, timeline_end: 12 });
    const next = clip({
      id: "n",
      timeline_start: 12,
      timeline_end: 20,
      join_in_mode: "cut",
      join_left_clip_id: "a",
    });
    const out = clipGainDips([cutOut, next], unity);
    expect(out.map((d) => d.clipId)).toEqual(["a", "a", "a"]);
  });

  it("draws no outer dip on a blended crossfade but keeps the inner ones", () => {
    const left = clip({ id: "a", timeline_end: 5, fade_out_ms: 300 });
    const right = holed({
      join_in_mode: "crossfade",
      join_left_clip_id: "a",
      join_crossfade_ms: 200,
    });
    const got = spans(clipGainDips([left, right], unity));
    expect(got).toHaveLength(3);
    expect(got.some(([a]) => Math.abs(a - 5) < 1e-9)).toBe(false);
  });

  it("draws no inner dip with micro_fade_ms 0", () => {
    const row = holed({
      fade_in_ms: 0,
      fade_out_ms: 0,
      timing: {
        steps: [{ at: 4, delta_sec: 2 }],
        method: "bleed_lag",
        micro_fade_ms: 0,
      },
    });
    expect(clipGainDips([row], unity)).toEqual([]);
  });

  it("leaves an untimed clip's fades unclamped", () => {
    const dips = clipGainDips(
      [
        clip({
          fade_in_ms: 800,
          fade_out_ms: 800,
          source_end: 1,
          timeline_end: 1,
        }),
      ],
      unity,
    );
    expect(spans(dips).map(([a, b]) => b - a)).toEqual([0.5, 0.5]);
  });
});

describe("clipGainDips at a short authored gap", () => {
  const left = clip({
    id: "left",
    timeline_end: 3.2,
    source_end: 3,
    timing: {
      method: "bleed_lag",
      micro_fade_ms: 10,
      steps: [{ at: 1, delta_sec: 0.2 }],
    },
  });
  const right = clip({
    id: "right",
    source_start: 4,
    source_end: 7,
    timeline_start: 3.22,
    timeline_end: 6.22,
    join_in_mode: "cut",
    join_left_clip_id: "left",
  });
  const rounded = (dips: ReturnType<typeof clipGainDips>) =>
    dips.map(({ clipId, points }) => [
      clipId,
      Math.round(points[0]!.time * 1000),
      Math.round(points.at(-1)!.time * 1000),
    ]);

  it("adds only external gap ramps to the timed shells and keeps the internal ramps", () => {
    expect(rounded(clipGainDips([left, right], unity))).toEqual([
      ["left", 990, 1000],
      ["left", 1200, 1210],
      ["left", 3190, 3200],
      ["right", 3220, 3230],
    ]);
  });

  it.each([3.2, 3.28])(
    "does not add gap ramps for a seam or long gap at %s",
    (start) => {
      expect(
        rounded(
          clipGainDips(
            [
              { ...left },
              {
                ...right,
                timeline_start: start,
                timeline_end: start + 3,
              },
            ],
            unity,
          ),
        ),
      ).toEqual([
        ["left", 990, 1000],
        ["left", 1200, 1210],
      ]);
    },
  );

  it("keeps longer authored fades and respects a zero lane minimum", () => {
    const noMinimum = {
      ...left,
      timing: { ...left.timing!, micro_fade_ms: 0 },
    };
    expect(
      rounded(
        clipGainDips(
          [
            noMinimum,
            {
              ...right,
              fade_in_ms: 25,
              fade_in_curve: "s",
            },
          ],
          unity,
        ),
      ),
    ).toEqual([["right", 3220, 3245]]);
  });
});

describe("clipGainDips with fade curves", () => {
  const gainAt = (over: Partial<ClipRow>, time: number) => {
    const dip = clipGainDips([clip({ fade_in_ms: 1000, ...over })], unity)[0];
    const point = dip?.points.find((p) => Math.abs(p.time - time) < 1e-9);
    if (!point) throw new Error(`no dip point at ${time}`);
    return point.gain;
  };

  it("draws the edge curve, linear when none is saved", () => {
    expect(gainAt({}, 0.5)).toBeCloseTo(0.5, 6);
    expect(gainAt({ fade_in_curve: "s" }, 0.5)).toBeCloseTo(0.5, 6);
    expect(gainAt({ fade_in_curve: "equal_power" }, 0.5)).toBeCloseTo(
      0.707107,
      5,
    );
  });

  it("draws a blended edge flat, whatever curve the clip stores", () => {
    const left = clip({ id: "l", timeline_end: 5, source_end: 5 });
    const right = clip({
      id: "r",
      source_start: 5,
      timeline_start: 5,
      join_left_clip_id: "l",
      join_in_mode: "crossfade",
      join_crossfade_ms: 200,
      fade_in_ms: 1000,
      fade_in_curve: "s",
    });
    expect(clipGainDips([left, right], unity)).toEqual([]);
  });
});

describe("clipGainDips on a drifting clip (#5589)", () => {
  it("draws a mute where the clip plays its source at its rate", () => {
    const scale = 1 + 1000e-6;
    const dips = clipGainDips(
      [
        clip({
          timeline_start: 100,
          source_start: 10,
          source_end: 400,
          timeline_end: 100 + 390 * scale,
          timing: {
            steps: [],
            method: "bleed_lag",
            micro_fade_ms: 0,
            drift_ppm: 1000,
          },
          timing_steps: 0,
          mute_regions: [{ start_s: 300, end_s: 301 }] as never,
        }),
      ],
      unity,
    );
    const [span] = spans(dips);
    // At rate 1 the mute would start at 390 s, 290 ms early.
    expect(span?.[0]).toBeCloseTo(100 + 290 * scale, 9);
    expect(span?.[1]).toBeCloseTo(100 + 291 * scale, 9);
  });
});
