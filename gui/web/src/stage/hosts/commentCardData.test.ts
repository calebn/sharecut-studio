import { describe, expect, it } from "vitest";
import { sampleComment } from "../../test/fixtures";
import { commentCardOf } from "./commentCardData";

describe("commentCardOf", () => {
  it("keeps the time of a comment at a point or a range", () => {
    const point = commentCardOf(
      sampleComment({ timeline_start: 42 }),
      false,
      600,
    );
    expect(point.at).toEqual({ start: 42, end: undefined });
    const range = commentCardOf(
      sampleComment({ timeline_start: 10, timeline_end: 20 }),
      false,
      600,
    );
    expect(range.at).toEqual({ start: 10, end: 20 });
  });

  it("shows a whole-episode note with no time", () => {
    const note = commentCardOf(
      sampleComment({ timeline_start: 0, timeline_end: 600 }),
      false,
      600,
    );
    expect(note.at).toBeUndefined();
  });

  it("keeps the time when the duration is unknown", () => {
    const note = commentCardOf(
      sampleComment({ timeline_start: 0, timeline_end: 600 }),
      false,
      Number.NaN,
    );
    expect(note.at).toEqual({ start: 0, end: 600 });
  });

  it("preserves audioRemoved, separates root/reply timeMentions, and keeps time when audio_removed", () => {
    const card = commentCardOf(
      sampleComment({
        timeline_start: 0,
        timeline_end: 600,
        audio_removed: true,
        body: "See 0:05",
        replies: [
          { id: "r1", author: "Sam", body: "And 0:10", created_at: "" },
        ],
        time_mentions: [
          {
            char_start: 4,
            char_end: 8,
            original_text: "0:05",
            reply_id: null,
            timeline_sec: 4,
          },
          {
            char_start: 4,
            char_end: 8,
            original_text: "0:10",
            reply_id: "r1",
            timeline_sec: 9,
          },
        ],
      }),
      false,
      600,
    );
    expect(card.audioRemoved).toBe(true);
    expect(card.at).toEqual({ start: 0, end: 600 });
    expect(card.timeMentions?.map((m) => m.original_text)).toEqual(["0:05"]);
    expect(card.replies[0]?.timeMentions?.map((m) => m.original_text)).toEqual([
      "0:10",
    ]);
  });
});
