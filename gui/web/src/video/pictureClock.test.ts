import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { bindPlaybackClock } from "../audio/playbackClock";
import { pictureMomentAt } from "./pictureClock";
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
