import { renderHook } from "@testing-library/react";
import * as fc from "fast-check";
import { describe, expect, it } from "vitest";
import { useDawStore } from "../../state/dawStore";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleComment,
} from "../../test/fixtures";
import {
  auditionOf,
  auditionSideOf,
  chapterIndexAt,
  cutsLabel,
  hearModeOf,
  playerChapters,
  playerTicks,
  sortChapters,
} from "./playerModel";
import { saveIndicatorOf } from "./useSaveIndicator";
import { useStageBadges } from "./useStageBadges";

const idle = {
  pipelineJob: null,
  activityJob: null,
  pendingReviewCount: 0,
  openCommentCount: 0,
};

/** The badges the Stage bar shows for this store state. */
function stageBadges(input: {
  pipelineJob: ReturnType<typeof pipelineJobSnapshot> | null;
  activityJob: ReturnType<typeof pipelineJobSnapshot> | null;
  pendingReviewCount: number;
  openCommentCount: number;
}) {
  useDawStore.setState({
    pipelineJob: input.pipelineJob,
    activityJob: input.activityJob,
    project: minimalProject({
      edit_impact: {
        pending_review_count: input.pendingReviewCount,
        total_removed_sec: 0,
        by_track_sec: {},
      },
      comments: Array.from({ length: input.openCommentCount }, (_, i) =>
        sampleComment({ id: `c${i}` }),
      ),
    }),
  });
  return renderHook(() => useStageBadges()).result.current;
}

describe("stageBadges", () => {
  it("says nothing when nothing waits", () => {
    expect(stageBadges(idle)).toEqual({});
  });

  it("marks Prepare while a job runs and when the last one failed", () => {
    expect(
      stageBadges({
        ...idle,
        pipelineJob: pipelineJobSnapshot({ status: "running" }),
      }),
    ).toEqual({ prepare: { kind: "running" } });
    expect(
      stageBadges({
        ...idle,
        pipelineJob: pipelineJobSnapshot({ status: "error" }),
      }),
    ).toEqual({ prepare: { kind: "failed" } });
  });

  it("counts pending edits and open comments on Review", () => {
    expect(
      stageBadges({ ...idle, pendingReviewCount: 2, openCommentCount: 3 }),
    ).toEqual({ review: { kind: "needs-you", count: 5 } });
  });
});

describe("saveIndicatorOf", () => {
  const button = { kind: "button", activate: () => undefined } as const;

  it("maps each save state to the header indicator", () => {
    expect(saveIndicatorOf({ kind: "saving" }, button)).toEqual({
      state: "saving",
    });
    expect(saveIndicatorOf({ kind: "saved" }, button, true)).toEqual({
      state: "saved",
      justSaved: true,
    });
    expect(saveIndicatorOf({ kind: "waiting", count: 2 }, button)).toEqual({
      state: "offline",
      waiting: 2,
    });
  });

  it("builds a retry action for an unreadable queue and an attention action for a blocked save", () => {
    expect(
      saveIndicatorOf({ kind: "failed", cause: "unreadable" }, button),
    ).toMatchObject({
      state: "failed",
      failure: "unreadable",
      action: { kind: "retry", run: button.activate },
    });
    expect(
      saveIndicatorOf(
        { kind: "failed", cause: "project-unavailable", reason: "Missing." },
        button,
      ),
    ).toMatchObject({
      state: "failed",
      failure: "project-unavailable",
      reason: "Missing.",
      action: { kind: "attention", run: button.activate },
    });
  });

  it("retries an unknown last change in place, and otherwise points at Needs attention", () => {
    const unknown = (recovery: "retry-same-command" | "inspect-history") =>
      ({ kind: "unknown", reason: "r", recovery }) as const;
    expect(
      saveIndicatorOf(unknown("retry-same-command"), button, false, true),
    ).toMatchObject({
      state: "failed",
      failure: "unknown",
      kept: true,
      action: { kind: "retry", run: button.activate },
    });
    expect(
      saveIndicatorOf(unknown("inspect-history"), button, false, false),
    ).toMatchObject({
      state: "failed",
      failure: "unknown",
      action: { kind: "attention", run: button.activate },
    });
  });

  it("offers no action when attention is passive, and none for states that need none", () => {
    expect(
      saveIndicatorOf(
        { kind: "failed", cause: "unreadable" },
        { kind: "passive" },
      ).action,
    ).toBeUndefined();
    for (const state of [
      { kind: "saving" },
      { kind: "saved" },
      { kind: "waiting", count: 1 },
      { kind: "away", cause: "host", count: 0 },
    ] as const) {
      expect(saveIndicatorOf(state, button).action).toBeUndefined();
    }
  });

  describe("onDownload", () => {
    const download = () => undefined;
    const states = {
      offered: [
        { kind: "saved" },
        { kind: "saving" },
        { kind: "waiting", count: 1 },
        { kind: "unknown", reason: "r", recovery: "retry-same-command" },
        { kind: "unknown", reason: "r", recovery: "inspect-history" },
        { kind: "failed", cause: "unreadable" },
      ],
      withheld: [
        { kind: "away", cause: "host", count: 1 },
        { kind: "unreachable", count: 1 },
        { kind: "unkept", cause: "blocked" },
        { kind: "failed", cause: "project-unavailable", reason: "r" },
      ],
    } as const;

    it.each(states.offered)("is passed on for a host in $kind", (state) => {
      const indicator = saveIndicatorOf(state, button, false, false, {
        download,
      });
      expect(indicator.onDownload).toBe(download);
    });

    it("is withheld from a guest's waiting edits", () => {
      expect(
        saveIndicatorOf(
          { kind: "waiting", count: 1, guest: true },
          button,
          false,
          false,
          { download },
        ).onDownload,
      ).toBeUndefined();
    });

    it.each(states.withheld)("is withheld in $kind", (state) => {
      expect(
        saveIndicatorOf(state, button, false, false, { download }).onDownload,
      ).toBeUndefined();
    });

    it("is absent when the caller has no download, as for a guest", () => {
      expect(
        saveIndicatorOf({ kind: "saved" }, button).onDownload,
      ).toBeUndefined();
    });
  });

  it("carries the time of the save for the popover's just now", () => {
    expect(
      saveIndicatorOf({ kind: "saved" }, button, true, false, {
        savedAtMs: 1234,
      }),
    ).toMatchObject({ state: "saved", justSaved: true, savedAtMs: 1234 });
  });
});

