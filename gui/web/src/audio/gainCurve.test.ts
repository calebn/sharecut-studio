import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { SRC_ROOT } from "../test/sourceFiles";
import {
  automaticGainAt,
  automaticSpansOf,
  edgeFadesSec,
  effectiveGainAt,
  envelopeGainAt,
  fadeGainAt,
  gainBreakpoints,
  muteGainAt,
  muteSpansOf,
} from "./gainCurve";

const { edge_fades: EDGE_FADES } = JSON.parse(
  readFileSync(
    join(SRC_ROOT, "../../../contracts/join-length-limits.json"),
    "utf8",
  ),
) as {
  edge_fades: {
    name: string;
    clip_sec: number;
    asked: [number, number];
    plays: [number, number];
  }[];
};

interface Case {
  name: string;
  points: { time: number; value: number }[];
  clip: { start: number; end: number; fade_in: number; fade_out: number };
  samples: [number, number][];
}

/** FFmpeg evaluates `volume=eval=frame` once per 1024-sample frame at 48 kHz: the render lags a slope by up to this. */
const FRAME_SEC = 1024 / 48000;
const TOLERANCE = 0.005;

const fixture = JSON.parse(
  readFileSync(
    `${process.cwd()}/../../tests/fixtures/gain_curve/cases.json`,
    "utf8",
  ),
) as { cases: Case[] };

const clipOf = (c: Case) => ({
  timelineStartSec: c.clip.start,
  timelineEndSec: c.clip.end,
  fadeInSec: c.clip.fade_in,
  fadeOutSec: c.clip.fade_out,
});

describe("gain curve", () => {
  it.each(fixture.cases)("$name matches what the render produces", (c) => {
    for (const [at, expected] of c.samples) {
      const lagged = Array.from({ length: 9 }, (_, step) =>
        effectiveGainAt(c.points, clipOf(c), at - (step * FRAME_SEC) / 8),
      );
      expect(expected, `${c.name} at ${at}`).toBeGreaterThanOrEqual(
        Math.min(...lagged) - TOLERANCE,
      );
      expect(expected, `${c.name} at ${at}`).toBeLessThanOrEqual(
        Math.max(...lagged) + TOLERANCE,
      );
    }
  });

  it("starts a fade at the envelope's level and returns to it", () => {
    const clip = {
      timelineStartSec: 1,
      timelineEndSec: 3,
      fadeInSec: 0.2,
      fadeOutSec: 0.2,
    };
    const flat = [{ time: 0, value: 0.5 }];
    expect(effectiveGainAt(flat, clip, 1)).toBe(0);
    expect(effectiveGainAt(flat, clip, 1.2)).toBeCloseTo(0.5);
    expect(effectiveGainAt(flat, clip, 2)).toBeCloseTo(0.5);
    expect(effectiveGainAt(flat, clip, 3)).toBe(0);
  });

  it.each(EDGE_FADES)("plays edge fades as the render does: $name", (c) => {
    const [fadeIn, fadeOut] = edgeFadesSec(c.clip_sec, ...c.asked);
    expect(fadeIn).toBeCloseTo(c.plays[0], 9);
    expect(fadeOut).toBeCloseTo(c.plays[1], 9);
  });

  it("lets a long fade run into a crossfade, as the render does", () => {
    const clip = {
      timelineStartSec: 0,
      timelineEndSec: 7.5,
      fadeInSec: 8,
      fadeOutSec: 1,
      blendsOut: true,
    };
    expect(fadeGainAt(clip, 3)).toBeCloseTo(0.4, 9);
  });

  it("keeps a fade inside its clip", () => {
    expect(
      fadeGainAt(
        {
          timelineStartSec: 0,
          timelineEndSec: 0.1,
          fadeInSec: 0.2,
          fadeOutSec: 0,
        },
        0.05,
      ),
    ).toBeCloseTo(0.5);
  });

  it("reads no envelope as unity and holds the ends", () => {
    expect(envelopeGainAt([], 5)).toBe(1);
    const line = [
      { time: 1, value: 0.2 },
      { time: 3, value: 1 },
    ];
    expect(envelopeGainAt(line, 0)).toBe(0.2);
    expect(envelopeGainAt(line, 2)).toBeCloseTo(0.6);
    expect(envelopeGainAt(line, 9)).toBe(1);
  });

  it("breaks at every envelope point and fade corner inside the span", () => {
    const clip = {
      timelineStartSec: 0,
      timelineEndSec: 2,
      fadeInSec: 0.5,
      fadeOutSec: 0.5,
    };
    const times = gainBreakpoints([{ time: 1, value: 1 }], clip, 0, 2);
    expect(times).toContain(0.5);
    expect(times).toContain(1);
    expect(times).toContain(1.5);
    expect(times.every((t) => t > 0 && t < 2)).toBe(true);
  });
});

