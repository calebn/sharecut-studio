import { describe, expect, it } from "vitest";
import {
  hasVerifiedTimeMentions,
  splitCommentText,
} from "./commentTimeMentions";

describe("splitCommentText", () => {
  it("finds a time after an emoji, which the host counts as one character", () => {
    const mention = {
      char_start: 6,
      char_end: 10,
      original_text: "0:05",
      timeline_sec: 5,
      audio_removed: false,
    };
    expect(splitCommentText("😂 cut 0:05!", [mention])).toEqual([
      { kind: "text", text: "😂 cut " },
      { kind: "mention", mention },
      { kind: "text", text: "!" },
    ]);
  });

  it("splits plain text and verified mentions sorted by char_start", () => {
    const text = "Compare 1:05 with 0:12 here";
    const parts = splitCommentText(text, [
      {
        char_start: 18,
        char_end: 22,
        original_text: "0:12",
        timeline_sec: 10,
        audio_removed: false,
      },
      {
        char_start: 8,
        char_end: 12,
        original_text: "1:05",
        timeline_sec: 63,
        audio_removed: false,
      },
    ]);
    expect(parts).toEqual([
      { kind: "text", text: "Compare " },
      {
        kind: "mention",
        mention: expect.objectContaining({
          original_text: "1:05",
          timeline_sec: 63,
        }),
      },
      { kind: "text", text: " with " },
      {
        kind: "mention",
        mention: expect.objectContaining({
          original_text: "0:12",
          timeline_sec: 10,
        }),
      },
      { kind: "text", text: " here" },
    ]);
    expect(
      hasVerifiedTimeMentions(text, [
        {
          char_start: 8,
          char_end: 12,
          original_text: "1:05",
          timeline_sec: 63,
        },
      ]),
    ).toBe(true);
  });

  it("ignores mismatched, out-of-bounds, overlapping, or invalid mentions", () => {
    const text = "Check 0:05 and 0:10";
    const parts = splitCommentText(text, [
      {
        char_start: 6,
        char_end: 10,
        original_text: "0:05",
        timeline_sec: 5,
      },
      {
        char_start: 8,
        char_end: 12,
        original_text: "05 a",
        timeline_sec: 5,
      },
      {
        char_start: 15,
        char_end: 19,
        original_text: "9:99",
        timeline_sec: 599,
      },
      {
        char_start: 0,
        char_end: 50,
        original_text: "Check",
        timeline_sec: 1,
      },
    ]);
    expect(parts).toEqual([
      { kind: "text", text: "Check " },
      {
        kind: "mention",
        mention: expect.objectContaining({
          original_text: "0:05",
          timeline_sec: 5,
        }),
      },
      { kind: "text", text: " and 0:10" },
    ]);
  });

  it("returns empty array for empty text and plain text when no mentions verify", () => {
    expect(splitCommentText("")).toEqual([]);
    const text = "No mentions";
    expect(
      hasVerifiedTimeMentions(text, [
        {
          char_start: 0,
          char_end: 2,
          original_text: "1:00",
          timeline_sec: 60,
        },
      ]),
    ).toBe(false);
    expect(splitCommentText(text)).toEqual([{ kind: "text", text }]);
  });
});
