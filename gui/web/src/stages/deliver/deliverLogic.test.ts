import { describe, expect, it } from "vitest";
import { first } from "../../test/at";
import {
  CHAPTERS,
  CLEAR_FACTS,
  CLIPS,
  DONE,
  OPEN_FACTS,
  REQUEST,
  SETTINGS,
} from "./deliverFixture";
import {
  addChapterAt,
  approveClip,
  clampPart,
  clipStrength,
  coversRequest,
  currentExportState,
  estimateBytes,
  exportBlocker,
  exportRequest,
  formatClock,
  itemNames,
  partSeconds,
  planRange,
  readinessRows,
  readinessSummary,
  removeChapter,
  removeClip,
  restoreChapter,
  restoreClip,
  retimeChapter,
  retitleChapter,
  reviewHandoff,
  sentenceStarts,
  snapToSentenceStart,
  staleCauses,
  staleTitle,
  trimClip,
  unapproveClip,
  validSelection,
} from "./deliverLogic";

describe("readiness", () => {
  it.each(["pending", "failed"] as const)(
    "keeps %s word detail actionable without an invented count",
    (unsureWordsLeft) => {
      const facts = { ...CLEAR_FACTS, unsureWordsLeft };
      const rows = readinessRows(facts);
      expect(rows.find((row) => row.id === "unsure")).toMatchObject({
        state: "needs-you",
        fix: {
          label: "Fix",
          name: "Fix unsure words",
          stage: "review",
          target: "unsure-words",
        },
      });
      expect(rows.find((row) => row.id === "unsure")?.detail).not.toContain(
        "0 left",
      );
      expect(reviewHandoff(facts)).toEqual({
        label: "Review open items",
        target: "unsure-words",
      });
      expect(readinessSummary(rows)).toBe(
        "1 thing left. You can still export.",
      );
      expect(
        exportBlocker({
          formats: ["mp3"],
          loudness: "podcast",
          part: { mode: "whole" },
        }),
      ).toBeUndefined();
    },
  );

  it("says ready when nothing is open", () => {
    expect(readinessSummary(readinessRows(CLEAR_FACTS))).toBe(
      "Ready to export",
    );
  });

  it("leaves out the Chapters row while there are none", () => {
    const ids = (chapters: number) =>
      readinessRows({ ...CLEAR_FACTS, chapters }).map((row) => row.id);
    expect(ids(0)).not.toContain("chapters");
    expect(ids(2)).toContain("chapters");
  });

  it("counts open rows and never blocks export", () => {
    const rows = readinessRows(OPEN_FACTS);
    expect(readinessSummary(rows)).toBe("2 things left. You can still export.");
    expect(
      exportBlocker({
        formats: ["mp3"],
        loudness: "podcast",
        part: { mode: "whole" },
      }),
    ).toBeUndefined();
  });

  it("opens the right stage with the item selected", () => {
    const fixes = readinessRows(OPEN_FACTS).filter((r) => r.fix);
    expect(
      fixes.map((r) => [r.fix?.label, r.fix?.stage, r.fix?.target]),
    ).toEqual([
      ["Resolve", "review", "comments"],
      ["Fix", "review", "unsure-words"],
    ]);
  });

  it("shows the target before an export and the measurement after", () => {
    const before = readinessRows(CLEAR_FACTS).find((r) => r.id === "loudness");
    expect(before?.detail).toBe("−16.0 LUFS target, will be checked");
    const after = readinessRows({ ...CLEAR_FACTS, measuredLufs: -16.2 }).find(
      (r) => r.id === "loudness",
    );
    expect(after?.detail).toBe("−16.2 LUFS");
  });

  it("flags peaks over the limit", () => {
    const row = readinessRows({
      ...CLEAR_FACTS,
      truePeak: -0.4,
      truePeakLimit: -1.5,
    }).find((r) => r.id === "peaks");
    expect(row?.state).toBe("needs-you");
    expect(row?.fix?.stage).toBe("edit");
  });
});

describe("export settings", () => {
  it("estimates sizes from the length", () => {
    expect(estimateBytes("mp3", 3000)).toBe(48_000_000);
    expect(estimateBytes("mp3", 0)).toBe(0);
  });

  it("exports the part's length, not the episode's", () => {
    expect(partSeconds({ mode: "whole" }, 3000)).toBe(3000);
    expect(partSeconds({ mode: "part", start: 60, end: 150 }, 3000)).toBe(90);
  });

  it("keeps In and Out inside the episode and apart", () => {
    expect(clampPart({ start: -5, end: 30 }, 100)).toEqual({
      mode: "part",
      start: 0,
      end: 30,
    });
    expect(clampPart({ start: 90, end: 50 }, 100)).toEqual({
      mode: "part",
      start: 90,
      end: 91,
    });
    expect(clampPart({ start: 10, end: 5 }, 100)).toEqual({
      mode: "part",
      start: 10,
      end: 11,
    });
  });

  it("keeps the Out that was set before In, and moves In", () => {
    expect(clampPart({ start: 100, end: 60 }, 200, "end")).toEqual({
      mode: "part",
      start: 59,
      end: 60,
    });
    expect(clampPart({ start: 10, end: 60 }, 200, "end")).toEqual({
      mode: "part",
      start: 10,
      end: 60,
    });
    expect(clampPart({ start: 5, end: 0 }, 200, "end")).toEqual({
      mode: "part",
      start: 0,
      end: 1,
    });
  });

  it("holds both ends inside the episode", () => {
    expect(clampPart({ start: 99.5, end: 200 }, 100)).toEqual({
      mode: "part",
      start: 99,
      end: 100,
    });
    expect(clampPart({ start: 200, end: 300 }, 100)).toEqual({
      mode: "part",
      start: 99,
      end: 100,
    });
    expect(clampPart({ start: 0, end: 0.2 }, 0.5)).toEqual({
      mode: "part",
      start: 0,
      end: 0.5,
    });
  });

  it("blocks an Out that is not after In", () => {
    const part = (start: number, end: number) => ({
      ...SETTINGS,
      part: { mode: "part" as const, start, end },
    });
    expect(exportBlocker(part(10, 10))).toBe("Out must come after In.");
    expect(exportBlocker(part(10, 5))).toBe("Out must come after In.");
    expect(exportBlocker(part(10, 11))).toBeUndefined();
  });

  it("needs a format", () => {
    expect(
      exportBlocker({
        formats: [],
        loudness: "podcast",
        part: { mode: "whole" },
      }),
    ).toBe("Choose a format first.");
  });
});