interface MuteRegion {
  start_s: number;
  end_s: number;
  fade_out_ms: number;
  fade_in_ms: number;
  gain_db: number | null;
}

interface MuteCase {
  name: string;
  clip: { source_start: number; source_end: number };
  regions: MuteRegion[];
  /** Transcript-ignored words: the render adds them to the clip's own regions. */
  ignored?: MuteRegion[];
  samples: [number, number][];
}

const muteFixture = JSON.parse(
  readFileSync(
    `${process.cwd()}/../../tests/fixtures/gain_curve/mute_cases.json`,
    "utf8",
  ),
) as { cases: MuteCase[] };

describe("clip gain", () => {
  const clip = {
    timelineStartSec: 0,
    timelineEndSec: 4,
    fadeInSec: 1,
    fadeOutSec: 0,
  };
  const flat = [{ time: 0, value: 0.5 }];

  it("scales the whole clip, fades included, by its linear gain", () => {
    const boosted = { ...clip, gainLinear: 10 ** (12 / 20) };
    expect(effectiveGainAt(flat, boosted, 2)).toBeCloseTo(0.5 * 10 ** 0.6);
    expect(effectiveGainAt(flat, boosted, 0.5)).toBeCloseTo(0.25 * 10 ** 0.6);
    const lowered = { ...clip, gainLinear: 0.5 };
    expect(effectiveGainAt(flat, lowered, 2)).toBeCloseTo(0.25);
  });

  it("reads an absent gain as unity and keeps the breakpoints", () => {
    expect(effectiveGainAt(flat, clip, 2)).toBeCloseTo(0.5);
    expect(gainBreakpoints(flat, { ...clip, gainLinear: 2 }, 0, 4)).toEqual(
      gainBreakpoints(flat, clip, 0, 4),
    );
  });
});

describe("mute gain", () => {
  it.each(muteFixture.cases)("$name matches what the render produces", (c) => {
    const spans = muteSpansOf([...c.regions, ...(c.ignored ?? [])]);
    for (const [at, expected] of c.samples)
      expect(muteGainAt(spans, at), `${c.name} at ${at}`).toBeCloseTo(
        expected,
        2,
      );
  });
});

interface AutomaticCase {
  name: string;
  clip: { source_start: number; source_end: number };
  regions: {
    start_s: number;
    end_s: number;
    fade_out_ms: number;
    fade_in_ms: number;
  }[];
  samples: [number, number][];
}

const automaticFixture = JSON.parse(
  readFileSync(
    `${process.cwd()}/../../tests/fixtures/gain_curve/automatic_cases.json`,
    "utf8",
  ),
) as { cases: AutomaticCase[] };

describe("off-speaker gain", () => {
  it.each(automaticFixture.cases)(
    "$name matches what the render produces",
    (c) => {
      const spans = automaticSpansOf(c.regions);
      for (const [at, expected] of c.samples)
        expect(automaticGainAt(spans, at), `${c.name} at ${at}`).toBeCloseTo(
          expected,
          2,
        );
    },
  );

  it("rides the clip's other gains and adds breakpoints at its edges", () => {
    const clip = {
      timelineStartSec: 10,
      timelineEndSec: 14,
      fadeInSec: 0,
      fadeOutSec: 0,
      sourceStartSec: 1,
      automaticMute: [{ start: 2, end: 3, fadeOutSec: 0.1, fadeInSec: 0.1 }],
    };
    expect(effectiveGainAt([], clip, 11.5)).toBe(0);
    expect(effectiveGainAt([], clip, 10.5)).toBe(1);
    const times = gainBreakpoints([], clip, 10, 14);
    expect(times).toContain(11);
    expect(times).toContain(11.1);
    expect(times).toContain(11.9);
    expect(times).toContain(12);
  });
});

interface CurveCases {
  x: number[];
  fade_in: Record<"linear" | "equal_power" | "s", number[]>;
  fade_out: Record<"linear" | "equal_power" | "s", number[]>;
}

const curveFixture = JSON.parse(
  readFileSync(
    `${process.cwd()}/../../tests/fixtures/gain_curve/fade_curve_cases.json`,
    "utf8",
  ),
) as CurveCases;
const CURVES = ["linear", "equal_power", "s"] as const;

