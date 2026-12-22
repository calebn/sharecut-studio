import { afterEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { attachVideoElementClockSync } from "./videoElementSync";

/** A `<video>` that takes until `land()` to finish a seek, as a browser does. */
function slowVideo(durationSec: number) {
  const video = document.createElement("video");
  let current = 0;
  let seeking = false;
  const seeks: number[] = [];
  Object.defineProperties(video, {
    duration: { value: durationSec },
    paused: { value: true },
    seeking: { get: () => seeking },
    currentTime: {
      get: () => current,
      set: (sec: number) => {
        seeks.push(sec);
        current = Math.min(sec, durationSec);
        seeking = true;
      },
    },
  });
  vi.spyOn(video, "pause").mockReturnValue();
  const land = () => {
    seeking = false;
    video.dispatchEvent(new Event("seeked"));
  };
  return { video, seeks, land };
}

describe("attachVideoElementClockSync while paused", () => {
  afterEach(() => useDawStore.setState({ playheadSec: 0, isPlaying: false }));

  it("lets a seek finish during a drag, then goes to the latest moment", () => {
    useDawStore.setState({ playheadSec: 0, isPlaying: false });
    const { video, seeks, land } = slowVideo(10);
    const detach = attachVideoElementClockSync(video, { segmentStartSec: 0 });
    for (const playheadSec of [1, 2, 3, 4]) {
      useDawStore.setState({ playheadSec });
    }
    expect(seeks).toEqual([1]);
    land();
    expect(seeks).toEqual([1, 4]);
    land();
    expect(seeks).toEqual([1, 4]);
    detach();
  });

  it("asks once for a moment past the end of a file that came out short", () => {
    useDawStore.setState({ playheadSec: 13.45, isPlaying: false });
    const { video, seeks, land } = slowVideo(3.4);
    const detach = attachVideoElementClockSync(video, {
      segmentStartSec: 10,
      segmentEndSec: 13.5,
    });
    for (let landing = 0; landing < 3 && video.seeking; landing += 1) land();
    expect(seeks).toHaveLength(1);
    expect(video.currentTime).toBeCloseTo(3.4, 5);
    detach();
  });

  it.each([
    { playheadSec: 13.4, mediaStartSec: 3, mediaRate: 1 },
    { playheadSec: 10.2, mediaStartSec: 7, mediaRate: 0 },
  ])(
    "asks once for a stretch that ends past a short file ($mediaRate)",
    (at) => {
      const { playheadSec, ...media } = at;
      useDawStore.setState({ playheadSec, isPlaying: false });
      const { video, seeks, land } = slowVideo(6);
      const detach = attachVideoElementClockSync(video, {
        segmentStartSec: 10,
        segmentEndSec: 13.5,
        ...media,
      });
      for (let landing = 0; landing < 3 && video.seeking; landing += 1) land();
      expect(seeks).toHaveLength(1);
      expect(video.currentTime).toBeCloseTo(6, 5);
      detach();
    },
  );
});

describe("attachVideoElementClockSync while playing", () => {
  afterEach(() => useDawStore.setState({ playheadSec: 0, isPlaying: false }));

  it("plays at the rate the show runs the file, and holds one frame at rate 0", () => {
    useDawStore.setState({ playheadSec: 8, isPlaying: true });
    const { video, seeks } = slowVideo(60);
    const play = vi.spyOn(video, "play").mockResolvedValue();
    const at = (rate: number) =>
      attachVideoElementClockSync(video, {
        segmentStartSec: 0,
        fileTimeAt: () => ({ sec: 20, rate }),
      });
    at(1.5)();
    expect(seeks).toEqual([20]);
    expect(play).toHaveBeenCalledOnce();

    const detach = at(1.5);
    expect(video.playbackRate).toBe(1.5);
    detach();
    play.mockClear();
    at(0)();
    expect(play).not.toHaveBeenCalled();
    expect(video.playbackRate).toBe(1);
  });

  it("stays on the last frame of a file that ran out", () => {
    useDawStore.setState({ playheadSec: 3.5, isPlaying: true });
    const { video } = slowVideo(3.4);
    Object.defineProperty(video, "ended", { value: true });
    video.currentTime = 3.4;
    const play = vi.spyOn(video, "play").mockResolvedValue();
    attachVideoElementClockSync(video, {
      segmentStartSec: 0,
      segmentEndSec: 4,
    })();
    expect(play).not.toHaveBeenCalled();
  });
});