describe("export contract", () => {
  const now = (change: Partial<typeof SETTINGS>, clips = CLIPS) =>
    exportRequest({ ...SETTINGS, ...change }, clips, CHAPTERS);

  it("classifies exact heads, approved clips and chapters as edits only while output settings match", () => {
    const wrote = exportRequest(SETTINGS, CLIPS, CHAPTERS, null, null, null);
    const done = { phase: "done", when: "now", exported: wrote } as const;
    const edits = [
      { ...wrote, edits: "h2" },
      { ...wrote, edits: undefined },
      exportRequest(
        SETTINGS,
        approveClip(CLIPS, "k1"),
        CHAPTERS,
        null,
        null,
        null,
      ),
      exportRequest(
        SETTINGS,
        CLIPS,
        retimeChapter(CHAPTERS, "c2", 400),
        null,
        null,
        null,
      ),
    ];
    for (const current of edits) {
      expect(coversRequest(wrote, current)).toBe(false);
      expect(currentExportState(done, current)).toMatchObject({
        phase: "stale",
        staleReason: "edits",
      });
      expect(
        currentExportState(done, {
          ...current,
          settings: { ...current.settings, formats: ["flac"] },
        }),
      ).toMatchObject({ phase: "stale", staleReason: "other" });
      expect(currentExportState(done, current, wrote)).toEqual(done);
      expect(
        currentExportState(
          done,
          { ...current, settings: { ...current.settings, formats: ["flac"] } },
          current,
        ),
      ).toMatchObject({ phase: "stale", staleReason: "edits" });
    }
    expect(wrote.edits).toBeNull();
    expect(
      coversRequest(
        wrote,
        exportRequest(SETTINGS, CLIPS, CHAPTERS, null, null, null),
      ),
    ).toBe(true);
    expect(
      currentExportState(done, { ...wrote, namedTarget: "broadcast" }),
    ).toMatchObject({ phase: "stale", staleReason: "other" });
    const cancelled = {
      phase: "cancelled",
      detail: "Cancel came too late",
      when: "now",
      exported: wrote,
    } as const;
    expect(currentExportState(cancelled, first(edits))).toMatchObject({
      phase: "stale",
      staleReason: "edits",
    });
    expect(currentExportState(cancelled, wrote)).toEqual(cancelled);
  });

  it("stays done while nothing changed", () => {
    expect(
      currentExportState(DONE, exportRequest(SETTINGS, CLIPS, CHAPTERS)).phase,
    ).toBe("done");
  });

  it("goes stale when the document changed after the export", () => {
    const done = { ...DONE, exported: { ...DONE.exported, edits: "h1" } };
    const at = (edits?: string) =>
      currentExportState(
        done,
        exportRequest(SETTINGS, CLIPS, CHAPTERS, undefined, edits),
      ).phase;
    expect(at("h1")).toBe("done");
    expect(at("h2")).toBe("stale");
    expect(at(undefined)).toBe("stale");
  });

  it("goes stale when a format, the loudness, the part or the clips change", () => {
    const stale = (request: ReturnType<typeof now>) =>
      currentExportState(DONE, request).phase === "stale";
    expect(stale(now({ formats: ["mp3", "wav", "flac"] }))).toBe(true);
    expect(stale(now({ loudness: "streaming" }))).toBe(true);
    expect(stale(now({ part: { mode: "part", start: 0, end: 60 } }))).toBe(
      true,
    );
    expect(stale(now({}, approveClip(CLIPS, "k1")))).toBe(true);
    expect(stale(now({ formats: ["wav", "mp3"] }))).toBe(false);
  });

  it("unapproveClip clears approval on one clip only", () => {
    const on = approveClip(approveClip(CLIPS, "k1"), "k2");
    const off = unapproveClip(on, "k1");
    expect(off.find((c) => c.id === "k1")?.approved).toBe(false);
    expect(off.find((c) => c.id === "k2")?.approved).toBe(true);
  });

  it("goes stale when an approved clip or a chapter changes, and only then", () => {
    const stale = (clips = CLIPS, chapters = CHAPTERS) =>
      currentExportState(DONE, exportRequest(SETTINGS, clips, chapters))
        .phase === "stale";
    const edit = (id: string, change: object) =>
      CLIPS.map((c) => (c.id === id ? { ...c, ...change } : c));
    expect(stale(edit("k3", { end: 20 }))).toBe(true);
    expect(stale(edit("k3", { title: "Hello" }))).toBe(true);
    expect(stale(edit("k1", { title: "Hello", start: 1 }))).toBe(false);
    expect(stale(CLIPS, retimeChapter(CHAPTERS, "c2", 400))).toBe(true);
    expect(stale(CLIPS, removeChapter(CHAPTERS, "c2"))).toBe(true);
    expect(stale(CLIPS, addChapterAt(CHAPTERS, 50, "n"))).toBe(true);
    expect(stale(CLIPS, [...CHAPTERS])).toBe(false);
  });

  it("goes stale when an approved clip's In moves, not an unapproved one's", () => {
    const moved = (id: string) =>
      CLIPS.map((c) => (c.id === id ? { ...c, start: c.start + 1 } : c));
    const stale = (clips: typeof CLIPS) =>
      currentExportState(DONE, exportRequest(SETTINGS, clips, CHAPTERS))
        .phase === "stale";
    expect(stale(moved("k3"))).toBe(true);
    expect(stale(moved("k1"))).toBe(false);
    expect(stale(CLIPS)).toBe(false);
  });

  it("compares the range", () => {
    const wrote = { ...REQUEST, range: { start: 1, end: 5 } };
    expect(coversRequest(wrote, wrote)).toBe(true);
    expect(
      coversRequest(wrote, { ...wrote, range: { start: 1, end: 6 } }),
    ).toBe(false);
    expect(coversRequest(wrote, { ...wrote, range: null })).toBe(false);
  });

  it("accepts only a selection that can be exported", () => {
    expect(validSelection({ start: 5, end: 5 }, 100)).toBeNull();
    expect(validSelection({ start: 9, end: 3 }, 100)).toBeNull();
    expect(validSelection({ start: Number.NaN, end: 3 }, 100)).toBeNull();
    expect(validSelection({ start: 200, end: 300 }, 100)).toBeNull();
    expect(validSelection({ start: -5, end: 300 }, 100)).toEqual({
      start: 0,
      end: 100,
    });
    expect(validSelection(null, 100)).toBeNull();
  });

  it("plans the range from a selection, else the Deliver part, else the whole", () => {
    const part = { mode: "part", start: 10, end: 20 } as const;
    expect(planRange({ mode: "whole" })).toBeNull();
    expect(planRange(part)).toEqual({ start: 10, end: 20 });
    expect(planRange(part, { start: 50, end: 80 })).toEqual({
      start: 50,
      end: 80,
    });
    expect(REQUEST.clips.map((c) => c.id)).toEqual(["k3"]);
  });
});