describe("fade curves (tests/fixtures/gain_curve/fade_curve_cases.json)", () => {
  const length = 10;
  const fade = 2;

  it("names the three curves and the sample positions the preview reads", () => {
    expect(Object.keys(curveFixture.fade_in).sort()).toEqual(
      [...CURVES].sort(),
    );
    expect(Object.keys(curveFixture.fade_out).sort()).toEqual(
      [...CURVES].sort(),
    );
    expect(curveFixture.x).toEqual([0, 0.25, 0.5, 0.75, 1]);
  });

  it.each(CURVES)("plays the %s fade-in at the fixture's samples", (curve) => {
    const clip = {
      timelineStartSec: 0,
      timelineEndSec: length,
      fadeInSec: fade,
      fadeOutSec: 0,
      fadeInCurve: curve,
    };
    curveFixture.x.forEach((x, i) => {
      expect(fadeGainAt(clip, x * fade)).toBeCloseTo(
        curveFixture.fade_in[curve][i]!,
        6,
      );
    });
  });

  it.each(CURVES)(
    "plays the %s fade-out as the mirror, at the fixture's samples",
    (curve) => {
      const clip = {
        timelineStartSec: 0,
        timelineEndSec: length,
        fadeInSec: 0,
        fadeOutSec: fade,
        fadeOutCurve: curve,
      };
      curveFixture.x.forEach((x, i) => {
        expect(fadeGainAt(clip, length - fade + x * fade)).toBeCloseTo(
          curveFixture.fade_out[curve][i]!,
          6,
        );
      });
    },
  );

  it("keeps each edge's own curve when both fades are set, and linear when none is named", () => {
    const clip = {
      timelineStartSec: 0,
      timelineEndSec: length,
      fadeInSec: fade,
      fadeOutSec: fade,
      fadeInCurve: "s" as const,
      fadeOutCurve: "equal_power" as const,
    };
    expect(fadeGainAt(clip, 0.5 * fade)).toBeCloseTo(0.5, 6);
    expect(fadeGainAt(clip, length - fade + 0.25 * fade)).toBeCloseTo(
      0.92388,
      5,
    );
    expect(fadeGainAt({ ...clip, fadeInCurve: undefined }, 0.5)).toBeCloseTo(
      0.25,
      6,
    );
  });

  it("follows a curved ramp with linear segments to within a small error, even for a short fade", () => {
    for (const fadeSec of [2, 0.015]) {
      for (const curve of ["equal_power", "s"] as const) {
        const clip = {
          timelineStartSec: 0,
          timelineEndSec: 10,
          fadeInSec: fadeSec,
          fadeOutSec: 0,
          fadeInCurve: curve,
        };
        const knots = [0, ...gainBreakpoints([], clip, 0, 10), 10].filter(
          (t) => t <= fadeSec + 1e-9,
        );
        let worst = 0;
        for (let i = 1; i < knots.length; i++) {
          const a = knots[i - 1]!;
          const b = knots[i]!;
          const ga = fadeGainAt(clip, a);
          const gb = fadeGainAt(clip, b);
          for (const f of [0.25, 0.5, 0.75]) {
            const t = a + (b - a) * f;
            worst = Math.max(
              worst,
              Math.abs(ga + (gb - ga) * f - fadeGainAt(clip, t)),
            );
          }
        }
        expect(worst).toBeLessThan(0.01);
      }
    }
  });

  it("keeps the line crossing breakpoint for linear fades only", () => {
    const clip = {
      timelineStartSec: 0,
      timelineEndSec: 1,
      fadeInSec: 0.4,
      fadeOutSec: 0.4,
    };
    const crossing = (fadeInCurve?: "s") =>
      gainBreakpoints([], { ...clip, fadeInCurve }, 0, 1).filter(
        (t) => Math.abs(t - 0.5) < 1e-9,
      );
    expect(crossing()).toHaveLength(1);
    expect(crossing("s")).toHaveLength(0);
  });
});

describe("a drifting clip's mutes sit at its rate (#5589)", () => {
  const scale = 1 + 1000e-6;
  const clip = {
    timelineStartSec: 100,
    timelineEndSec: 100 + 30 * scale,
    fadeInSec: 0,
    fadeOutSec: 0,
    sourceStartSec: 10,
    timeScale: scale,
    // Source seconds 20 to 22, with 0.5 s ramps on the source clock.
    mute: muteSpansOf([
      { start_s: 20, end_s: 22, fade_out_ms: 500, fade_in_ms: 500 },
    ]),
  };
  const at = (sourceSec: number) => 100 + (sourceSec - 10) * scale;

  it("mutes the source span where the clip plays it", () => {
    expect(effectiveGainAt([], clip, at(19.99))).toBe(1);
    expect(effectiveGainAt([], clip, at(20.25))).toBeCloseTo(0.5, 9);
    expect(effectiveGainAt([], clip, at(21))).toBe(0);
    expect(effectiveGainAt([], clip, at(22.01))).toBe(1);
  });

  it("breaks the gain line at the mapped edges", () => {
    const times = gainBreakpoints([], clip, 100, clip.timelineEndSec);
    for (const edge of [20, 20.5, 21.5, 22])
      expect(times.some((t) => Math.abs(t - at(edge)) < 1e-9)).toBe(true);
  });
});
