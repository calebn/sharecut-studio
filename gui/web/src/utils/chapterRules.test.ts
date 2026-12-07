import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { formatClock } from "../system/seconds";
import {
  chapterInSecond,
  chapterName,
  chapterSecond,
  retimeBlocker,
} from "./chapterRules";

type Case = { at: number | string; second: number; clock: string };

const VECTORS = JSON.parse(
  readFileSync(
    `${process.cwd()}/../../tests/fixtures/feed/chapter_seconds.json`,
    "utf8",
  ),
) as { cases: Case[] };

describe("chapterSecond", () => {
  it("has cases to check", () => {
    expect(VECTORS.cases.length).toBeGreaterThanOrEqual(11);
  });

  it.each(VECTORS.cases)("puts $at at second $second, $clock", (c) => {
    expect(chapterSecond(Number(c.at))).toBe(c.second);
    expect(formatClock(Number(c.at), true)).toBe(c.clock);
  });
});

const ROWS = [
  { id: "a", at: 12.3, title: "Intro" },
  { id: "b", at: 40, title: "Topic" },
];

describe("chapterInSecond", () => {
  it("finds the chapter that prints at the same second", () => {
    expect(chapterInSecond(ROWS, 12.9)?.id).toBe("a");
    expect(chapterInSecond(ROWS, 13)).toBeUndefined();
  });

  it("puts a time that is not a number at the start", () => {
    expect(chapterSecond(Number.POSITIVE_INFINITY)).toBe(0);
    expect(chapterSecond(Number.NEGATIVE_INFINITY)).toBe(0);
    expect(
      chapterInSecond([{ id: "a", at: 0.2, title: "Intro" }], Number.NaN)?.id,
    ).toBe("a");
  });

  it("ignores the chapter left out", () => {
    expect(chapterInSecond(ROWS, 12.1, "a")).toBeUndefined();
  });
});

describe("retimeBlocker", () => {
  const legacy = [
    { id: "x", at: 12.1, title: "One" },
    { id: "y", at: 12.6, title: "Two" },
    { id: "z", at: 30, title: "Three" },
  ];

  it("allows a move inside a second two legacy chapters share", () => {
    expect(retimeBlocker(legacy, "x", 12.4)).toBeUndefined();
  });

  it("blocks a move into another chapter's second", () => {
    expect(retimeBlocker(legacy, "z", 12.8)?.id).toBe("x");
  });

  it("blocks a time that is not a number when another chapter starts at 0", () => {
    expect(
      retimeBlocker(
        [...legacy, { id: "s", at: 0, title: "Start" }],
        "z",
        Number.NaN,
      )?.id,
    ).toBe("s");
  });

  it("allows a move to a free second", () => {
    expect(retimeBlocker(legacy, "z", 20)).toBeUndefined();
  });
});

describe("chapterName", () => {
  it("names a chapter by its trimmed title", () => {
    expect(chapterName({ title: "  Intro " })).toBe("Intro");
  });

  it("calls a blank title A chapter", () => {
    expect(chapterName({ title: "  " })).toBe("A chapter");
  });
});