describe("clock", () => {
  it("round trips", () => {
    expect(formatClock(83.5)).toBe("1:23.5");
    expect(formatClock(59.96)).toBe("1:00.0");
    expect(formatClock(0)).toBe("0:00.0");
  });
});

describe("chapters", () => {
  it("adds in time order and numbers the title", () => {
    const next = addChapterAt(CHAPTERS, 700, "x");
    expect(next.map((c) => c.id)).toEqual(["c1", "c2", "x", "c3", "c4"]);
    expect(next[2]?.title).toBe("Chapter 5");
  });

  it("never repeats a title after a delete", () => {
    const two = CHAPTERS.slice(0, 2).map((c, i) => ({
      ...c,
      title: `Chapter ${i + 1}`,
    }));
    const next = addChapterAt(removeChapter(two, two[0]?.id ?? ""), 900, "x");
    expect(new Set(next.map((c) => c.title)).size).toBe(next.length);
  });

  it("avoids colliding with an untitled chapter's placeholder when inserting ahead of it", () => {
    const seeded = [
      { id: "c1", at: 0, title: "Opening" },
      { id: "c2", at: 30, title: "" },
    ];
    const next = addChapterAt(seeded, 15, "x");
    expect(next.map((c) => c.id)).toEqual(["c1", "x", "c2"]);
    expect(next[1]?.title).toBe("Chapter 4");
  });

  it("restores only the removed chapter into the current list", () => {
    const gone = CHAPTERS[1];
    if (!gone) throw new Error("fixture");
    const edited = retimeChapter(removeChapter(CHAPTERS, gone.id), "c1", 5);
    const back = restoreChapter(edited, gone);
    expect(back.map((c) => c.id)).toEqual(["c1", "c2", "c3", "c4"]);
    expect(back[0]?.at).toBe(5);
    expect(restoreChapter(back, gone)).toHaveLength(4);
  });

  it("re-sorts after a retime and removes by id", () => {
    expect(retimeChapter(CHAPTERS, "c1", 2000).map((c) => c.id)).toEqual([
      "c2",
      "c3",
      "c1",
      "c4",
    ]);
    expect(removeChapter(CHAPTERS, "c2")).toHaveLength(3);
  });
});

