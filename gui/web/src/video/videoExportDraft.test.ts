import { describe, expect, it } from "vitest";
import type { SocialClipView } from "../types/project";
import {
  clipFileStem,
  extractSocialClipOptions,
  formatSocialPlayheadRange,
  outputNameReason,
  validateSocialClip,
  videoFileName,
} from "./videoExportDraft";

function clip(overrides: Partial<SocialClipView> = {}): SocialClipView {
  return {
    id: "clip-1",
    track_id: "trk-host",
    start: 10,
    end: 40,
    score: 0.9,
    title_suggestion: "Opening hook",
    approved: false,
    review_required: false,
    ...overrides,
  };
}

describe("videoExportDraft", () => {
  it("extracts valid social clips sorted approved-first then startSec, rejecting unsafe IDs and deduplicating", () => {
    const options = extractSocialClipOptions([
      clip({
        id: "clip-late",
        start: 45,
        end: 75,
        title_suggestion: "Late\n\u0000\u007f\u009b insight\tline",
        approved: false,
      }),
      clip({
        id: "clip-approved-b",
        start: 30,
        end: 55,
        title_suggestion: null,
        approved: true,
      }),
      clip({
        id: "clip-early",
        start: 5,
        end: 20,
        title_suggestion: "Early question",
        approved: false,
      }),
      clip({
        id: "clip-approved-a",
        start: 12,
        end: 36,
        title_suggestion: "Approved first",
        approved: true,
      }),
      // Duplicate ID with worse status/later span should be ignored after approved-first sort
      clip({
        id: "clip-approved-a",
        start: 90,
        end: 110,
        title_suggestion: "Duplicate unapproved",
        approved: false,
      }),
      // Invalid IDs (dot, traversal, leading dash, space, >80 chars, control chars) & invalid ranges
      clip({ id: "../escape", start: 1, end: 5 }),
      clip({ id: "clip.dot", start: 1, end: 5 }),
      clip({ id: "-leading-dash", start: 1, end: 5 }),
      clip({ id: "_leading-under", start: 1, end: 5 }),
      clip({ id: "bad\nid", start: 1, end: 5 }),
      clip({ id: "a".repeat(81), start: 1, end: 5 }),
      clip({ id: "", start: 1, end: 5 }),
      clip({ id: "bad-negative", start: -1, end: 5 }),
      clip({ id: "bad-zero-len", start: 10, end: 10 }),
      clip({ id: "bad-inverted", start: 20, end: 15 }),
      clip({ id: "bad-nan", start: Number.NaN, end: 15 }),
    ]);

    expect(options).toEqual([
      {
        id: "clip-approved-a",
        label: "Approved first",
        name: "Approved first",
        startSec: 12,
        endSec: 36,
        approved: true,
      },
      {
        id: "clip-approved-b",
        label: "Untitled clip",
        name: "Untitled clip",
        startSec: 30,
        endSec: 55,
        approved: true,
      },
      {
        id: "clip-early",
        label: "Early question",
        name: "Early question",
        startSec: 5,
        endSec: 20,
        approved: false,
      },
      {
        id: "clip-late",
        label: "Late insight line",
        name: "Late insight line",
        startSec: 45,
        endSec: 75,
        approved: false,
      },
    ]);

    expect(extractSocialClipOptions(null)).toEqual([]);
    expect(extractSocialClipOptions(undefined)).toEqual([]);
  });

  // The host names the files of all approved clips the same (tests/test_video_clips_export.py).
  it("names each clip's file after its title, and no two the same", () => {
    const titles = [
      "Crème brûlée, again",
      "CRÈME BRÛLÉE again",
      null,
      "Чай",
      `-_ ${"long ".repeat(30)}`,
      "  Two\nlines ",
      "",
      "c10 Tea",
      "Tea",
      "tea",
      "Con",
      "nul.",
      "con_file",
      "Straße",
      "Strasse",
      "COM¹",
    ];
    const options = extractSocialClipOptions(
      titles.map((title_suggestion, n) =>
        clip({
          id: `c${n + 1}`,
          start: n,
          end: n + 1,
          title_suggestion,
          approved: true,
        }),
      ),
    );
    expect(options.map(({ name }) => clipFileStem(name))).toEqual([
      "Crème-brûlée-again",
      "c2-CRÈME-BRÛLÉE-again",
      "Untitled-clip",
      "Чай",
      `${"long-".repeat(15)}long`,
      "Two-lines",
      "c7-Untitled-clip",
      "c10-Tea",
      "Tea",
      "2-c10-tea",
      "Con_file",
      "nul_file",
      "c13-con_file",
      "Straße",
      "c15-Strasse",
      "COM¹_file",
    ]);
  });

  it("formats playhead ranges safely with episode duration capping and end-of-timeline clamping", () => {
    // Standard unbounded range
    expect(formatSocialPlayheadRange(12.34)).toEqual({
      startText: "0:12.3",
      endText: "0:42.3",
    });

    // Normal range within episode duration
    expect(formatSocialPlayheadRange(10, 30, 120)).toEqual({
      startText: "0:10.0",
      endText: "0:40.0",
    });

    // Capped cleanly at episode duration
    expect(formatSocialPlayheadRange(45.2, 30, 60)).toEqual({
      startText: "0:45.2",
      endText: "1:00.0",
    });

    // Playhead at or past episode duration pulls start back cleanly so end > start
    expect(formatSocialPlayheadRange(60, 30, 60)).toEqual({
      startText: "0:30.0",
      endText: "1:00.0",
    });
    expect(formatSocialPlayheadRange(95, 30, 60)).toEqual({
      startText: "0:30.0",
      endText: "1:00.0",
    });

    // Short episode shorter than default duration
    expect(formatSocialPlayheadRange(25, 30, 18.5)).toEqual({
      startText: "0:00.0",
      endText: "0:18.5",
    });

    // Near very end (still < cap) keeps positive range
    expect(formatSocialPlayheadRange(59.9, 30, 60)).toEqual({
      startText: "0:59.9",
      endText: "1:00.0",
    });

    // Non-finite and negative inputs fall back cleanly
    expect(formatSocialPlayheadRange(-4, Number.NaN, 60)).toEqual({
      startText: "0:00.0",
      endText: "0:30.0",
    });
    expect(formatSocialPlayheadRange(Number.NaN, 15, null)).toEqual({
      startText: "0:00.0",
      endText: "0:15.0",
    });
  });

  it("names a clip's file so that two ideas never share one", () => {
    const clip = (id: string, start: number, title_suggestion: string) => ({
      id,
      track_id: "t",
      start,
      end: start + 9,
      score: 1,
      title_suggestion,
      approved: false,
      review_required: false,
    });
    const names = extractSocialClipOptions([
      clip("c1", 1, "Best hook!"),
      clip("c2", 20, "Best  Hook"),
      clip("c3", 40, "Лучшее"),
    ]).map(({ name }) => [name, clipFileStem(name)]);
    expect(names).toEqual([
      ["Best hook!", "Best-hook"],
      ["c2 Best Hook", "c2-Best-Hook"],
      ["Лучшее", "Лучшее"],
    ]);
    expect(clipFileStem("Café, day 2")).toBe("Café-day-2");
    expect(clipFileStem("हिन्दी क्लिप 1️⃣")).toBe("हिन्दी-क्लिप-1");
    expect(clipFileStem("🎉!")).toBe("");
    expect(clipFileStem("v1.2 - hook")).toBe("v1-2---hook");
    expect(clipFileStem("好".repeat(99))).toHaveLength(53);
    expect(clipFileStem("x".repeat(99))).toHaveLength(80);
  });

  it("checks a clip's name and times against the episode", () => {
    const check = (
      socialClipName: string,
      socialStartText: string,
      socialEndText: string,
      episodeSec = 1800.04,
    ) =>
      validateSocialClip(
        { socialClipName, socialStartText, socialEndText },
        episodeSec,
      );
    expect(check("Best hook", "10:00", "10:30.5")).toEqual({
      ok: true,
      clipId: "Best-hook",
      startSec: 600,
      endSec: 630.5,
    });
    // The field shows the end of the episode rounded up.
    expect(check("a", "0", "30:00.1")).toMatchObject({ endSec: 1800.04 });
    const reason = (...given: Parameters<typeof check>) => {
      const answer = check(...given);
      return answer.ok ? null : answer.reason;
    };
    expect(reason(" ", "0", "5")).toBe("Give the clip a name.");
    expect(reason("🎉", "0", "5")).toBe(
      "The clip name names its file, so it needs a letter or a number.",
    );
    expect(reason("a", "soon", "5")).toBe(
      "Start needs a time. Type it like 1:30.5, or in seconds.",
    );
    expect(reason("a", "5", "5")).toBe("The end has to be after the start.");
    expect(reason("a", "0", "31:00")).toBe("The episode is only 30:00 long.");
  });

  it("takes a plain file name for the episode, with or without .mp4", () => {
    expect(videoFileName("Episode 12")).toBe("Episode 12.mp4");
    expect(videoFileName("final.MP4")).toBe("final.MP4");
    expect(outputNameReason("  ")).toBeNull();
    expect(outputNameReason("Episode 12.mp4")).toBeNull();
    expect(outputNameReason("a/b")).toBe("Use a file name without /, \\ or :.");
    expect(outputNameReason("Ep3: The pilot")).toBe(
      "Use a file name without /, \\ or :.",
    );
    expect(outputNameReason("~ann")).toBe("Don't start the file name with ~.");
    expect(outputNameReason(".x")).toBe(
      "Don't start the file name with a dot.",
    );
  });
});
