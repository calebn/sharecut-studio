import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import type { Chapter } from "../../stages/deliver/deliverLogic";
import { at } from "../../test/at";
import { chapterEditRefusal } from "../../utils/chapterRules";
import {
  type ChapterOp,
  chapterOps,
  clipOps,
  clipsOf,
  clipWordsOf,
  deliverFacts,
  deliverPeakFacts,
  editHeadOf,
  fixRoute,
  sameClips,
} from "./deliverModel";

const coldOpen = { id: "ch-0", at: 0, title: "Cold open" };
const oldMill = { id: "ch-1", at: 312.4, title: "The old mill" };
const chapters = [coldOpen, oldMill];

const lineA = {
  id: "s1",
  title: "A line",
  start: 10,
  end: 40,
  score: 0.8,
  approved: false,
};
const lineB = {
  id: "s2",
  title: "Untitled clip",
  start: 50,
  end: 70,
  score: 0.5,
  approved: true,
};
const clips = [lineA, lineB];

describe("clipsOf", () => {
  it("trims a suggested title and names an empty one", () => {
    const view = (id: string, title: string | null) => ({
      id,
      track_id: "t1",
      start: 10,
      end: 40,
      score: 0.8,
      title_suggestion: title,
      approved: false,
      review_required: false,
    });
    expect(
      clipsOf([view("s1", "  A line  "), view("s2", null)]).map((c) => c.title),
    ).toEqual(["A line", "Untitled clip"]);
  });
});

describe("chapterOps", () => {
  it("is empty when nothing changed", () => {
    expect(chapterOps(chapters, [...chapters])).toEqual([]);
  });

  it("deletes a removed chapter by its time and title", () => {
    expect(chapterOps(chapters, [coldOpen])).toEqual([
      { kind: "delete", at: 312.4, title: "The old mill" },
    ]);
  });

  it("adds a chapter the project does not hold", () => {
    expect(
      chapterOps(chapters, [
        ...chapters,
        { id: "new-0", at: 900, title: "Mail" },
      ]),
    ).toEqual([{ kind: "add", at: 900, title: "Mail" }]);
  });

  it("updates a retimed or retitled chapter from its old time and title", () => {
    expect(
      chapterOps(chapters, [
        coldOpen,
        { id: "ch-1", at: 320, title: "The mill" },
      ]),
    ).toEqual([
      {
        kind: "update",
        from: { at: 312.4, title: "The old mill" },
        at: 320,
        title: "The mill",
      },
    ]);
  });

  it("deletes before it adds", () => {
    expect(
      chapterOps(chapters, [
        coldOpen,
        { id: "new-0", at: 312.4, title: "Replaced" },
      ]).map((op) => op.kind),
    ).toEqual(["delete", "add"]);
  });

  it("sends deletes, then updates, then adds", () => {
    expect(
      chapterOps(chapters, [
        { id: "new-0", at: 0.4, title: "Hello" },
        { id: "ch-1", at: 400, title: "The old mill" },
      ]).map((op) => op.kind),
    ).toEqual(["delete", "update", "add"]);
  });

  it("updates a chapter out of a second before an add takes it", () => {
    expect(
      chapterOps(chapters, [
        { ...coldOpen, at: 30 },
        { id: "new-0", at: 0, title: "Chapter 3" },
        oldMill,
      ]),
    ).toEqual([
      {
        kind: "update",
        from: { at: coldOpen.at, title: coldOpen.title },
        at: 30,
        title: coldOpen.title,
      },
      { kind: "add", at: 0, title: "Chapter 3" },
    ]);
  });

  function replay(base: readonly Chapter[], ops: readonly ChapterOp[]) {
    let list = base.map((c) => ({ ...c }));
    for (const op of ops) {
      if (op.kind === "delete") {
        list = list.filter((c) => c.at !== op.at || c.title !== op.title);
        continue;
      }
      const old =
        op.kind === "update"
          ? list.find((c) => c.at === op.from.at && c.title === op.from.title)
          : undefined;
      const refusal = chapterEditRefusal(list, {
        ...(old ? { id: old.id } : {}),
        at: op.at,
        title: op.title,
      });
      if (refusal) return { refused: refusal.message, list };
      if (old) Object.assign(old, { at: op.at, title: op.title });
      else list.push({ id: `new-${list.length}`, at: op.at, title: op.title });
    }
    return { refused: null, list };
  }
  const shape = (list: readonly Chapter[]) =>
    list
      .map((c) => [c.at, c.title])
      .sort((x, y) => Number(x[0]) - Number(y[0]));

  const a = { id: "ch-0", at: 10, title: "A" };
  const b = { id: "ch-1", at: 20, title: "B" };
  const c = { id: "ch-2", at: 30, title: "C" };

  it("moves a chapter out of a second before another moves in, whatever the list order", () => {
    const next = [
      { ...a, at: 20.4 },
      { ...b, at: 30.2 },
      { ...c, at: 40 },
    ];
    const ops = chapterOps([a, b, c], next);
    expect(ops.map((op) => op.kind === "update" && op.title)).toEqual([
      "C",
      "B",
      "A",
    ]);
    const { refused, list } = replay([a, b, c], ops);
    expect(refused).toBeNull();
    expect(shape(list)).toEqual(shape(next));
  });

  it("swaps two chapters' seconds by parking one at a free second", () => {
    const next = [
      { ...a, at: 20 },
      { ...b, at: 10 },
    ];
    const ops = chapterOps([a, b], next);
    expect(ops).toEqual([
      { kind: "update", from: { at: 10, title: "A" }, at: 0, title: "A" },
      { kind: "update", from: { at: 20, title: "B" }, at: 10, title: "B" },
      { kind: "update", from: { at: 0, title: "A" }, at: 20, title: "A" },
    ]);
    const { refused, list } = replay([a, b], ops);
    expect(refused).toBeNull();
    expect(shape(list)).toEqual([
      [10, "B"],
      [20, "A"],
    ]);
  });

  it("parks at a second no chapter holds or moves to", () => {
    const zero = { id: "ch-3", at: 0.2, title: "Zero" };
    const one = { id: "ch-4", at: 1.4, title: "One" };
    const base = [zero, one, a, b];
    const next = [
      zero,
      one,
      { ...a, at: 20.5, title: "A2" },
      { ...b, at: 10.5 },
    ];
    const ops = chapterOps(base, next);
    expect(ops[0]).toEqual({
      kind: "update",
      from: { at: 10, title: "A" },
      at: 2,
      title: "A",
    });
    const { refused, list } = replay(base, ops);
    expect(refused).toBeNull();
    expect(shape(list)).toEqual(shape(next));
  });

  it("rotates three chapters through their seconds", () => {
    const next = [
      { ...a, at: 20 },
      { ...b, at: 30 },
      { ...c, at: 10 },
    ];
    const ops = chapterOps([a, b, c], next);
    const { refused, list } = replay([a, b, c], ops);
    expect(refused).toBeNull();
    expect(shape(list)).toEqual([
      [10, "C"],
      [20, "A"],
      [30, "B"],
    ]);
    expect(ops).toHaveLength(4);
  });

  it("sends a move into a second a chapter keeps, so the server refuses it", () => {
    const ops = chapterOps([a, b], [{ ...a, at: 20.3 }, b]);
    expect(ops).toEqual([
      { kind: "update", from: { at: 10, title: "A" }, at: 20.3, title: "A" },
    ]);
    expect(replay([a, b], ops).refused).toBe("B already starts at 0:20");
  });
});