describe("clips", () => {
  it("maps the score to three bars", () => {
    expect([0.1, 0.4, 0.69, 0.7, 0.99].map(clipStrength)).toEqual([
      1, 2, 2, 3, 3,
    ]);
  });

  it("trims inside the episode and keeps a second between In and Out", () => {
    expect(trimClip(CLIPS, "k1", "end", 600, 3120)[0]?.end).toBe(613);
    expect(trimClip(CLIPS, "k1", "start", 9999, 3120)[0]?.start).toBe(652);
  });

  it("never trims below zero or past the end, even for a clip under a second", () => {
    const short = [{ ...CLIPS[0]!, start: 0.2, end: 0.6 }];
    const out = trimClip(short, "k1", "start", -9, 100)[0]!;
    expect(out.start).toBe(0);
    const tail = [{ ...CLIPS[0]!, start: 99.8, end: 100 }];
    expect(trimClip(tail, "k1", "end", 150, 100)[0]!.end).toBe(100);
    expect(trimClip(tail, "k1", "end", 0, 100)[0]!.end).toBeLessThanOrEqual(
      100,
    );
  });

  it("trims only the clip asked for", () => {
    const next = trimClip(CLIPS, "k1", "end", 640, 3120);
    expect(next[0]?.end).toBe(640);
    expect(next[1]).toEqual(CLIPS[1]);
    expect(next[2]).toEqual(CLIPS[2]);
    expect(trimClip(CLIPS, "missing", "end", 640, 3120)).toEqual(CLIPS);
  });

  it("ignores a second restore of the same clip", () => {
    const gone = CLIPS[1]!;
    const once = restoreClip(removeClip(CLIPS, gone.id), gone, 1);
    expect(restoreClip(once, gone, 1)).toHaveLength(3);
  });

  it("names items without a title or with a repeated one", () => {
    expect(itemNames(["", "A", "A", "B"], "clip")).toEqual([
      "clip 1",
      "A 2",
      "A 3",
      "B",
    ]);
  });

  it("puts a removed clip back where it was", () => {
    const gone = CLIPS[1];
    if (!gone) throw new Error("fixture");
    const back = restoreClip(removeClip(CLIPS, gone.id), gone, 1);
    expect(back.map((c) => c.id)).toEqual(["k1", "k2", "k3"]);
  });
});

describe("peaks", () => {
  const peaks = (
    truePeak?: number,
    truePeakLimit: number | undefined = -1.5,
    truePeakTooLoud?: boolean,
  ) =>
    readinessRows({
      ...CLEAR_FACTS,
      truePeak,
      truePeakLimit,
      truePeakTooLoud,
    }).find((r) => r.id === "peaks");

  it("allows the limit itself and flags anything over it", () => {
    expect(peaks(-1.5)?.state).toBe("done");
    expect(peaks(-1.5)?.fix).toBeUndefined();
    expect(peaks(-1.4)?.state).toBe("needs-you");
    expect(peaks(-1.4)?.fix?.stage).toBe("edit");
    expect(peaks(undefined)?.fix).toBeUndefined();
    expect(peaks(-3)?.fix).toBeUndefined();
  });

  it("shows a generic Peak limit title when unconfigured and custom limit when set", () => {
    const unconfigured = readinessRows({
      ...CLEAR_FACTS,
      truePeak: undefined,
      truePeakLimit: undefined,
    }).find((r) => r.id === "peaks");
    expect(unconfigured?.title).toBe("Peak limit");
    expect(unconfigured?.title).not.toContain("−1.5");
    expect(unconfigured?.title).not.toContain("dBTP");
    expect(unconfigured?.detail).toBe("Checked on export");
    expect(unconfigured?.state).toBe("done");

    const customOk = peaks(-2.1, -2.0);
    expect(customOk?.title).toBe("Peaks under −2.0 dB");
    expect(customOk?.detail).toBe("−2.1 dB");
    expect(customOk?.state).toBe("done");
    expect(customOk?.fix).toBeUndefined();

    const customOver = peaks(-0.8, -2.0);
    expect(customOver?.title).toBe("Peaks under −2.0 dB");
    expect(customOver?.detail).toBe(
      "Loudest point −0.8 dB, over the −2.0 dB limit",
    );
    expect(customOver?.state).toBe("needs-you");
    expect(customOver?.fix?.name).toBe("Fix peaks");

    const qcToleranceOk = peaks(-1.4, -1.5, false);
    expect(qcToleranceOk?.state).toBe("done");
    expect(qcToleranceOk?.detail).toBe("−1.4 dB");
    expect(qcToleranceOk?.fix).toBeUndefined();

    const missingPeakFlagged = peaks(undefined, -1.5, true);
    expect(missingPeakFlagged?.state).toBe("done");
    expect(missingPeakFlagged?.detail).toBe("Checked on export");
    expect(missingPeakFlagged?.fix).toBeUndefined();

    const unconfiguredOver = readinessRows({
      ...CLEAR_FACTS,
      truePeak: -0.4,
      truePeakLimit: undefined,
      truePeakTooLoud: true,
    }).find((r) => r.id === "peaks");
    expect(unconfiguredOver?.title).toBe("Peak limit");
    expect(unconfiguredOver?.state).toBe("needs-you");
    expect(unconfiguredOver?.detail).toBe(
      "Loudest point −0.4 dB, over the peak limit",
    );
    expect(unconfiguredOver?.fix?.name).toBe("Fix peaks");
  });
});

describe("selections that are not finite", () => {
  it("fall back", () => {
    expect(
      validSelection({ start: 0, end: Number.POSITIVE_INFINITY }, 100),
    ).toBeNull();
    expect(
      validSelection({ start: Number.NEGATIVE_INFINITY, end: 5 }, 100),
    ).toBeNull();
    expect(validSelection({ start: 1, end: Number.NaN }, 100)).toBeNull();
  });
});

describe("what makes a finished export current", () => {
  const part = (start: number, end: number) => ({
    ...REQUEST,
    settings: { ...SETTINGS, part: { mode: "part" as const, start, end } },
  });

  it("compares In and Out even when a selection fixed the range", () => {
    const range = { start: 40, end: 90 };
    const wrote = { ...part(10, 20), range };
    expect(coversRequest(wrote, { ...part(10, 20), range })).toBe(true);
    expect(coversRequest(wrote, { ...part(10, 30), range })).toBe(false);
    expect(coversRequest(wrote, { ...part(5, 20), range })).toBe(false);
    expect(coversRequest(wrote, { ...REQUEST, range })).toBe(false);
  });

  it("is stale when something is added after the last item", () => {
    const later = [...CHAPTERS, { id: "z", at: 99999, title: "Epilogue" }];
    expect(coversRequest(REQUEST, { ...REQUEST, chapters: later })).toBe(false);
    expect(
      coversRequest(REQUEST, {
        ...REQUEST,
        clips: [...REQUEST.clips, { id: "zz", start: 0, end: 5, title: "x" }],
      }),
    ).toBe(false);
  });
});

