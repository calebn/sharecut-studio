import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { bindPlaybackClock } from "../audio/playbackClock";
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
    paused: { value: true, configurable: true },
    seeking: { get: () => seeking },
    currentTime: {
      configurable: true,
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

describe("attachVideoElementClockSync at other speeds", () => {
  afterEach(() =>
    useDawStore.setState({ playheadSec: 0, isPlaying: false, playbackRate: 1 }),
  );

  it("runs the picture at the speed of the sound", () => {
    useDawStore.setState({ playheadSec: 2, isPlaying: true, playbackRate: 2 });
    const { video } = slowVideo(10);
    const play = vi.spyOn(video, "play").mockResolvedValue();
    const detach = attachVideoElementClockSync(video, { segmentStartSec: 0 });
    expect(play).toHaveBeenCalled();
    expect(video.playbackRate).toBeCloseTo(2, 1);
    detach();
    expect(video.playbackRate).toBe(1);
  });

  it("steps back from frame to frame in reverse", () => {
    useDawStore.setState({ playheadSec: 5, isPlaying: true, playbackRate: -1 });
    const { video, seeks, land } = slowVideo(10);
    const play = vi.spyOn(video, "play").mockResolvedValue();
    const detach = attachVideoElementClockSync(video, { segmentStartSec: 0 });
    land();
    useDawStore.setState({ playheadSec: 4 });
    expect(seeks).toEqual([5, 4]);
    expect(play).not.toHaveBeenCalled();
    expect(video.playbackRate).toBe(1);
    detach();
  });
});

/** A `<video>` that plays and lands its seeks at once. */
function runningVideo(durationSec: number) {
  const video = document.createElement("video");
  const seeks: number[] = [];
  let current = 0;
  let paused = true;
  Object.defineProperties(video, {
    duration: { value: durationSec },
    paused: { get: () => paused },
    currentTime: {
      get: () => current,
      set: (sec: number) => {
        seeks.push(sec);
        current = sec;
      },
    },
  });
  vi.spyOn(video, "play").mockImplementation(async () => {
    paused = false;
  });
  vi.spyOn(video, "pause").mockImplementation(() => {
    paused = true;
  });
  const tick = (sec: number) => {
    if (!paused) current += sec * video.playbackRate;
  };
  return { video, seeks, tick };
}

describe("attachVideoElementClockSync on slow headphones", () => {
  const DELAY_SEC = 0.3;
  let unbind = () => {};
  beforeEach(() => {
    unbind = bindPlaybackClock(
      () => null,
      () => ({ outputLatency: DELAY_SEC }) as AudioContext,
    );
  });
  afterEach(() => {
    unbind();
    useDawStore.setState({ playheadSec: 0, isPlaying: false, playbackRate: 1 });
  });

  it.each([1, 2])(
    "stands still until the sound arrives, then stays with it at %sx",
    (playbackRate) => {
      useDawStore.setState({ playheadSec: 10, isPlaying: false, playbackRate });
      const { video, seeks, tick } = runningVideo(60);
      const detach = attachVideoElementClockSync(video, { segmentStartSec: 0 });
      expect(seeks).toEqual([10]);
      const step = 1 / 60;
      for (let at = step; at < 3; at += step) {
        tick(step);
        useDawStore.setState({
          playheadSec: 10 + at * playbackRate,
          isPlaying: true,
        });
        const heardSec = 10 + (at - DELAY_SEC) * playbackRate;
        expect(
          Math.abs(video.currentTime - Math.max(10, heardSec)),
        ).toBeLessThan(0.1);
      }
      // Not one jump after the first.
      expect(seeks).toEqual([10]);
      expect(video.paused).toBe(false);
      detach();
    },
  );

  it("asks which output is in use, for the figure kept for it", async () => {
    const enumerateDevices = vi.fn(async () => []);
    vi.stubGlobal("navigator", { mediaDevices: { enumerateDevices } });
    const { video } = runningVideo(10);
    const detach = attachVideoElementClockSync(video, { segmentStartSec: 0 });
    expect(enumerateDevices).toHaveBeenCalledOnce();
    detach();
    vi.unstubAllGlobals();
  });
});

describe("attachVideoElementClockSync while a suggestion's after side plays", () => {
  const at = (sec: number, playing = true) =>
    useDawStore
      .getState()
      .updateSourcePreview("cut", generation(), sec, !playing);
  const generation = () =>
    useDawStore.getState().sourcePreview?.generation ?? -1;

  afterEach(() => useDawStore.getState().releaseSourcePreview("cut"));

  it("runs with it, jumps over the cut, and goes back to the playhead", () => {
    useDawStore.setState({ playheadSec: 9, isPlaying: false });
    const { video, seeks, land } = slowVideo(10);
    let paused = true;
    Object.defineProperty(video, "paused", { get: () => paused });
    vi.spyOn(video, "play").mockImplementation(async () => {
      paused = false;
    });
    vi.spyOn(video, "pause").mockImplementation(() => {
      paused = true;
    });
    const detach = attachVideoElementClockSync(video, { segmentStartSec: 0 });
    land();
    useDawStore.getState().beginSourcePreview({
      ownerId: "cut",
      media: { kind: "rendered", url: "blob:x" },
      startSec: 0,
      endSec: 4,
      places: [
        { atSec: 0, showSec: 2 },
        { atSec: 1, showSec: 6 },
      ],
    });
    expect(video.currentTime).toBeCloseTo(2, 5);
    expect(paused).toBe(false);
    land();
    at(1.5);
    expect(video.currentTime).toBeCloseTo(6.5, 5);
    land();
    at(2, false);
    expect(paused).toBe(true);
    expect(seeks.at(-1)).toBeCloseTo(9, 5);
    detach();
  });

  it.each([
    [undefined, [9]],
    [[{ atSec: 0, showSec: 2 }], [9, 2, 9]],
  ])(
    "takes over from a show that plays, and stands at the playhead after it (%j)",
    (places, jumps) => {
      useDawStore.setState({ playheadSec: 9, isPlaying: true });
      const { video, seeks, land } = slowVideo(10);
      let paused = true;
      let current = 0;
      Object.defineProperties(video, {
        paused: { get: () => paused },
        currentTime: {
          get: () => current,
          set: (sec: number) => {
            seeks.push(Math.round(sec * 100) / 100);
            current = sec;
          },
        },
      });
      vi.spyOn(video, "play").mockImplementation(async () => {
        paused = false;
      });
      vi.spyOn(video, "pause").mockImplementation(() => {
        paused = true;
      });
      const detach = attachVideoElementClockSync(video, { segmentStartSec: 0 });
      land();
      useDawStore.getState().beginSourcePreview({
        ownerId: "cut",
        media: { kind: "rendered", url: "blob:x" },
        startSec: 0,
        endSec: 4,
        places,
      });
      expect(paused).toBe(places === undefined);
      for (let sec = 0.1; sec < 1; sec += 0.1) {
        if (!paused) current += 0.1;
        at(sec);
      }
      at(1, false);
      expect(paused).toBe(true);
      expect(seeks).toEqual(jumps);
      detach();
      useDawStore.setState({ isPlaying: false });
    },
  );
});
