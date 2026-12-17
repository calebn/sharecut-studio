import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { formatClock } from "../system/seconds";
import {
  chapterClock,
  chapterEditRefusal,
  chapterInSecond,
  chapterName,
  chapterSecond,
  chapterTitle,
  nextChapterTitle,
  retimeBlocker,
  snapChapterGrid,
  snapChapterTime,
  timedChapters,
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
    expect(chapterClock(Number(c.at))).toBe(c.clock);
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

type RuleCase = {
  name: string;
  id: string | null;
  at: number;
  title: string;
  refused: { code: string; message: string } | null;
};

const RULES = JSON.parse(
  readFileSync(
    `${process.cwd()}/../../tests/fixtures/feed/chapter_rules.json`,
    "utf8",
  ),
) as {
  trimmedRanges: [number, number][];
  chapters: { id: string; at: number; title: string }[];
  cases: RuleCase[];
};

describe("chapterEditRefusal", () => {
  it("has cases to check", () => {
    expect(RULES.cases.length).toBeGreaterThanOrEqual(17);
  });

  it.each(RULES.cases)("$name", (c) => {
    const refusal = chapterEditRefusal(RULES.chapters, {
      ...(c.id === null ? {} : { id: c.id }),
      at: c.at,
      title: c.title,
    });
    expect(
      refusal ? { code: refusal.code, message: refusal.message } : null,
    ).toEqual(c.refused);
  });

  it("names the chapter that holds the second", () => {
    expect(
      chapterEditRefusal(RULES.chapters, { at: 312.5, title: "New" })?.holder
        ?.id,
    ).toBe("b");
    expect(
      chapterEditRefusal(RULES.chapters, { at: 10, title: "" })?.holder,
    ).toBeNull();
  });
});

describe("timedChapters", () => {
  it("keys a project's markers by list index", () => {
    expect(
      timedChapters([
        { time: 1, title: "Intro" },
        { time: 9.5, title: "" },
      ]),
    ).toEqual([
      { id: "0", at: 1, title: "Intro" },
      { id: "1", at: 9.5, title: "" },
    ]);
  });
});

describe("nextChapterTitle", () => {
  it("counts from the number of chapters plus one", () => {
    expect(nextChapterTitle([])).toBe("Chapter 1");
    expect(nextChapterTitle([{ title: "Intro" }])).toBe("Chapter 2");
  });

  it("skips a Chapter N another chapter already has", () => {
    expect(nextChapterTitle([{ title: "Intro" }, { title: "Chapter 2" }])).toBe(
      "Chapter 3",
    );
  });

  it("reserves positional placeholder slots for untitled chapters", () => {
    expect(nextChapterTitle([{ title: "Opening" }, { title: "" }])).toBe(
      "Chapter 4",
    );
    expect(nextChapterTitle([{ title: "\u200b" }])).toBe("Chapter 3");
  });

  it("normalizes leading, trailing, and invisible edge characters when checking taken titles", () => {
    expect(
      nextChapterTitle([{ title: "Intro" }, { title: " Chapter 3 " }]),
    ).toBe("Chapter 4");
    expect(
      nextChapterTitle([{ title: "Intro" }, { title: "\u200bChapter 3" }]),
    ).toBe("Chapter 4");
  });
});

describe("chapterTitle", () => {
  it.each([
    ["\ufeff", ""],
    ["\u001c\u001d\u001e\u001f", ""],
    ["\u0085", ""],
    [" \u00a0\u3000\u2028\t\n", ""],
    ["\ufeffIntro\u0085", "Intro"],
    ["\u001fA \u0085 B\ufeff", "A \u0085 B"],
    ["Intro", "Intro"],
  ])("trims %j to %j at both ends only", (text, bare) => {
    expect(chapterTitle(text)).toBe(bare);
  });

  it("matches what the server calls blank for every code point it trims", () => {
    const expected: number[] = [];
    for (const [lo, hi] of RULES.trimmedRanges) {
      for (let p = lo; p <= hi; p++) expected.push(p);
    }
    const trimmed: number[] = [];
    for (let p = 0; p <= 0x10ffff; p++) {
      if (p >= 0xd800 && p <= 0xdfff) continue;
      const ch = String.fromCodePoint(p);
      if (chapterTitle(`${ch}x${ch}`) === "x") {
        trimmed.push(p);
      }
    }
    expect(trimmed).toEqual(expected);
    for (const p of expected) {
      expect(chapterTitle(String.fromCodePoint(p))).toBe("");
    }
    expect(chapterTitle("\u200b \u2060\u00ad")).toBe("");
    // Interior ZWJ/ZWNJ and trailing variation selectors are preserved.
    expect(chapterTitle("\u{1f468}\u200d\u{1f469}\u200d\u{1f467}")).toBe(
      "\u{1f468}\u200d\u{1f469}\u200d\u{1f467}",
    );
    expect(
      chapterTitle("\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"),
    ).toBe("\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645");
    expect(chapterTitle("\u2764\ufe0f")).toBe("\u2764\ufe0f");
  });
});

describe("snapChapterTime", () => {
  const chapters = [
    { id: "0", at: 2, title: "Intro" },
    { id: "1", at: 5.4, title: "Topic" },
    { id: "2", at: 6.1, title: "Break" },
  ];

  it("keeps free 0.1 s grid steps inside [0, duration]", () => {
    expect(snapChapterTime(chapters, "0", 3.34, 40)).toBe(3.3);
    expect(snapChapterTime(chapters, "0", 40.06, 40.06)).toBe(40);
    expect(snapChapterTime(chapters, "0", -1.2, 40)).toBe(0);
  });

  it("skips a single held second toward the closer side", () => {
    const single = [
      { id: "0", at: 2, title: "Intro" },
      { id: "1", at: 5.4, title: "Topic" },
    ];
    expect(snapChapterTime(single, "0", 5.2, 40)).toBe(4.9);
    expect(snapChapterTime(single, "0", 5.4, 40)).toBe(4.9);
    expect(snapChapterTime(single, "0", 5.5, 40)).toBe(6);
  });

  it("skips consecutive held seconds across boundaries", () => {
    expect(snapChapterTime(chapters, "0", 5.8, 40)).toBe(4.9);
    expect(snapChapterTime(chapters, "0", 6, 40)).toBe(7);
  });

  it("skips forward when second 0 is held and backward at episode end", () => {
    const edge = [
      { id: "0", at: 0.4, title: "Start" },
      { id: "1", at: 2, title: "Intro" },
      { id: "2", at: 5.3, title: "End" },
    ];
    expect(snapChapterTime(edge, "1", 0.3, 5.9)).toBe(1);
    expect(snapChapterTime(edge, "1", -2, 5.9)).toBe(1);
    expect(snapChapterTime(edge, "1", 5.8, 5.9)).toBe(4.9);
  });

  it("allows moving within a second shared with a legacy chapter and preserves own time when every in-bounds second is held", () => {
    const legacy = [
      { id: "0", at: 1.1, title: "One" },
      { id: "1", at: 1.8, title: "Two" },
    ];
    expect(snapChapterTime(legacy, "0", 1.4, 10)).toBe(1.4);
    const full = [
      { id: "0", at: 0.2, title: "A" },
      { id: "1", at: 1.4, title: "B" },
    ];
    expect(snapChapterTime(full, "1", 0.3, 1.9)).toBe(1);
    const crowded = [
      { id: "0", at: 0.2, title: "A" },
      { id: "1", at: 0.96, title: "B" },
    ];
    expect(snapChapterTime(crowded, "1", 0.3, 0.98)).toBe(0.96);
    expect(snapChapterTime(crowded, "1", 0.96, 0.98)).toBe(0.96);
    const outOfRange = [
      { id: "0", at: 0.2, title: "A" },
      { id: "1", at: 2, title: "B" },
    ];
    expect(snapChapterTime(outOfRange, "1", 0.3, 0.9)).toBe(2);
  });

  it("caps infinite or oversized bounds at MAX_CHAPTER_SEC and handles NaN and +/-Infinity targets", () => {
    const pair = [
      { id: "0", at: 0.2, title: "A" },
      { id: "1", at: 2, title: "B" },
    ];
    expect(snapChapterTime(pair, "1", 5, Number.POSITIVE_INFINITY)).toBe(5);
    expect(snapChapterTime(pair, "1", Number.POSITIVE_INFINITY, 40)).toBe(40);
    expect(snapChapterTime(pair, "1", Number.NEGATIVE_INFINITY, 40)).toBe(1);
    expect(snapChapterTime(pair, "1", Number.NaN, 40)).toBe(2);
    expect(snapChapterTime(pair, "1", 5, Number.NaN)).toBe(2);
    const maxEdge = [
      { id: "0", at: 2, title: "A" },
      { id: "1", at: 1e12, title: "B" },
    ];
    expect(snapChapterTime(maxEdge, "0", 1.5e12, 2e12)).toBe(999999999999.9);
  });
});

describe("snapChapterGrid", () => {
  it("snaps arbitrary times to the 0.1 s grid inside [0, duration]", () => {
    expect(snapChapterGrid(12.345, 40)).toBe(12.3);
    expect(snapChapterGrid(-2, 40)).toBe(0);
    expect(snapChapterGrid(45, 40)).toBe(40);
  });
});