describe("part mode in the stale check", () => {
  it("is stale when a whole-episode export becomes a Part with the same range", () => {
    const range = { start: 10, end: 20 };
    const whole = { ...REQUEST, range };
    const part = {
      ...REQUEST,
      settings: {
        ...SETTINGS,
        part: { mode: "part" as const, start: 10, end: 20 },
      },
      range,
    };
    expect(coversRequest(whole, part)).toBe(false);
    expect(coversRequest(part, whole)).toBe(false);
  });
});

describe("readiness fixes", () => {
  it("one open suggestion is still needs-you and the summary says so", () => {
    const rows = readinessRows({
      ...CLEAR_FACTS,
      suggestions: { decided: 13, total: 14 },
    });
    expect(rows.find((r) => r.id === "suggestions")?.state).toBe("needs-you");
    expect(readinessSummary(rows)).toBe("1 thing left. You can still export.");
  });

  it("sends every open row to its own stage and item", () => {
    const rows = readinessRows({
      ...CLEAR_FACTS,
      suggestions: { decided: 13, total: 14 },
      comments: { resolved: 2, total: 3 },
      unsureWordsLeft: 1,
      mixUpToDate: false,
      truePeak: -1,
      truePeakLimit: -1.5,
    });
    expect(
      rows
        .filter((r) => r.fix)
        .map((r) => [r.id, r.fix?.label, r.fix?.stage, r.fix?.target]),
    ).toEqual([
      ["suggestions", "Fix", "review", "suggestions"],
      ["comments", "Resolve", "review", "comments"],
      ["unsure", "Fix", "review", "unsure-words"],
      ["mix", "Refresh mix", "edit", "mix"],
      ["peaks", "Fix", "edit", "peaks"],
    ]);
    expect(
      rows.filter((r) => r.fix).map((r) => r.fix?.name ?? r.fix?.label),
    ).toEqual([
      "Fix suggestions",
      "Resolve comments",
      "Fix unsure words",
      "Refresh mix",
      "Fix peaks",
    ]);
    for (const r of rows)
      if (r.fix?.name) expect(r.fix.name).toContain(r.fix.label);
    expect(readinessRows(CLEAR_FACTS).filter((r) => r.fix)).toEqual([]);
  });
});

describe("readiness rows say what they mean", () => {
  const row = (id: string, facts = CLEAR_FACTS) =>
    readinessRows(facts).find((r) => r.id === id);

  it("mix, peaks, chapters and edits saved", () => {
    expect(row("mix")?.state).toBe("done");
    expect(row("mix")?.detail).toBe("Current");
    const stale = row("mix", { ...CLEAR_FACTS, mixUpToDate: false });
    expect(stale?.state).toBe("needs-you");
    expect(stale?.detail).toBe("Edited since the last mix");
    const reconciling = row("mix", {
      ...CLEAR_FACTS,
      transcriptOutOfDate: true,
    });
    expect(reconciling?.state).toBe("done");
    expect(reconciling?.title).toBe("Mix up to date");
    expect(reconciling?.detail).toBe("Transcript out of date");
    expect(reconciling?.fix).toBeUndefined();
    expect(row("peaks")?.title).toBe("Peak limit");
    expect(row("peaks")?.detail).toBe("Checked on export");
    expect(row("peaks", { ...CLEAR_FACTS, truePeak: -2.1 })?.detail).toBe(
      "−2.1 dB",
    );
    expect(row("chapters", { ...CLEAR_FACTS, chapters: 7 })?.detail).toBe("7");
    expect(row("saved", { ...CLEAR_FACTS, editsSaved: 4.5 })?.detail).toBe(
      "4.5 s shorter",
    );
    expect(row("saved", { ...CLEAR_FACTS, editsSaved: 0 })?.detail).toBe(
      "No cuts yet",
    );
    expect(row("saved", { ...CLEAR_FACTS, editsSaved: 72 })?.detail).toBe(
      "1 min 12 s shorter",
    );
    expect(row("unsure", { ...CLEAR_FACTS, unsureWordsLeft: 3 })?.detail).toBe(
      "3 left",
    );
  });
});

describe("comparing what an export wrote", () => {
  it("does not depend on the order clips were approved in", () => {
    const two = [
      { id: "a", start: 0, end: 5, title: "A" },
      { id: "b", start: 6, end: 9, title: "B" },
    ];
    const one = { ...REQUEST, clips: two };
    expect(coversRequest(one, { ...one, clips: [...two].reverse() })).toBe(
      true,
    );
  });

  it("ignores approval order for any number of clips", () => {
    const ids = ["c", "a", "d", "b"];
    const list = ids.map((id, i) => ({ id, start: i, end: i + 5, title: id }));
    const base = { ...REQUEST, clips: list };
    for (const order of [
      [...list].reverse(),
      [list[1]!, list[3]!, list[0]!, list[2]!],
    ]) {
      expect(coversRequest(base, { ...base, clips: order })).toBe(true);
    }
  });

  it("tells a whole-episode export from a ranged one in either direction", () => {
    const ranged = { ...REQUEST, range: { start: 1, end: 5 } };
    expect(coversRequest(REQUEST, ranged)).toBe(false);
    expect(coversRequest(ranged, REQUEST)).toBe(false);
    expect(
      coversRequest(ranged, { ...REQUEST, range: { start: 2, end: 5 } }),
    ).toBe(false);
    expect(
      coversRequest(ranged, { ...REQUEST, range: { start: 1, end: 6 } }),
    ).toBe(false);
  });

  it("notices a clip or chapter that is a different one with the same content", () => {
    const clip = REQUEST.clips[0]!;
    expect(
      coversRequest(REQUEST, { ...REQUEST, clips: [{ ...clip, id: "other" }] }),
    ).toBe(false);
    const first = CHAPTERS[0]!;
    expect(
      coversRequest(REQUEST, {
        ...REQUEST,
        chapters: [{ ...first, id: "other" }, ...CHAPTERS.slice(1)],
      }),
    ).toBe(false);
  });
});