describe("clipOps", () => {
  it("sends a retitle and an approval as one details op", () => {
    const next = [{ ...lineA, title: " New ", approved: true }, lineB];
    expect(clipOps(clips, next)).toEqual([
      { kind: "details", id: "s1", title: "New", approved: true },
    ]);
  });

  it("sends only the field that changed, and unapproves", () => {
    expect(clipOps(clips, [{ ...lineA, title: "New" }, lineB])).toEqual([
      { kind: "details", id: "s1", title: "New" },
    ]);
    expect(clipOps(clips, [lineA, { ...lineB, approved: false }])).toEqual([
      { kind: "details", id: "s2", approved: false },
    ]);
  });

  it("clears a title that was emptied, and ignores one the project already shows as untitled", () => {
    expect(clipOps(clips, [{ ...lineA, title: "  " }, lineB])).toEqual([
      { kind: "details", id: "s1", title: "" },
    ]);
    expect(clipOps(clips, [lineA, { ...lineB, title: "" }])).toEqual([]);
  });

  it("sends nothing for a title only padded with spaces", () => {
    expect(clipOps(clips, [{ ...lineA, title: "A line " }, lineB])).toEqual([]);
  });

  it("trims and deletes", () => {
    expect(clipOps(clips, [{ ...lineA, start: 12, end: 38 }])).toEqual([
      { kind: "trim", id: "s1", start: 12, end: 38 },
      { kind: "delete", id: "s2" },
    ]);
  });
});

describe("deliverFacts", () => {
  it("states what the project knows", () => {
    expect(
      deliverFacts({
        pendingReviewCount: 2,
        appliedEditCount: 5,
        comments: [
          { resolved: true },
          { resolved: false },
          { resolved: false },
        ],
        unsureWordsLeft: 4,
        mixUpToDate: false,
        chapterCount: 3,
        removedSeconds: 61.5,
      }),
    ).toEqual({
      suggestions: { decided: 5, total: 7 },
      comments: { resolved: 1, total: 3 },
      unsureWordsLeft: 4,
      mixUpToDate: false,
      chapters: 3,
      editsSaved: 61.5,
    });
  });
});

