import { describe, expect, it } from "vitest";
import { cutTimeline } from "../test/videoMonitorFixtures";
import {
  fileSecOf,
  fileTimeAt,
  nearestFileSec,
  nearestShowSec,
  nextFileAt,
  shownFileAt,
} from "./cameraTimeline";

const timeline = cutTimeline();
const unsynced = cutTimeline({ synced: false, spans: [] });

describe("fileTimeAt", () => {
  it.each([
    [0, "fp-cam-a", 3],
    [9.5, "fp-cam-a", 12.5],
    [10, "fp-cam-a", 43],
    [25, "fp-cam-a-2", 5],
    [30, "fp-cam-a-2", 10],
    // A lip offset past the end of the show holds the last frame.
    [30.15, "fp-cam-a-2", 10],
  ])("reads show second %s from %s at %s", (showSec, quickFp, sec) => {
    expect(fileTimeAt(timeline, showSec)).toMatchObject({ quickFp, sec });
  });

  it.each([-1, 15, 19.9, 30.2])("has no picture at %s", (showSec) => {
    expect(fileTimeAt(timeline, showSec)).toBeNull();
  });

  it("runs a held frame and a sped-up span at their own rate", () => {
    const held = cutTimeline({ spans: [[0, 5, 0, 8, 0]] });
    expect(fileTimeAt(held, 4)).toMatchObject({ sec: 8, rate: 0 });
    const fast = cutTimeline({ spans: [[0, 5, 0, 8, 2]] });
    expect(fileTimeAt(fast, 4)).toMatchObject({ sec: 16, rate: 2 });
  });

  it("runs the first file with the show until the camera is synced", () => {
    expect(fileTimeAt(unsynced, 7)).toEqual({
      quickFp: "fp-cam-a",
      sec: 7,
      rate: 1,
    });
  });
});

describe("nearest seconds", () => {
  it("maps between the show and the file, and to the closest used second", () => {
    expect(nearestFileSec(timeline, "fp-cam-a", 12)).toBe(45);
    expect(nearestFileSec(timeline, "fp-cam-a", 18)).toBe(48);
    expect(nearestFileSec(timeline, "fp-cam-a-2", 12)).toBe(0);
    expect(nearestShowSec(timeline, "fp-cam-a", 45, 0)).toBe(12);
    // The cut took file seconds 13 to 43 out.
    expect(nearestShowSec(timeline, "fp-cam-a", 14, 0)).toBe(9.99);
    expect(nearestShowSec(timeline, "fp-cam-a", 42, 0)).toBe(10);
    expect(nearestShowSec(timeline, "fp-cam-a", 100, 0)).toBe(14.99);
  });

  it.each([14, 42, 100])(
    "always lands on a picture of the file, at %s",
    (sec) => {
      const showSec = nearestShowSec(timeline, "fp-cam-a", sec, 0);
      expect(fileTimeAt(timeline, showSec)?.quickFp).toBe("fp-cam-a");
    },
  );

  it("steps over a part that was cut out", () => {
    expect(nearestShowSec(timeline, "fp-cam-a", 14, 9.9, 1)).toBe(10);
    expect(nearestShowSec(timeline, "fp-cam-a", 42, 10, -1)).toBe(9.99);
    // Nothing is left on that side.
    expect(nearestShowSec(timeline, "fp-cam-a", 100, 12, 1)).toBe(14.99);
  });

  it("stays in the use of the footage that is playing", () => {
    // A cold open that the show plays again later.
    const twice = cutTimeline({
      spans: [
        [0, 10, 0, 40, 1],
        [10, 70, 0, 0, 1],
      ],
    });
    expect(nearestShowSec(twice, "fp-cam-a", 45, 55)).toBe(55);
    expect(nearestShowSec(twice, "fp-cam-a", 45, 3)).toBe(5);
  });

  it("goes to the start of a held frame", () => {
    const held = cutTimeline({ spans: [[2, 5, 0, 8, 0]] });
    expect(nearestShowSec(held, "fp-cam-a", 9, 0)).toBe(2);
  });

  it("stays at 0 for a file the show never uses", () => {
    expect(nearestFileSec(timeline, "fp-other", 12)).toBe(0);
    expect(nearestShowSec(timeline, "fp-other", 12, 0)).toBe(0);
  });

  it("keeps the second of a camera that is not synced", () => {
    expect(nearestFileSec(unsynced, "fp-cam-a", 12)).toBe(12);
    expect(nearestShowSec(unsynced, "fp-cam-a", 12, 0)).toBe(12);
  });

  it("finds the camera that holds a file", () => {
    const timelines = { "cam-a": timeline };
    expect(fileSecOf(timelines, "fp-cam-a-2", 25)).toBe(5);
    expect(fileSecOf(timelines, "fp-other", 25)).toBe(25);
    expect(fileSecOf(null, "fp-cam-a", 25)).toBe(25);
  });
});

describe("shownFileAt", () => {
  it.each([
    [0, "fp-cam-a"],
    [17, "fp-cam-a"],
    [20, "fp-cam-a-2"],
    [40, "fp-cam-a-2"],
  ])("names the file at or before %s", (showSec, quickFp) => {
    expect(shownFileAt(timeline, showSec)).toBe(quickFp);
  });

  it("names the first file before the first picture and without spans", () => {
    expect(shownFileAt(cutTimeline({ spans: [[5, 9, 1, 0, 1]] }), 0)).toBe(
      "fp-cam-a-2",
    );
    expect(shownFileAt(unsynced, 7)).toBe("fp-cam-a");
  });
});

describe("nextFileAt", () => {
  const files = ["a", "b"];
  const spans = [
    [5, 10, 0, 0, 1],
    [10, 15, 0, 40, 1],
    [20, 30, 1, 0, 1],
    [30, 40, 0, 60, 1],
  ] as const;
  it.each([
    [0, "b"],
    [12, "b"],
    [17, "b"],
    [20, "a"],
    [30, null],
  ])("names the file after the one at %s", (showSec, quickFp) => {
    const timeline = cutTimeline({
      files,
      spans: spans.map((span) => [...span]),
    });
    expect(nextFileAt(timeline, showSec)).toBe(quickFp);
  });

  it("names none for a camera that is not synced", () => {
    expect(nextFileAt(unsynced, 7)).toBeNull();
  });
});