describe("round three of the audit", () => {
  it.each([
    [[], 7, "Chapter 1"],
    [["Chapter 1"], 5, "Chapter 2"],
    [["Chapter 2"], 5, "Chapter 3"],
    [["Chapter 2", "Chapter 3"], 5, "Chapter 4"],
    [["Chapter 3", "Chapter 4"], 5, "Chapter 5"],
    [["Intro", "Chapter 2", "Chapter 3"], 5, "Chapter 4"],
    [["Chapter 2", "Chapter 3", "Chapter 4"], 5, "Chapter 5"],
  ])("names the chapter after %j as %s", (titles, _at, expected) => {
    const chapters = titles.map((title, i) => ({ id: `c${i}`, at: i, title }));
    const next = addChapterAt(chapters, 99, "new");
    expect(next.find((c) => c.id === "new")?.title).toBe(expected);
  });

  it.each([
    [
      ["a", "b"],
      ["a", "b"],
    ],
    [
      ["a", "a"],
      ["a 1", "a 2"],
    ],
    [
      ["a", "a ", " a"],
      ["a 1", "a 2", "a 3"],
    ],
    [
      ["", "  ", "b"],
      ["x 1", "x 2", "b"],
    ],
    [
      ["b", "", "b"],
      ["b 1", "x 2", "b 3"],
    ],
  ])("names %j as %j", (titles, names) => {
    expect(itemNames(titles, "x")).toEqual(names);
  });

  it("reads a decided count out of the total for suggestions and comments", () => {
    const rows = readinessRows({
      ...CLEAR_FACTS,
      suggestions: { decided: 10, total: 14 },
      comments: { resolved: 1, total: 3 },
    });
    expect(rows.find((r) => r.id === "suggestions")?.detail).toBe("10 of 14");
    expect(rows.find((r) => r.id === "comments")?.detail).toBe("1 of 3");
  });

  it.each([
    ["podcast", "−16.0 LUFS target, will be checked"],
    ["broadcast", "−23.0 LUFS target, will be checked"],
    ["streaming", "−14.0 LUFS target, will be checked"],
  ] as const)(
    "gives the %s loudness row its own target",
    (loudness, detail) => {
      expect(
        readinessRows({ ...CLEAR_FACTS, loudness }).find(
          (r) => r.id === "loudness",
        )?.detail,
      ).toBe(detail);
    },
  );

  it("blocks Export while the model is missing, before any other reason", () => {
    const needs = {
      phase: "needs-model",
      model: {
        id: "whisper",
        variant: null,
        label: "Whisper",
        purpose: "transcription",
        size: "~1.6 GB",
        sizeBytes: null,
        state: "missing",
      },
    } as const;
    expect(exportBlocker(SETTINGS, needs)).toBe(
      "Needs the transcription model.",
    );
    expect(exportBlocker({ ...SETTINGS, formats: [] }, needs)).toBe(
      "Needs the transcription model.",
    );
    expect(exportBlocker(SETTINGS)).toBeUndefined();
  });

  it("asks for audio when the episode has none", () => {
    expect(exportBlocker(SETTINGS, undefined, {}, 0)).toBe(
      "Import audio first.",
    );
    expect(exportBlocker(SETTINGS, undefined, {}, 1)).toBeUndefined();
  });

  it("names the model that is missing, not always transcription", () => {
    const needs = {
      phase: "needs-model",
      model: {
        id: "rnnoise",
        variant: null,
        label: "RNNoise",
        purpose: "noise reduction",
        size: "~0.3 MB",
        sizeBytes: null,
        state: "missing",
      },
    } as const;
    expect(exportBlocker(SETTINGS, needs)).toBe("Needs noise reduction.");
  });

  it("waits for host settings before anything else but the model", () => {
    const none = { ...SETTINGS, formats: [] };
    expect(exportBlocker(none, undefined, { loading: true })).toBe(
      "Wait for the settings to load.",
    );
    expect(exportBlocker(SETTINGS, undefined, { loading: true })).toBe(
      "Wait for the settings to load.",
    );
  });

  it("lets a host that always writes WAV, or could not load its formats, export none", () => {
    const none = { ...SETTINGS, formats: [] };
    expect(exportBlocker(none, undefined, { wavAlwaysWritten: true })).toBe(
      undefined,
    );
    expect(exportBlocker(none, undefined, { settingsError: "offline" })).toBe(
      undefined,
    );
    expect(exportBlocker(none)).toBe("Choose a format first.");
    expect(
      exportBlocker(none, undefined, {
        settingsError: "offline",
        formats: [{ id: "mp3", label: "MP3", bytesPerSecond: 16_000 }],
      }),
    ).toBe("Choose a format first.");
  });

  it("gives the host's own reason first", () => {
    const needs = {
      phase: "needs-model",
      model: {
        id: "whisper",
        variant: null,
        label: "Whisper",
        purpose: "transcription",
        size: "~1.6 GB",
        sizeBytes: null,
        state: "missing",
      },
    } as const;
    expect(
      exportBlocker({ ...SETTINGS, formats: [] }, needs, {
        blockedReason: "No project loaded",
        loading: true,
      }),
    ).toBe("No project loaded");
  });

  it("keeps Out inside the episode when In is the episode end", () => {
    expect(clampPart({ start: 3120, end: 3120 }, 3120)).toEqual({
      mode: "part",
      start: 3119,
      end: 3120,
    });
  });
});

