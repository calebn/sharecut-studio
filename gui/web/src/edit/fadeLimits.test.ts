import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { clipRow } from "../test/fixtures";
import { SRC_ROOT } from "../test/sourceFiles";
import {
  clampClipFades,
  clampFadeMs,
  edgeFadeMaxMs,
  joinLengthMaxMs,
  maxFadeMs,
  playedFadesMs,
} from "./fadeLimits";

describe("maxFadeMs", () => {
  it("floors the clip length to whole ms and never goes negative", () => {
    expect(maxFadeMs(0.0259)).toBe(25);
    expect(maxFadeMs(-1)).toBe(0);
    expect(edgeFadeMaxMs(-1, 0)).toBe(0);
  });

  it("is the clip length, so a 400 ms dialogue fade fits a 2 s clip", () => {
    expect(maxFadeMs(2)).toBe(2000);
    expect(clampFadeMs(400, maxFadeMs(2))).toBe(400);
  });
});

describe("clampFadeMs", () => {
  it("rounds and clamps into [0, max]", () => {
    expect(clampFadeMs(500.4, 40)).toBe(40);
    expect(clampFadeMs(-5, 40)).toBe(0);
    expect(clampFadeMs(12.6, 40)).toBe(13);
  });
});

describe("edgeFadeMaxMs", () => {
  it("leaves room for the other edge's fade", () => {
    expect(edgeFadeMaxMs(2, 1500)).toBe(500);
    expect(edgeFadeMaxMs(0.06, 40)).toBe(20);
    expect(edgeFadeMaxMs(2, 0)).toBe(2000);
    expect(edgeFadeMaxMs(1, 5000)).toBe(0);
  });
});

describe("joinLengthMaxMs", () => {
  it("is the min of the left's remaining room and the right clip's length", () => {
    expect(
      joinLengthMaxMs({ durationSec: 2, fadeInMs: 500 }, { durationSec: 3 }),
    ).toBe(1500);
  });

  it("goes past 500 ms when both clips have room", () => {
    expect(
      joinLengthMaxMs({ durationSec: 2, fadeInMs: 0 }, { durationSec: 2 }),
    ).toBe(2000);
  });

  it("the left clip's fade-in eats into the room its fade-out can take", () => {
    expect(
      joinLengthMaxMs({ durationSec: 0.06, fadeInMs: 40 }, { durationSec: 2 }),
    ).toBe(20);
  });

  it("never goes negative", () => {
    expect(
      joinLengthMaxMs({ durationSec: 0.01, fadeInMs: 50 }, { durationSec: 2 }),
    ).toBe(0);
  });
});

type JoinLengthCase = {
  name: string;
  left_duration_sec: number;
  left_fade_in_ms: number;
  right_duration_sec: number;
  max_ms: number;
};

const JOIN_LENGTH_CASES: JoinLengthCase[] = JSON.parse(
  readFileSync(
    join(SRC_ROOT, "../../../contracts/join-length-limits.json"),
    "utf-8",
  ),
).cases;

describe("joinLengthMaxMs matches set_clip_join (contracts/join-length-limits.json)", () => {
  it.each(JOIN_LENGTH_CASES.map((c) => [c.name, c] as const))(
    "%s",
    (_name, c) => {
      expect(
        joinLengthMaxMs(
          { durationSec: c.left_duration_sec, fadeInMs: c.left_fade_in_ms },
          { durationSec: c.right_duration_sec },
        ),
      ).toBe(c.max_ms);
    },
  );
});

describe("clampClipFades", () => {
  it("clamps fade-in first, then fade-out to what is left, like set_clip_fade", () => {
    expect(clampClipFades(5000, 5000, 2)).toEqual({ inMs: 2000, outMs: 0 });
    expect(clampClipFades(1500, 1500, 2)).toEqual({ inMs: 1500, outMs: 500 });
    expect(clampClipFades(40, 40, 0.06)).toEqual({ inMs: 40, outMs: 20 });
    expect(clampClipFades(400, 0, 2)).toEqual({ inMs: 400, outMs: 0 });
  });
});

describe("playedFadesMs", () => {
  it("is the stored pair, or what a clip that became too short leaves of it", () => {
    const clip = { source_start: 5, source_end: 15, fade_in_ms: 700 };
    expect(playedFadesMs(clipRow({ ...clip, fade_out_ms: 9000 }))).toEqual({
      inMs: 700,
      outMs: 9000,
    });
    expect(playedFadesMs(clipRow({ ...clip, fade_out_ms: 9500 }))).toEqual({
      inMs: 700,
      outMs: 9300,
    });
  });
});