describe("deliverFacts transcript state", () => {
  const base = {
    pendingReviewCount: 0,
    appliedEditCount: 0,
    comments: [],
    unsureWordsLeft: 0,
    mixUpToDate: true,
    chapterCount: 0,
    removedSeconds: 0,
  };

  it("carries a transcript that is out of date", () => {
    expect(
      deliverFacts({ ...base, transcriptOutOfDate: true }).transcriptOutOfDate,
    ).toBe(true);
    expect(deliverFacts(base)).not.toHaveProperty("transcriptOutOfDate");
  });

  it("carries true peak measurements and limits only when defined", () => {
    expect(deliverFacts(base)).not.toHaveProperty("truePeak");
    expect(deliverFacts(base)).not.toHaveProperty("truePeakLimit");
    expect(deliverFacts(base)).not.toHaveProperty("truePeakTooLoud");
    expect(
      deliverFacts({
        ...base,
        truePeak: 0,
        truePeakLimit: -2,
        truePeakTooLoud: false,
      }),
    ).toMatchObject({
      truePeak: 0,
      truePeakLimit: -2,
      truePeakTooLoud: false,
    });
  });
});

describe("fixRoute", () => {
  it.each([
    ["edit", "mix", { kind: "refreshMix" }],
    [
      "review",
      "suggestions",
      { kind: "stage", stage: "review", section: "queue" },
    ],
    [
      "review",
      "comments",
      { kind: "stage", stage: "review", section: "queue", comment: true },
    ],
    [
      "review",
      "unsure-words",
      { kind: "stage", stage: "review", section: "queue" },
    ],
    ["edit", "peaks", { kind: "stage", stage: "edit" }],
    [
      "edit",
      "auto-edits",
      { kind: "stage", stage: "edit", inspectRestore: true },
    ],
  ] as const)("%s %s", (stage, target, route) => {
    expect(fixRoute(stage, target)).toEqual(route);
  });
});

describe("editHeadOf", () => {
  const cut = { id: "e1", operation: "cut" };
  const preview = { id: "p1", operation: "render_preview" };
  it("is the head when it is an edit", () => {
    expect(editHeadOf({ head_id: "e1", groups: [cut] })).toBe("e1");
  });
  it("skips mix rebuild entries", () => {
    expect(editHeadOf({ head_id: "p1", groups: [cut, preview] })).toBe("e1");
    expect(
      editHeadOf({
        head_id: "p1",
        groups: [{ before_id: "b", after_id: "a", operation: "cut" }, preview],
      }),
    ).toBe("a");
  });
  it("counts the state before a mix rebuild as the edit head", () => {
    expect(
      editHeadOf({
        head_id: "p2",
        groups: [
          { before_id: "p1", after_id: "p2", operation: "render_preview" },
        ],
      }),
    ).toBe("p1");
  });
  it("stops at the head, so an undone edit is not counted", () => {
    expect(
      editHeadOf({
        head_id: "e1",
        groups: [cut, { id: "e2", operation: "cut" }],
      }),
    ).toBe("e1");
  });
  it("falls back to the head with no groups", () => {
    expect(editHeadOf({ head_id: "root", groups: [] })).toBe("root");
  });
  it("does not know the edit head of a history shown without groups", () => {
    expect(editHeadOf({ head_id: "p1", groups: [] })).toBeUndefined();
  });

  type FixtureEntry = {
    id: string;
    label: string;
    operation: string | null;
  };
  function groupsOf(entries: FixtureEntry[]) {
    const groups: {
      id?: string;
      before_id?: string;
      after_id?: string;
      operation: string | null;
    }[] = [];
    for (let i = 0; i < entries.length; i += 1) {
      const entry = at(entries, i);
      const next = entries[i + 1];
      if (
        next &&
        entry.label.startsWith("before ") &&
        next.label.startsWith("after ")
      ) {
        groups.push({
          before_id: entry.id,
          after_id: next.id,
          operation: next.operation,
        });
        i += 1;
      } else {
        groups.push({ id: entry.id, operation: entry.operation });
      }
    }
    return groups;
  }
  const fixture = JSON.parse(
    readFileSync(
      `${process.cwd()}/../../tests/fixtures/edit_head/cases.json`,
      "utf8",
    ),
  ) as {
    cases: {
      name: string;
      entries: FixtureEntry[];
      cursor: number;
      expected: string;
    }[];
  };
  it.each(fixture.cases)("agrees with the server on $name", (c) => {
    const head = c.entries[c.cursor]?.id ?? "root";
    expect(editHeadOf({ head_id: head, groups: groupsOf(c.entries) })).toBe(
      c.expected,
    );
  });
});