describe("player model", () => {
  it("maps the audition modes to the hear menu's words and back", () => {
    expect(["mix", "fx", "raw"].map((m) => hearModeOf(m as "mix"))).toEqual([
      "mix",
      "edited",
      "original",
    ]);
    expect((["mix", "edited", "original"] as const).map(auditionOf)).toEqual([
      "mix",
      "fx",
      "raw",
    ]);
  });

  it("reads raw as A, mix and fx as B", () => {
    expect((["raw", "mix", "fx"] as const).map(auditionSideOf)).toEqual([
      "A",
      "B",
      "B",
    ]);
  });

  it("shows the cuts delta only once something was cut", () => {
    expect(cutsLabel(0)).toBeUndefined();
    expect(cutsLabel(0.04)).toBeUndefined();
    expect(cutsLabel(0.3)).toBe("−0.3 s");
    expect(cutsLabel(3.2)).toBe("−3.2 s");
    expect(cutsLabel(72)).toBe("−1 min 12 s");
    expect(cutsLabel(250)).toBe("−4 min 10 s");
  });

  it("orders chapters, finds the one the playhead is in, and ticks them", () => {
    const markers = [
      { time: 30, title: "Second" },
      { time: 0, title: "First" },
    ];
    const chapters = playerChapters(sortChapters(markers), 60);
    expect(chapters.map((c) => [c.title, c.time, c.at])).toEqual([
      ["First", "0:00", 0],
      ["Second", "0:30", 0.5],
    ]);
    expect(chapterIndexAt(sortChapters(markers), 10)).toBe(0);
    expect(chapterIndexAt(sortChapters(markers), 45)).toBe(1);
    expect(chapterIndexAt([{ time: 5, title: "Late" }], 1)).toBeUndefined();
    expect(playerTicks(chapters, [15], 60)).toEqual([
      { at: 0, kind: "chapter" },
      { at: 0.5, kind: "chapter" },
      { at: 0.25, kind: "comment" },
    ]);
  });

  it("clamps chapter labels and ticks to the known episode bounds", () => {
    const markers = [
      { time: -10, title: "Before the start" },
      { time: 30, title: "Middle" },
      { time: 60, title: "End" },
      { time: 75, title: "After the end" },
    ];
    const chapters = playerChapters(markers, 60);
    expect(chapters).toEqual([
      { title: "Before the start", time: "0:00", at: 0 },
      { title: "Middle", time: "0:30", at: 0.5 },
      { title: "End", time: "1:00", at: 1 },
      { title: "After the end", time: "1:00", at: 1 },
    ]);
    expect(playerTicks(chapters, [], 60)).toEqual([
      { at: 0, kind: "chapter" },
      { at: 0.5, kind: "chapter" },
      { at: 1, kind: "chapter" },
    ]);
  });

  it("adds one suggestion tick per clamped time, after the comments", () => {
    expect(playerTicks([], [15], 60, [30, 30, 90, 75, -5])).toEqual([
      { at: 0.25, kind: "comment" },
      { at: 0.5, kind: "suggestion" },
      { at: 1, kind: "suggestion" },
      { at: 0, kind: "suggestion" },
    ]);
  });

  it("draws no suggestion ticks over a zero duration", () => {
    expect(playerTicks([], [], 0, [3])).toEqual([]);
  });

  it("matches findLastIndex for chapterIndexAt on duplicates, boundaries, NaN, and unsorted fallback", async () => {
    const dupes = [
      { time: 0, title: "A" },
      { time: 10, title: "B1" },
      { time: 10, title: "B2" },
      { time: 20, title: "C" },
    ];
    expect(chapterIndexAt([], 5)).toBeUndefined();
    expect(chapterIndexAt(dupes, Number.NaN)).toBeUndefined();
    expect(chapterIndexAt(dupes, -1)).toBeUndefined();
    expect(chapterIndexAt(dupes, 0)).toBe(0);
    expect(chapterIndexAt(dupes, 10)).toBe(2);
    expect(chapterIndexAt(dupes, 25)).toBe(3);

    const unsorted = [
      { time: 20, title: "Late" },
      { time: 5, title: "Early" },
    ];
    expect(chapterIndexAt(unsorted, 10)).toBe(1);

    await fc.assert(
      fc.property(
        fc.array(
          fc.double({
            min: -10,
            max: 100,
            noNaN: true,
            noDefaultInfinity: true,
          }),
          { minLength: 0, maxLength: 40 },
        ),
        fc.boolean(),
        fc.double({ min: -15, max: 110, noNaN: true, noDefaultInfinity: true }),
        (rawTimes, sorted, playheadSec) => {
          const times = sorted ? [...rawTimes].sort((a, b) => a - b) : rawTimes;
          const chapters = times.map((time, i) => ({ time, title: `C${i}` }));
          const idx = chapters.findLastIndex((c) => c.time <= playheadSec);
          const expected = idx < 0 ? undefined : idx;
          expect(chapterIndexAt(chapters, playheadSec)).toBe(expected);
        },
      ),
      { numRuns: 300 },
    );
  });
});
