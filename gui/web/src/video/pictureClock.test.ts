import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { bindPlaybackClock } from "../audio/playbackClock";
import { previewPlaces } from "../audio/previewPicture";
import { pictureMomentAt, pictureRuns } from "./pictureClock";
import { setPictureNudgeMs } from "./pictureNudge";

const HEADPHONES = { baseLatency: 0.05, outputLatency: 0.25 } as AudioContext;

function at(
  playheadSec: number,
  over: Partial<Parameters<typeof pictureMomentAt>[0]> = {},
) {
  return pictureMomentAt({
    playheadSec,
    isPlaying: true,
    playbackRate: 1,
    playheadSeekRevision: 0,
    project: null,
    ...over,
  }).sec;
}

describe("pictureMomentAt", () => {
  let unbind = () => {};
  beforeEach(() => {
    localStorage.clear();
    at(0, { isPlaying: false });
    unbind = bindPlaybackClock(
      () => null,
      () => HEADPHONES,
    );
  });
  afterEach(() => unbind());

  it("is the playhead while paused, also with a nudge", () => {
    setPictureNudgeMs(200);
    expect(at(8, { isPlaying: false })).toBe(8);
  });

  it("follows the sound out of the speakers, by more at a faster speed", () => {
    at(10);
    expect(at(11)).toBeCloseTo(10.7, 6);
    expect(at(12, { playbackRate: 2 })).toBeCloseTo(11.4, 6);
  });

  it("adds the person's nudge", () => {
    setPictureNudgeMs(100);
    at(10);
    expect(at(11)).toBeCloseTo(10.8, 6);
  });

  it("waits at the start instead of stepping back to before it", () => {
    at(10, { isPlaying: false });
    // The first tick is already past the start.
    expect(at(10.02)).toBe(10);
    expect(at(10.2)).toBe(10);
    expect(at(10.4)).toBeCloseTo(10.1, 6);
  });

  it("ends with the show where the picture runs ahead", () => {
    unbind();
    setPictureNudgeMs(500);
    const project = { timeline_duration_sec: 20 } as Parameters<
      typeof pictureMomentAt
    >[0]["project"];
    at(18, { project });
    expect(at(19, { project })).toBeCloseTo(19.5, 6);
    expect(at(19.8, { project })).toBe(20);
    expect(at(20.05, { project })).toBe(20.05);
  });

  it("goes on when two readings of the clock come out of order", () => {
    at(10);
    at(11);
    expect(at(10.995)).toBeCloseTo(10.695, 6);
  });

  it("waits again after a seek and a jump back", () => {
    at(10);
    at(11);
    expect(at(30, { playheadSeekRevision: 1 })).toBe(30);
    expect(at(31, { playheadSeekRevision: 1 })).toBeCloseTo(30.7, 6);
    expect(at(28, { playheadSeekRevision: 1 })).toBe(28);
    expect(at(28.1, { playheadSeekRevision: 1 })).toBe(28);
  });

  it("follows from the other side in reverse", () => {
    const back = { playbackRate: -1 };
    expect(at(10, back)).toBe(10);
    expect(at(9.9, back)).toBe(10);
    expect(at(9, back)).toBeCloseTo(9.3, 6);
  });

  it("is the playhead where the player's delay is unknown", () => {
    unbind();
    at(10);
    expect(at(11)).toBe(11);
  });
});

describe("the picture of a suggestion's before and after", () => {
  /** 2 to 2.6 s is cut, heard from 1.5 s, in a file as the server describes it. */
  const file = (over: Record<string, string>) => {
    const values: Record<string, string> = {
      Mode: "suggested",
      "Start-Sec": "1.500",
      "End-Sec": "3.400",
      "Edit-Start-Sec": "2.000",
      "Edit-End-Sec": "2.600",
      "Suggested-At-Sec": "0.000",
      "Shift-Sec": "-0.600",
      ...over,
    };
    const headers = new Headers();
    for (const [name, value] of Object.entries(values))
      headers.set(`X-Preview-${name}`, value);
    return previewPlaces(headers);
  };
  const hear = (
    places: ReturnType<typeof file>,
    sec: number,
    over: Partial<Parameters<typeof pictureMomentAt>[0]> = {},
  ) =>
    pictureMomentAt({
      playheadSec: 90,
      isPlaying: false,
      playbackRate: 2,
      playheadSeekRevision: 0,
      project: null,
      sourcePreviewPositionSec: sec,
      sourcePreview: {
        ownerId: "pending:cut",
        media: { kind: "rendered", url: "blob:x" },
        projectEpoch: 0,
        startSec: 0,
        endSec: 9,
        generation: 1,
        playing: true,
        places,
      },
      ...over,
    });
  const secs = (places: ReturnType<typeof file>, at: number[]) =>
    at.map((sec) => Number(hear(places, sec).sec.toFixed(3)));

  beforeEach(() => localStorage.clear());

  it("plays before straight through, at its own speed", () => {
    const before = file({ Mode: "current", "End-Sec": "3.100" });
    expect(secs(before, [0, 0.5, 1.6])).toEqual([1.5, 2, 3.1]);
  });

  it("skips what the cut takes out after it", () => {
    expect(secs(file({}), [0, 0.499, 0.5, 1])).toEqual([1.5, 1.999, 2.6, 3.1]);
  });

  it("stands still for the pause a cut puts in", () => {
    const paced = file({ "Shift-Sec": "0.300" });
    expect(secs(paced, [0.499, 0.5, 1.3, 1.4, 1.9])).toEqual([
      1.999, 2, 2, 2.6, 3.1,
    ]);
    expect(hear(paced, 1).waits).toBe(true);
    expect(hear(paced, 1.5).waits).toBe(false);
  });

  it("goes straight through an edit that moves nothing", () => {
    expect(secs(file({ "Shift-Sec": "0.001" }), [0, 0.8, 1.6])).toEqual([
      1.5, 2.3, 3.1,
    ]);
  });

  it("plays both sides of an A/B file, still in the gap between them", () => {
    const both = file({
      Mode: "ab",
      "End-Sec": "3.100",
      "Suggested-At-Sec": "2.000",
    });
    expect(secs(both, [0, 1.5, 1.7, 1.99, 2, 2.5, 3])).toEqual([
      1.5, 3, 3.1, 3.1, 1.5, 2.6, 3.1,
    ]);
  });

  it("follows the sound out of the speakers across the join", () => {
    const unbind = bindPlaybackClock(
      () => null,
      () => HEADPHONES,
    );
    expect(hear(file({}), 0.1)).toEqual({ sec: 1.5, waits: true });
    expect(hear(file({}), 0.7).sec).toBeCloseTo(1.9, 6);
    expect(hear(file({}), 0.9).sec).toBeCloseTo(2.7, 6);
    unbind();
  });

  it("stays at the playhead without a place, and once the preview stops", () => {
    expect(hear(undefined, 1).sec).toBe(90);
    expect(hear(file({ "Shift-Sec": "" }), 1).sec).toBe(90);
    const stopped = { sourcePreview: null };
    expect(hear(file({}), 1, stopped).sec).toBe(90);
    expect(pictureRuns({ isPlaying: false, ...stopped })).toBe(false);
  });
});