describe("every readiness row keeps its exact title", () => {
  const worst = {
    ...CLEAR_FACTS,
    suggestions: { decided: 1, total: 14 },
    comments: { resolved: 0, total: 3 },
    unsureWordsLeft: 2,
    mixUpToDate: false,
    truePeak: -0.5,
    truePeakLimit: -1.5,
  };
  it.each([
    ["all clear", CLEAR_FACTS, "done"],
    ["everything open", worst, "needs-you"],
  ] as const)("%s", (_name, facts, state) => {
    const rows = readinessRows(facts);
    expect(rows.map((r) => [r.id, r.title])).toEqual([
      ["suggestions", "Suggestions decided"],
      ["comments", "Comments resolved"],
      ["unsure", "Unsure words checked"],
      ["mix", "Mix up to date"],
      ["loudness", "Loudness"],
      ["peaks", state === "done" ? "Peak limit" : "Peaks under −1.5 dB"],
      ["chapters", "Chapters"],
      ["saved", "Edits saved"],
    ]);
    const flagged = rows.filter((r) => r.state === "needs-you");
    expect(flagged.map((r) => r.id)).toEqual(
      state === "done"
        ? []
        : ["suggestions", "comments", "unsure", "mix", "peaks"],
    );
  });
});

describe("formatClock rounding", () => {
  it.each([
    [12.31, "0:12.3"],
    [12.36, "0:12.4"],
    [59.96, "1:00.0"],
    [59.94, "0:59.9"],
    [0, "0:00.0"],
    [-3, "0:00.0"],
    [3119.99, "52:00.0"],
  ])("shows %f s as %s", (seconds, shown) => {
    expect(formatClock(seconds)).toBe(shown);
  });
});

describe("restoreChapter with repeated titles", () => {
  const same = [
    { id: "a", at: 10, title: "Intro" },
    { id: "b", at: 20, title: "Intro" },
    { id: "c", at: 30, title: "Chapter 3" },
    { id: "d", at: 40, title: "Chapter 3" },
  ];
  it.each(same.map((c) => c.id))("puts %s back with its id and place", (id) => {
    const gone = same.find((c) => c.id === id) as (typeof same)[number];
    const rest = removeChapter(same, id);
    expect(rest).toHaveLength(3);
    expect(restoreChapter(rest, gone)).toEqual(same);
    expect(restoreChapter(restoreChapter(rest, gone), gone)).toEqual(same);
  });
});

describe("trimClip on clips shorter than a second", () => {
  const short = [
    { id: "s", title: "t", start: 5, end: 5.4, score: 1, approved: true },
  ];
  it.each([
    ["end", 5.2, { start: 5, end: 5.4 }],
    ["end", 5.9, { start: 5, end: 5.9 }],
    ["start", 5.1, { start: 5, end: 5.4 }],
    ["start", 4.2, { start: 4.2, end: 5.4 }],
    ["end", 5.4, { start: 5, end: 5.4 }],
  ] as const)(
    "%s to %f gives %j and never jumps away from the pointer",
    (edge, at, expected) => {
      const [clip] = trimClip(short, "s", edge, at, 3000);
      expect(clip?.start).toBeCloseTo(expected.start, 9);
      expect(clip?.end).toBeCloseTo(expected.end, 9);
    },
  );

  it("still keeps a second between the edges of a longer clip", () => {
    const long = [{ ...short[0], start: 5, end: 9 } as (typeof short)[number]];
    expect(trimClip(long, "s", "end", 5.2, 3000)[0]?.end).toBe(6);
    expect(trimClip(long, "s", "start", 8.9, 3000)[0]?.start).toBe(8);
  });

  it("holds a zero-length clip where it is", () => {
    const zero = [{ ...short[0], start: 7, end: 7 } as (typeof short)[number]];
    expect(trimClip(zero, "s", "end", 9, 3000)[0]).toMatchObject({
      start: 7,
      end: 9,
    });
    expect(trimClip(zero, "s", "start", 6, 3000)[0]).toMatchObject({
      start: 6,
      end: 7,
    });
  });
});

describe("sentence starts", () => {
  const w = (text: string, start: number) => ({
    text,
    start,
    end: start + 0.4,
  });
  const words = [
    w("So", 1),
    w("here", 1.5),
    w("we", 2),
    w("go.", 2.5),
    w("Then", 4),
    w("what?", 4.5),
    w("\u201cOk,\u201d", 6),
    w("said.\u201d", 6.5),
    w("Last", 8),
  ];

  it("takes the first word and each word after a closing . ? or !", () => {
    expect(sentenceStarts(words)).toEqual([1, 4, 6, 8]);
  });

  it("knows the full stops of Chinese and Hindi", () => {
    expect(
      sentenceStarts([w("好。", 1), w("今天", 2), w("है।", 3), w("फिर", 4)]),
    ).toEqual([1, 2, 4]);
  });

  it("sorts the words first and gives nothing for no words", () => {
    expect(sentenceStarts([...words].reverse())).toEqual([1, 4, 6, 8]);
    expect(sentenceStarts(undefined)).toEqual([]);
    expect(sentenceStarts([])).toEqual([]);
  });

  it("snaps to the nearest start and leaves the time alone without starts", () => {
    expect(snapToSentenceStart([1, 4, 6, 8], 4.9)).toBe(4);
    expect(snapToSentenceStart([1, 4, 6, 8], 5.1)).toBe(6);
    expect(snapToSentenceStart([1, 4, 6, 8], 100)).toBe(8);
    expect(snapToSentenceStart([], 5.1)).toBe(5.1);
  });
});

