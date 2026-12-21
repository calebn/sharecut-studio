import { describe, expect, it } from "vitest";
import type { SocialClipView } from "../types/project";
import {
  extractSocialClipOptions,
  formatSocialPlayheadRange,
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
        startSec: 12,
        endSec: 36,
        approved: true,
      },
      {
        id: "clip-approved-b",
        label: "clip-approved-b",
        startSec: 30,
        endSec: 55,
        approved: true,
      },
      {
        id: "clip-early",
        label: "Early question",
        startSec: 5,
        endSec: 20,
        approved: false,
      },
      {
        id: "clip-late",
        label: "Late insight line",
        startSec: 45,
        endSec: 75,
        approved: false,
      },
    ]);

    expect(extractSocialClipOptions(null)).toEqual([]);
    expect(extractSocialClipOptions(undefined)).toEqual([]);
  });

  it("formats playhead ranges safely with episode duration capping and end-of-timeline clamping", () => {
    // Standard unbounded range
    expect(formatSocialPlayheadRange(12.34)).toEqual({
      startText: "12.3",
      endText: "42.3",
    });

    // Normal range within episode duration
    expect(formatSocialPlayheadRange(10, 30, 120)).toEqual({
      startText: "10.0",
      endText: "40.0",
    });

    // Capped cleanly at episode duration
    expect(formatSocialPlayheadRange(45.2, 30, 60)).toEqual({
      startText: "45.2",
      endText: "60.0",
    });

    // Playhead at or past episode duration pulls start back cleanly so end > start
    expect(formatSocialPlayheadRange(60, 30, 60)).toEqual({
      startText: "30.0",
      endText: "60.0",
    });
    expect(formatSocialPlayheadRange(95, 30, 60)).toEqual({
      startText: "30.0",
      endText: "60.0",
    });

    // Short episode shorter than default duration
    expect(formatSocialPlayheadRange(25, 30, 18.5)).toEqual({
      startText: "0.0",
      endText: "18.5",
    });

    // Near very end (still < cap) keeps positive range
    expect(formatSocialPlayheadRange(59.9, 30, 60)).toEqual({
      startText: "59.9",
      endText: "60.0",
    });

    // Non-finite and negative inputs fall back cleanly
    expect(formatSocialPlayheadRange(-4, Number.NaN, 60)).toEqual({
      startText: "0.0",
      endText: "30.0",
    });
    expect(formatSocialPlayheadRange(Number.NaN, 15, null)).toEqual({
      startText: "0.0",
      endText: "15.0",
    });
  });
});