describe("sameClips", () => {
  it("is true for the same clips, whatever else changed", () => {
    expect(sameClips([lineA, lineB], [lineA, lineB])).toBe(true);
    expect(sameClips([lineA], [{ ...lineA, score: 0.1 }])).toBe(true);
  });

  it("reads an empty title as the untitled clip", () => {
    expect(sameClips([lineB], [{ ...lineB, title: "  " }])).toBe(true);
    expect(sameClips([lineA], [{ ...lineA, title: " A line " }])).toBe(true);
  });

  it("is false when a bound, an id, a title, an approval or the count differs", () => {
    expect(sameClips([lineA], [{ ...lineA, start: 11 }])).toBe(false);
    expect(sameClips([lineA], [{ ...lineA, end: 41 }])).toBe(false);
    expect(sameClips([lineA], [{ ...lineA, id: "other" }])).toBe(false);
    expect(sameClips([lineA], [{ ...lineA, title: "Renamed" }])).toBe(false);
    expect(sameClips([lineA], [{ ...lineA, approved: true }])).toBe(false);
    expect(sameClips([lineA, lineB], [lineA])).toBe(false);
    expect(sameClips([lineA], [lineA, lineB])).toBe(false);
  });
});

describe("clipWordsOf", () => {
  const utterance = (words: object[]) =>
    [
      { track_id: "t", speaker: "A", start: 0, end: 9, text: "", words },
    ] as unknown as Parameters<typeof clipWordsOf>[0];
  const w = (text: string, extra: object = {}) => ({
    text,
    start: 1,
    end: 2,
    timeline_start: 11,
    timeline_end: 12,
    ...extra,
  });

  it("takes timeline-clock times, not source times", () => {
    expect(clipWordsOf(utterance([w("hi")]))).toEqual([
      { text: "hi", start: 11, end: 12 },
    ]);
  });

  it("leaves out cut, suppressed and ignored words", () => {
    expect(
      clipWordsOf(
        utterance([
          w("cut", { timeline_start: null, timeline_end: null }),
          w("gone", { suppressed: true }),
          w("muted", { ignored: true }),
          w("bad", { mappable: false }),
          w("backwards", { timeline_start: 12, timeline_end: 11 }),
          w("never", { timeline_end: Number.NaN }),
          w("forever", { timeline_end: Number.POSITIVE_INFINITY }),
          w("kept"),
        ]),
      ),
    ).toEqual([{ text: "kept", start: 11, end: 12 }]);
  });

  it("is undefined with no words", () => {
    expect(clipWordsOf(undefined)).toBeUndefined();
    expect(clipWordsOf(utterance([]))).toBeUndefined();
  });

  it("reads an utterance that carries no words field as empty", () => {
    const bare = [
      { track_id: "t", speaker: "A", start: 0, end: 9, text: "" },
    ] as unknown as Parameters<typeof clipWordsOf>[0];
    expect(clipWordsOf(bare)).toBeUndefined();
  });
});

describe("editHeadOf", () => {
  it("ignores render_preview and set_deliver_skip groups when computing the export head", () => {
    expect(
      editHeadOf({
        head_id: "e3",
        groups: [
          {
            operation: "initial",
            id: "e0",
          },
          {
            operation: "trim_clip",
            id: "e1",
          },
          {
            operation: "render_preview",
            id: "e2",
          },
          {
            operation: "set_deliver_skip",
            id: "e3",
          },
        ],
      }),
    ).toBe("e1");
  });
});

describe("deliverPeakFacts", () => {
  it("re-evaluates too_loud against changed configured master.true_peak_db", () => {
    // Relaxing limit from -2.0 to -1.0 after a -1.5 export clears too_loud.
    expect(
      deliverPeakFacts(-1.0, {
        target_true_peak_db: -2.0,
        qc_true_peak_tolerance_db: 0.1,
        measured_true_peak_db: -1.5,
        too_loud: true,
      }),
    ).toEqual({
      truePeak: -1.5,
      truePeakLimit: -1.0,
      truePeakTooLoud: false,
    });

    // Tightening limit from -1.0 to -2.0 after a -1.2 export flags too_loud.
    expect(
      deliverPeakFacts(-2.0, {
        target_true_peak_db: -1.0,
        qc_true_peak_tolerance_db: 0.1,
        measured_true_peak_db: -1.2,
        too_loud: false,
      }),
    ).toEqual({
      truePeak: -1.2,
      truePeakLimit: -2.0,
      truePeakTooLoud: true,
    });

    // Matching limit preserves server QC tolerance decision.
    expect(
      deliverPeakFacts(-1.5, {
        target_true_peak_db: -1.5,
        qc_true_peak_tolerance_db: 0.1,
        measured_true_peak_db: -1.45,
        too_loud: false,
      }),
    ).toEqual({
      truePeak: -1.45,
      truePeakLimit: -1.5,
      truePeakTooLoud: false,
    });
  });
});