describe("what changed since an export", () => {
  const wrote = exportRequest(SETTINGS, CLIPS, CHAPTERS, null, "h1", null);
  const settings = (change: Partial<typeof SETTINGS>) => ({
    ...wrote,
    settings: { ...SETTINGS, ...change },
  });
  const clip = (change: object) => ({
    ...wrote,
    clips: wrote.clips.map((c) => ({ ...c, ...change })),
  });
  const chapters = (list: typeof CHAPTERS) => ({ ...wrote, chapters: list });

  it("names each cause on its own", () => {
    const cases: [ReturnType<typeof settings>, string][] = [
      [settings({ formats: ["flac"] }), "settings"],
      [settings({ loudness: "streaming" }), "settings"],
      [{ ...wrote, namedTarget: "broadcast" }, "settings"],
      [settings({ part: { mode: "part", start: 0, end: 60 } }), "settings"],
      [{ ...wrote, range: { start: 1, end: 5 } }, "settings"],
      [{ ...wrote, edits: "h2" }, "edits"],
      [clip({ end: 40 }), "clips"],
      [clip({ title: "Opening" }), "clips"],
      [chapters(retitleChapter(CHAPTERS, "c2", "The mill")), "chapters"],
      [chapters(retimeChapter(CHAPTERS, "c2", 400)), "chapters"],
      [chapters(addChapterAt(CHAPTERS, 50, "n")), "chapters"],
    ];
    for (const [now, cause] of cases)
      expect(staleCauses(wrote, now)).toEqual([cause]);
  });

  it("lists several causes in a fixed order", () => {
    const now = {
      ...settings({ formats: ["flac"] }),
      edits: "h2",
      chapters: retitleChapter(CHAPTERS, "c1", "Open"),
      clips: clip({ end: 40 }).clips,
    };
    expect(staleCauses(wrote, now)).toEqual([
      "settings",
      "edits",
      "chapters",
      "clips",
    ]);
    expect(staleCauses(wrote, wrote)).toEqual([]);
  });

  it("agrees with coversRequest on every pair the stale tests use", () => {
    const pairs = [
      wrote,
      settings({ formats: ["wav", "mp3"] }),
      settings({ formats: ["mp3", "wav", "flac"] }),
      settings({ loudness: "streaming" }),
      { ...wrote, edits: undefined },
      { ...wrote, clips: [] },
      chapters(removeChapter(CHAPTERS, "c2")),
      chapters([...CHAPTERS]),
      { ...wrote, range: { start: 1, end: 6 } },
    ];
    for (const now of pairs)
      expect(staleCauses(wrote, now).length === 0).toBe(
        coversRequest(wrote, now),
      );
  });

  it("titles a stale export the way EpisodeFile does", () => {
    const stale = (
      staleReason: "edits" | "other",
      namedTarget: "broadcast" | null = null,
    ) =>
      ({
        phase: "stale",
        when: "at 10:40 AM",
        exported: { ...wrote, namedTarget },
        staleReason,
      }) as const;
    expect(staleTitle(stale("edits"), { namedFiles: true })).toBe(
      "Export is out of date",
    );
    expect(staleTitle(stale("other"), { namedFiles: false })).toBe(
      "Export is out of date",
    );
    expect(
      staleTitle(stale("edits", "broadcast"), {
        namedFiles: false,
        loudnessChoice: null,
      }),
    ).toBe("Export is out of date");
    expect(
      staleTitle(stale("edits", "broadcast"), {
        namedFiles: false,
        loudnessChoice: "broadcast",
      }),
    ).toBe("Edited since export");
    expect(staleTitle(stale("edits"), { namedFiles: false })).toBe(
      "Edited since export",
    );
    const { namedTarget: _unset, ...bare } = wrote;
    expect(
      staleTitle(
        {
          phase: "stale",
          when: "at 10:40 AM",
          exported: bare,
          staleReason: "edits",
        },
        { namedFiles: false, loudnessChoice: null },
      ),
    ).toBe("Edited since export");
  });

  it("counts a renamed Part and the host's settings check", () => {
    const part = settings({
      part: { mode: "part", start: 0, end: 60, name: "Intro" },
    });
    expect(
      staleCauses(part, {
        ...part,
        settings: {
          ...part.settings,
          part: { mode: "part", start: 0, end: 60, name: "Opening" },
        },
      }),
    ).toEqual(["settings"]);
    expect(staleCauses(wrote, wrote, "different")).toEqual(["settings"]);
    expect(staleCauses(wrote, wrote, "match")).toEqual([]);
    expect(
      staleCauses(wrote, settings({ formats: ["flac"] }), "match"),
    ).toEqual([]);
  });

  it("does not count chapters listed in another order", () => {
    expect(staleCauses(wrote, chapters([...CHAPTERS].reverse()))).toEqual([]);
  });
});
