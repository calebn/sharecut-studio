import { describe, expect, it } from "vitest";
import { recorderStory } from "./recorderLog";

describe("recorderStory", () => {
  it("tells when the page gave the sound up, and how long nothing had come", () => {
    const blob = (atMs: number, bytes = 900) => ({ atMs, bytes });
    const story = recorderStory({
      recorders: [
        {
          sound: true,
          startMs: 1000,
          stopMs: 21_100,
          blobs: [blob(3050, 40), blob(5100), blob(21_100)],
        },
        { sound: false, startMs: 21_300, blobs: [] },
        { sound: true, blobs: [] },
      ],
      contexts: [
        [
          { atMs: 10, state: "suspended" },
          { atMs: 60, state: "running" },
        ],
      ],
    });
    expect(story).toEqual([
      "recorder 1 with sound, 1.0 to 21.1 s, gave 3.0 s (40 B), 5.1 s (900 B), 21.1 s (900 B)",
      "recorder 2 without sound, 21.3 to ? s, gave nothing; the page gave up the sound of the one before, which had been quiet for 16.0 s",
      "recorder 3 with sound, ? to ? s, gave nothing",
      "audio context 1: suspended at 0.0 s, running at 0.1 s",
    ]);
  });
});
