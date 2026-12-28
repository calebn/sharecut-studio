import { act, fireEvent, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { CameraMonitorState } from "../hooks/useVideoMonitor";
import { useDawStore } from "../state/dawStore";
import {
  cutTimeline,
  videoCamera,
  videoManifest,
} from "../test/videoMonitorFixtures";
import { VideoMonitorSlotMedia } from "./VideoMonitorSlotMedia";

function stubMediaElement(
  video: HTMLVideoElement,
  initial: { currentTime?: number; paused?: boolean } = {},
) {
  let paused = initial.paused ?? true;
  let currentTime = initial.currentTime ?? 0;
  const playSpy = vi.fn(async () => {
    paused = false;
  });
  const pauseSpy = vi.fn(() => {
    paused = true;
  });

  Object.defineProperty(video, "paused", {
    configurable: true,
    get: () => paused,
  });
  Object.defineProperty(video, "currentTime", {
    configurable: true,
    get: () => currentTime,
    set: (value: number) => {
      currentTime = value;
    },
  });
  Object.defineProperty(video, "play", {
    configurable: true,
    value: playSpy,
  });
  Object.defineProperty(video, "pause", {
    configurable: true,
    value: pauseSpy,
  });

  return {
    playSpy,
    pauseSpy,
    readTime: () => currentTime,
    isPaused: () => paused,
  };
}

describe("VideoMonitorSlotMedia", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    useDawStore.setState({ playheadSec: 0, isPlaying: false });
  });

  it("renders decorative <img> for stills without subscribing to the store and recovers on URL change", () => {
    const subscribeSpy = vi.spyOn(useDawStore, "subscribe");
    const { container, rerender } = render(
      <VideoMonitorSlotMedia
        surface={{
          kind: "still",
          url: "/api/video/assets/fp-cam-a/stills/fp-cam-a/1000.jpg",
          assetKey: "stills/fp-cam-a/1000.jpg",
          ptsMs: 1000,
        }}
        fit="contain"
      />,
    );

    const img = container.querySelector("img");
    expect(img).not.toBeNull();
    expect(img).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/stills/fp-cam-a/1000.jpg",
    );
    expect(img).toHaveAttribute("alt", "");
    expect(img).toHaveAttribute("data-fit", "contain");
    expect(subscribeSpy).not.toHaveBeenCalled();

    // Error hides broken image fallback cleanly.
    fireEvent.error(img as HTMLImageElement);
    expect(container).toBeEmptyDOMElement();

    // Switching URL recovers cleanly.
    rerender(
      <VideoMonitorSlotMedia
        surface={{
          kind: "still",
          url: "/api/video/assets/fp-cam-a/stills/fp-cam-a/2000.jpg",
          assetKey: "stills/fp-cam-a/2000.jpg",
          ptsMs: 2000,
        }}
        fit="cover"
      />,
    );
    expect(container.querySelector("img")).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/stills/fp-cam-a/2000.jpg",
    );
  });

  it("syncs <video> imperatively via store subscription with zero re-renders and resets playbackRate on cleanup", () => {
    useDawStore.setState({ playheadSec: 65, isPlaying: false });
    let renders = 0;

    function Probe() {
      renders += 1;
      return (
        <VideoMonitorSlotMedia
          surface={{
            kind: "video",
            url: "/api/video/assets/fp-cam-a/proxies/fp-cam-a/540p/0001.mp4",
            assetKey: "proxies/fp-cam-a/540p/0001.mp4",
            segmentStartSec: 60,
            segmentEndSec: 120,
            tier: "proxy_540p",
          }}
          fit="cover"
          fps={30}
        />
      );
    }

    const { container, unmount } = render(<Probe />);
    const video = container.querySelector("video") as HTMLVideoElement;
    expect(video).not.toBeNull();
    expect(video.muted).toBe(true);
    expect(video).toHaveAttribute("playsinline");
    expect(video).toHaveAttribute("preload", "metadata");
    expect(video).toHaveAttribute("data-fit", "cover");

    const stub = stubMediaElement(video, { currentTime: 0, paused: true });
    // loadedmetadata applies initial paused segment-local time (65 - 60 = 5s).
    fireEvent(video, new Event("loadedmetadata"));
    expect(stub.readTime()).toBeCloseTo(5, 4);
    expect(video.playbackRate).toBe(1);
    expect(stub.playSpy).not.toHaveBeenCalled();

    // Start playing with a 1.5-frame offset (0.05s at 30fps => nudge_rate).
    const rendersBeforePlay = renders;
    act(() => {
      useDawStore.setState({ playheadSec: 65.05, isPlaying: true });
    });
    expect(stub.playSpy).toHaveBeenCalledTimes(1);
    expect(video.playbackRate).toBeGreaterThan(1);

    act(() => {
      useDawStore.setState({ playheadSec: 65.06, isPlaying: true });
    });
    expect(renders).toBe(rendersBeforePlay);

    // Pause mirrors pause cleanly.
    act(() => {
      useDawStore.setState({ isPlaying: false });
    });
    expect(stub.pauseSpy).toHaveBeenCalled();
    expect(video.playbackRate).toBe(1);

    // Error hides broken <video> fallback cleanly.
    fireEvent.error(video);
    expect(container).toBeEmptyDOMElement();

    unmount();
  });

  it("switches multi-segment proxy URLs only when crossing segment boundaries", () => {
    const playStub = vi
      .spyOn(HTMLMediaElement.prototype, "play")
      .mockResolvedValue();
    const pauseStub = vi
      .spyOn(HTMLMediaElement.prototype, "pause")
      .mockImplementation(() => undefined);
    useDawStore.setState({ playheadSec: 10, isPlaying: true });
    const entry: CameraMonitorState = {
      camera: videoCamera(),
      quickFp: "fp-cam-a",
      manifest: videoManifest({
        duration_sec: 120,
        tiers: {
          "540p": [
            {
              index: 0,
              start_sec: 0,
              end_sec: 60,
              byte_size: 1000,
              asset_key: "proxies/fp-cam-a/540p/0000.mp4",
            },
            {
              index: 1,
              start_sec: 60,
              end_sec: 120,
              byte_size: 1000,
              asset_key: "proxies/fp-cam-a/540p/0001.mp4",
            },
          ],
        },
      }),
      still: null,
      tierDecision: {
        tier: "proxy_540p",
        reason: "desktop_540p",
        decodesOriginal4K: false,
        localOnlyAllowed: false,
      },
    };

    const { container } = render(
      <VideoMonitorSlotMedia entry={entry} fit="cover" />,
    );
    expect(container.querySelector("video")).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/proxies/fp-cam-a/540p/0000.mp4",
    );

    act(() => {
      useDawStore.setState({ playheadSec: 65 });
    });
    expect(container.querySelector("video")).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/proxies/fp-cam-a/540p/0001.mp4",
    );
    expect(playStub).toHaveBeenCalled();
    pauseStub.mockRestore();
    playStub.mockRestore();
  });

  it("scrubs paused manifest.stills against live playheadSec and clears failedUrl after subsequent load", () => {
    useDawStore.setState({ playheadSec: 2, isPlaying: false });
    const entry: CameraMonitorState = {
      camera: videoCamera(),
      quickFp: "fp-cam-a",
      manifest: videoManifest({
        stills: [
          {
            pts_ms: 2000,
            byte_size: 100,
            asset_key: "stills/fp-cam-a/2000.jpg",
          },
          {
            pts_ms: 18000,
            byte_size: 100,
            asset_key: "stills/fp-cam-a/18000.jpg",
          },
        ],
      }),
      still: null,
      tierDecision: {
        tier: "full_res_still",
        reason: "paused_full_res_still",
        decodesOriginal4K: false,
        localOnlyAllowed: false,
      },
    };

    const { container } = render(
      <VideoMonitorSlotMedia entry={entry} fit="contain" />,
    );
    const img1 = container.querySelector("img") as HTMLImageElement;
    expect(img1).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/stills/fp-cam-a/2000.jpg",
    );

    // Failure at 2s clears once 18s still loads, allowing retry on revisit.
    fireEvent.error(img1);
    expect(container).toBeEmptyDOMElement();

    act(() => {
      useDawStore.setState({ playheadSec: 17.5 });
    });
    const img2 = container.querySelector("img") as HTMLImageElement;
    expect(img2).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/stills/fp-cam-a/18000.jpg",
    );
    fireEvent.load(img2);

    act(() => {
      useDawStore.setState({ playheadSec: 2.1 });
    });
    expect(container.querySelector("img")).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/stills/fp-cam-a/2000.jpg",
    );
  });

  it("plays the smaller file where the 1080p one was cleared, and tries 1080p again later", () => {
    useDawStore.setState({ playheadSec: 5, isPlaying: true });
    const segments = (size: string) =>
      [0, 1].map((index) => ({
        index,
        start_sec: index * 10,
        end_sec: index * 10 + 10,
        byte_size: 1,
        asset_key: `proxies/${size}/seg_0000${index}.mp4`,
      }));
    const entry: CameraMonitorState = {
      camera: videoCamera(),
      quickFp: "fp-cam-a",
      manifest: videoManifest({
        duration_sec: 20,
        tiers: { "1080p_local": segments("1080p"), "540p": segments("540p") },
      }),
      still: null,
      tierDecision: {
        tier: "proxy_1080p_local",
        reason: "desktop_local_1080p_opt_in",
        decodesOriginal4K: false,
        localOnlyAllowed: true,
      },
    };
    const { container } = render(
      <VideoMonitorSlotMedia entry={entry} fit="contain" />,
    );
    const video = () =>
      container.querySelector("video:not([data-pending])") as HTMLVideoElement;
    const loads = () => {
      fireEvent.loadedData(
        container.querySelector("video[data-pending]") as HTMLVideoElement,
      );
    };
    const shows = (file: string) =>
      expect(video()).toHaveAttribute(
        "src",
        `/api/video/assets/fp-cam-a/proxies/${file}.mp4`,
      );
    shows("1080p/seg_00000");
    fireEvent.error(video());
    shows("540p/seg_00000");
    fireEvent.loadedData(video());
    shows("540p/seg_00000");

    act(() => useDawStore.setState({ playheadSec: 15 }));
    loads();
    shows("1080p/seg_00001");
    act(() => useDawStore.setState({ playheadSec: 5 }));
    loads();
    shows("1080p/seg_00000");
  });

  describe("from one piece of the file to the next", () => {
    const entry: CameraMonitorState = {
      camera: videoCamera(),
      quickFp: "fp-cam-a",
      manifest: videoManifest({
        duration_sec: 60,
        tiers: {
          "540p": [0, 1, 2, 3, 4, 5].map((index) => ({
            index,
            start_sec: index * 10,
            end_sec: index * 10 + 10,
            byte_size: 1,
            asset_key: `proxies/540p/seg_${index}.mp4`,
          })),
        },
      }),
      still: null,
      tierDecision: {
        tier: "proxy_540p",
        reason: "desktop_540p",
        decodesOriginal4K: false,
        localOnlyAllowed: false,
      },
    };
    /** As a browser plays them: a seek takes until `settle`. */
    type State = {
      readyState: number;
      currentTime: number;
      seeking: boolean;
      paused: boolean;
    };
    const states = new WeakMap<HTMLMediaElement, State>();
    const stateOf = (element: HTMLMediaElement) => {
      const state = states.get(element) ?? {
        readyState: 0,
        currentTime: 0,
        seeking: false,
        paused: true,
      };
      states.set(element, state);
      return state;
    };
    const settle = (video: HTMLVideoElement) => {
      stateOf(video).seeking = false;
      fireEvent.seeked(video);
    };
    /** Its length and first frame come in, and it sets off to where it was sent. */
    const start = (video: HTMLVideoElement) => {
      const state = stateOf(video);
      state.readyState = 1;
      fireEvent.loadedMetadata(video);
      state.readyState = 2;
      fireEvent.loadedData(video);
    };
    const load = (video: HTMLVideoElement) => {
      start(video);
      if (stateOf(video).seeking) settle(video);
    };

    beforeEach(() => {
      const proto = HTMLMediaElement.prototype;
      const read = <K extends keyof State>(name: K) =>
        vi.spyOn(proto, name, "get").mockImplementation(function (
          this: HTMLMediaElement,
        ) {
          return stateOf(this)[name] as never;
        });
      read("readyState");
      read("seeking");
      read("paused");
      read("currentTime");
      vi.spyOn(proto, "currentTime", "set").mockImplementation(function (
        this: HTMLMediaElement,
        value: number,
      ) {
        Object.assign(stateOf(this), { currentTime: value, seeking: true });
      });
      vi.spyOn(proto, "play").mockImplementation(async function (
        this: HTMLMediaElement,
      ) {
        stateOf(this).paused = false;
      });
      vi.spyOn(proto, "pause").mockImplementation(function (
        this: HTMLMediaElement,
      ) {
        stateOf(this).paused = true;
      });
    });

    const at = (playheadSec: number, isPlaying = true) =>
      act(() => useDawStore.setState({ playheadSec, isPlaying }));
    /** The show goes from second 4.8 of the file to second 33. */
    const CUT = cutTimeline({
      files: ["fp-cam-a"],
      spans: [
        [0, 4.8, 0, 0, 1],
        [4.8, 20, 0, 33, 1],
      ],
    });
    const CUT_IN_PIECE = cutTimeline({
      files: ["fp-cam-a"],
      spans: [
        [0, 5, 0, 0, 1],
        [5, 20, 0, 7, 1],
      ],
    });
    const slot = (
      timeline?: CameraMonitorState["timeline"],
      shownEntry = entry,
    ) => {
      const { container } = render(
        <VideoMonitorSlotMedia
          entry={{ ...shownEntry, timeline }}
          fit="cover"
        />,
      );
      const find = (which: string) =>
        container.querySelector(`video${which}`) as HTMLVideoElement;
      const pieceOf = (video: HTMLVideoElement | null) =>
        video?.src.match(/(\w+\/seg_\d)/)?.[1]?.replace("540p/seg_", "");
      return {
        on: () => find(":not([data-pending])"),
        off: () => find("[data-pending]"),
        /** What is on screen and what is behind it. */
        pieces: () => [
          pieceOf(find(":not([data-pending])")),
          pieceOf(find("[data-pending]")),
        ],
      };
    };
    const secOf = (video: HTMLVideoElement) => stateOf(video).currentTime;

    it("has the next piece loaded before the show gets to it", () => {
      at(5);
      const view = slot();
      load(view.on());
      expect(view.pieces()).toEqual(["0", undefined]);
      at(7.6);
      expect(view.pieces()).toEqual(["0", "1"]);
      const [first, next] = [view.on(), view.off()];
      expect(next).toHaveAttribute("preload", "auto");
      load(next);
      expect(stateOf(next).paused).toBe(true);
      at(9.9);
      expect(view.on()).toBe(first);
      at(10.02);
      expect(view.on()).toBe(next);
      expect([stateOf(first).paused, stateOf(next).paused]).toEqual([
        true,
        false,
      ]);
      // From here on the clock leads the new one, and the old one stays put.
      const stopped = secOf(first);
      at(12);
      expect([secOf(first), secOf(next)]).toEqual([stopped, 2]);
    });

    it("looks ahead only while playing, and to the front in reverse", () => {
      at(8, false);
      const view = slot();
      load(view.on());
      expect(view.pieces()).toEqual(["0", undefined]);
      act(() =>
        useDawStore.setState({
          playheadSec: 21,
          isPlaying: true,
          playbackRate: -1,
        }),
      );
      load(view.off());
      expect(view.pieces()).toEqual(["2", "1"]);
      act(() => useDawStore.setState({ playbackRate: 1 }));
    });

    it("has the frame of a jump ready, and keeps the last one until then", () => {
      at(4);
      const view = slot(CUT);
      load(view.on());
      const [first, next] = [view.on(), view.off()];
      expect(view.pieces()).toEqual(["0", "3"]);
      at(4.7);
      settle(first);
      at(5.1);
      // Nothing of it has come yet, so the last frame stands in, and stays where it is.
      expect(view.pieces()).toEqual(["0", "3"]);
      expect(secOf(first)).toBe(4.7);
      start(next);
      expect(view.pieces()).toEqual(["0", "3"]);
      settle(next);
      expect(view.pieces()).toEqual(["3", "0"]);
      expect(secOf(next)).toBeCloseTo(3.3, 2);
    });

    it("has a cut inside the same piece ready, and seeks where it is not", () => {
      at(4);
      const view = slot(
        cutTimeline({
          files: ["fp-cam-a"],
          spans: [
            [0, 5, 0, 0, 1],
            [5, 5.3, 0, 8, 1],
            [5.3, 20, 0, 2, 1],
          ],
        }),
      );
      load(view.on());
      const [first, next] = [view.on(), view.off()];
      expect(view.pieces()).toEqual(["0", "0"]);
      load(next);
      expect(secOf(next)).toBeCloseTo(8, 1);
      at(4.95);
      settle(first);
      at(5.02);
      expect(view.on()).toBe(next);
      expect([stateOf(next).paused, stateOf(next).seeking]).toEqual([
        false,
        false,
      ]);
      // The first one is on its way to the next cut, which comes too soon for it.
      expect(secOf(first)).toBeCloseTo(2, 1);
      expect(stateOf(first).seeking).toBe(true);
      at(5.35);
      expect(view.on()).toBe(next);
      expect(secOf(next)).toBeCloseTo(2.05, 5);
    });

    it("has the camera's next recording ready before the show gets to it", () => {
      const timeline = cutTimeline({
        spans: [
          [0, 5, 0, 0, 1],
          [6, 20, 1, 12, 1],
        ],
      });
      const second = { ...entry, quickFp: "fp-cam-a-2" };
      const picture = (now: CameraMonitorState, next?: CameraMonitorState) => (
        <VideoMonitorSlotMedia
          entry={{ ...now, nextFile: next, timeline }}
          fit="cover"
        />
      );
      at(1);
      const { container, rerender } = render(picture(entry, second));
      const videos = () => [...container.querySelectorAll("video")];
      load(videos()[0] as HTMLVideoElement);
      expect(videos()).toHaveLength(1);
      at(3.5);
      const next = videos()[1] as HTMLVideoElement;
      expect(next.src).toContain("fp-cam-a-2/proxies/540p/seg_1");
      expect(next).toHaveAttribute("preload", "auto");
      load(next);
      expect(secOf(next)).toBeCloseTo(2, 1);
      // Between the two recordings there is no picture, and the next one stays loaded.
      at(5.5);
      expect(videos()).toEqual([next]);
      expect(next).toHaveAttribute("data-pending");
      at(6.02);
      rerender(picture(second));
      expect(videos()).toEqual([next]);
      expect(next).not.toHaveAttribute("data-pending");
      expect(stateOf(next).paused).toBe(false);
    });

    it("keeps the picture on screen when the same file fails to load ahead", () => {
      vi.useFakeTimers();
      at(4);
      const view = slot(CUT_IN_PIECE);
      load(view.on());
      const shown = view.on();
      const failed = view.off();
      fireEvent.error(failed);
      expect(view.on()).toBe(shown);
      at(4.5);
      settle(shown);
      // Not asked for again.
      expect(view.off()).toBe(failed);
      at(14);
      load(view.off());
      expect(view.pieces()[0]).toBe("1");
      at(4);
      const late = view.off();
      act(() => {
        vi.advanceTimersByTime(1500);
      });
      load(late);
      vi.useRealTimers();
      // It has played since, though its first frame took longer than the last one is held.
      expect(view.pieces()).toEqual(["0", "0"]);
    });

    it("stands ready on the last frame of a file that ends early", () => {
      vi.spyOn(HTMLMediaElement.prototype, "duration", "get").mockReturnValue(
        2.9,
      );
      at(4);
      const view = slot(CUT);
      load(view.on());
      load(view.off());
      expect(secOf(view.off())).toBe(2.9);
    });

    it("stands ready at the right frame again after a rewind", () => {
      at(4);
      const view = slot(CUT);
      load(view.on());
      load(view.off());
      const next = view.off();
      expect(secOf(next)).toBeCloseTo(3, 1);
      at(4.82);
      at(8);
      expect(view.on()).toBe(next);
      at(3);
      // The first piece is there but at another moment: its frame comes first.
      expect(view.on()).toBe(next);
      settle(view.off());
      expect(view.pieces()).toEqual(["0", "3"]);
      expect(secOf(next)).toBeCloseTo(3, 1);
    });

    /** Also has 1080p files, and plays those. */
    const large: CameraMonitorState = {
      ...entry,
      manifest: videoManifest({
        duration_sec: 60,
        tiers: {
          ...entry.manifest?.tiers,
          "1080p_local": (entry.manifest?.tiers["540p"] ?? []).map((piece) => ({
            ...piece,
            asset_key: piece.asset_key.replace("540p", "1080p"),
          })),
        },
      }),
      tierDecision: { ...entry.tierDecision, tier: "proxy_1080p_local" },
    };

    it("leaves the last frame alone while the piece before it loads", () => {
      at(25);
      const view = slot();
      load(view.on());
      const last = view.on();
      const lastSec = secOf(last);
      // The show comes back to the piece it leaves within three seconds.
      at(18);
      expect(view.on()).toBe(last);
      expect(secOf(last)).toBe(lastSec);
      load(view.off());
      expect(view.pieces()).toEqual(["1", "2"]);
      expect(secOf(last)).toBe(0);
    });

    it("tries a file that failed again once another piece has played", () => {
      at(8);
      const view = slot(undefined, large);
      load(view.on());
      fireEvent.error(view.off());
      expect(view.pieces()).toEqual(["1080p/seg_0", "1"]);
      load(view.off());
      at(10.1);
      expect(view.pieces()).toEqual(["1", "1080p/seg_0"]);
      at(18);
      load(view.off());
      at(20.02);
      expect(view.pieces()[0]).toBe("1080p/seg_2");
      at(15);
      load(view.off());
      expect(view.pieces()[0]).toBe("1080p/seg_1");
    });

    it("loads a file that failed again after a pause, and does without it if it still fails", () => {
      const still = {
        quick_fp: "fp-cam-a",
        asset_key: "stills/still_0000006000.jpg",
        pts_ms: 6000,
        byte_size: 1,
        cached: true,
        within_budget: true,
      };
      at(5);
      const { container, rerender } = render(
        <VideoMonitorSlotMedia entry={large} fit="cover" />,
      );
      const on = () =>
        container.querySelector(
          "video:not([data-pending])",
        ) as HTMLVideoElement;
      const off = () =>
        container.querySelector("video[data-pending]") as HTMLVideoElement;
      const first = on();
      load(first);
      fireEvent.error(first);
      load(off());
      expect(on().src).toContain("540p/seg_0");
      at(6, false);
      rerender(
        <VideoMonitorSlotMedia
          entry={{
            ...large,
            still,
            tierDecision: {
              ...large.tierDecision,
              tier: "full_res_still",
              stillFallback: "proxy_1080p_local",
            },
          }}
          fit="cover"
        />,
      );
      fireEvent.load(container.querySelector("img") as HTMLImageElement);
      expect(off().src).toContain("1080p/seg_0");
      expect(off()).not.toBe(first);
      fireEvent.error(off());
      expect(on().src).toContain("540p/seg_0");
    });

    it("lands on the last frame of a file that ends with the show", () => {
      const view = slot(
        cutTimeline({
          files: ["fp-cam-a"],
          spans: [[54.4849, 64.48490000000001, 0, 50, 1]],
        }),
      );
      at(64.48490000000001, false);
      load(view.on());
      expect(secOf(view.on())).toBeCloseTo(10, 3);
    });

    it("does not hold a frame for longer than a second", () => {
      vi.useFakeTimers();
      at(5, false);
      const view = slot();
      load(view.on());
      at(25, false);
      expect(view.pieces()).toEqual(["0", "2"]);
      act(() => {
        vi.advanceTimersByTime(1000);
      });
      expect(view.pieces()).toEqual(["2", "0"]);
      // It is on screen, but has nothing to show until its first frame comes.
      expect(view.on()).not.toHaveAttribute("data-has-picture");
      load(view.on());
      expect(view.on()).toHaveAttribute("data-has-picture");
      vi.useRealTimers();
    });
  });

  it("remembers both when the video and the still fail at the same moment", () => {
    useDawStore.setState({ playheadSec: 2, isPlaying: false });
    const entry: CameraMonitorState = {
      camera: videoCamera(),
      quickFp: "fp-cam-a",
      manifest: videoManifest(),
      still: {
        quick_fp: "fp-cam-a",
        asset_key: "stills/still_0000002000.jpg",
        pts_ms: 2000,
        byte_size: 1,
        cached: true,
        within_budget: true,
      },
      tierDecision: {
        tier: "full_res_still",
        reason: "paused_full_res_still",
        decodesOriginal4K: false,
        localOnlyAllowed: false,
        stillFallback: "proxy_540p",
      },
    };
    const { container } = render(
      <VideoMonitorSlotMedia entry={entry} fit="contain" />,
    );
    const video = container.querySelector("video") as HTMLVideoElement;
    const img = container.querySelector("img") as HTMLImageElement;
    act(() => {
      video.dispatchEvent(new Event("error"));
      img.dispatchEvent(new Event("error"));
    });
    expect(container.querySelector("video")?.getAttribute("src")).toContain(
      "/360p/",
    );
    expect(container.querySelector("img")).toBeNull();
  });

  it("does not try a file again that fails as the still comes in", () => {
    useDawStore.setState({ playheadSec: 2, isPlaying: false });
    const piece = videoManifest().tiers["540p"]?.[0];
    const entry: CameraMonitorState = {
      camera: videoCamera(),
      quickFp: "fp-cam-a",
      manifest: videoManifest({
        tiers: {
          "1080p_local": piece ? [{ ...piece, asset_key: "big.mp4" }] : [],
          "540p": piece ? [{ ...piece, asset_key: "small.mp4" }] : [],
        },
      }),
      still: {
        quick_fp: "fp-cam-a",
        asset_key: "stills/still_0000002000.jpg",
        pts_ms: 2000,
        byte_size: 1,
        cached: true,
        within_budget: true,
      },
      tierDecision: {
        tier: "full_res_still",
        reason: "paused_full_res_still",
        decodesOriginal4K: false,
        localOnlyAllowed: true,
        stillFallback: "proxy_1080p_local",
      },
    };
    const { container } = render(
      <VideoMonitorSlotMedia entry={entry} fit="contain" />,
    );
    const video = () => container.querySelector("video");
    fireEvent.error(video() as HTMLVideoElement);
    expect(video()?.src).toContain("small.mp4");
    act(() => {
      video()?.dispatchEvent(new Event("error"));
      container.querySelector("img")?.dispatchEvent(new Event("load"));
    });
    // The larger one gets its second try, and the smaller one stays out.
    expect(video()?.src).toContain("big.mp4");
    fireEvent.error(video() as HTMLVideoElement);
    expect(video()).toBeNull();
  });

  it("settles on the closest still when no video file loads", () => {
    useDawStore.setState({ playheadSec: 5, isPlaying: false });
    const entry: CameraMonitorState = {
      camera: videoCamera(),
      quickFp: "fp-cam-a",
      manifest: videoManifest(),
      still: {
        quick_fp: "fp-cam-a",
        asset_key: "stills/still_0000002000.jpg",
        pts_ms: 2000,
        byte_size: 1,
        cached: true,
        within_budget: true,
      },
      tierDecision: {
        tier: "full_res_still",
        reason: "paused_full_res_still",
        decodesOriginal4K: false,
        localOnlyAllowed: false,
        stillFallback: "proxy_540p",
      },
    };
    const { container } = render(
      <VideoMonitorSlotMedia entry={entry} fit="contain" />,
    );
    const tried: string[] = [];
    for (let video = container.querySelector("video"); video; ) {
      tried.push(video.getAttribute("src")?.split("/").at(-2) ?? "");
      fireEvent.error(video);
      video = container.querySelector("video");
    }
    expect(tried).toEqual(["540p", "360p"]);
    fireEvent.load(container.querySelector("img") as HTMLImageElement);
    expect(container.querySelector("video")).toBeNull();
    expect(container.querySelector("img")).not.toBeNull();
  });

  it("applies clamped framing CSS vars and data-framed on still and video media only when framing is provided", () => {
    const stillSurface = {
      kind: "still" as const,
      url: "/api/video/assets/fp-cam-a/stills/fp-cam-a/2000.jpg",
      assetKey: "stills/fp-cam-a/2000.jpg",
      ptsMs: 2000,
    };
    const videoSurface = {
      kind: "video" as const,
      tier: "proxy_540p" as const,
      url: "/api/video/assets/fp-cam-a/proxies/fp-cam-a/540p/0000.mp4",
      assetKey: "proxies/fp-cam-a/540p/0000.mp4",
      segmentStartSec: 0,
      segmentEndSec: 60,
    };

    const { container, rerender } = render(
      <VideoMonitorSlotMedia surface={stillSurface} fit="cover" />,
    );
    const unframedImg = container.querySelector("img") as HTMLImageElement;
    expect(unframedImg).not.toHaveAttribute("data-framed");
    expect(unframedImg).not.toHaveAttribute("style");

    rerender(
      <VideoMonitorSlotMedia
        surface={stillSurface}
        fit="cover"
        framing={{ cx: 0.25, cy: 0.75, zoom: 2 }}
      />,
    );
    const framedImg = container.querySelector("img") as HTMLImageElement;
    expect(framedImg).toHaveAttribute("data-framed", "true");
    expect(framedImg.style.getPropertyValue("--slot-media-left")).toBe(
      "0.0000%",
    );
    expect(framedImg.style.getPropertyValue("--slot-media-top")).toBe(
      "-100.0000%",
    );
    expect(framedImg.style.getPropertyValue("--slot-media-width")).toBe(
      "200.0000%",
    );
    expect(framedImg.style.getPropertyValue("--slot-media-height")).toBe(
      "200.0000%",
    );

    rerender(
      <VideoMonitorSlotMedia
        surface={videoSurface}
        fit="cover"
        framing={{ cx: 0.32, cy: 0.68, zoom: 1.6 }}
        sourceUv={{ u0: 0.16375, u1: 0.47625, v0: 0.3675, v1: 0.9925 }}
      />,
    );
    const framedVideo = container.querySelector("video") as HTMLVideoElement;
    expect(framedVideo).toHaveAttribute("data-framed", "true");
    expect(framedVideo.style.getPropertyValue("--slot-media-left")).toBe(
      "-52.4000%",
    );
    expect(framedVideo.style.getPropertyValue("--slot-media-top")).toBe(
      "-58.8000%",
    );
    expect(framedVideo.style.getPropertyValue("--slot-media-width")).toBe(
      "320.0000%",
    );
    expect(framedVideo.style.getPropertyValue("--slot-media-height")).toBe(
      "160.0000%",
    );

    rerender(
      <VideoMonitorSlotMedia
        surface={videoSurface}
        fit="cover"
        framing={null}
      />,
    );
    const unframedVideo = container.querySelector("video") as HTMLVideoElement;
    expect(unframedVideo).not.toHaveAttribute("data-framed");
    expect(unframedVideo.style.getPropertyValue("--slot-media-left")).toBe("");
    expect(unframedVideo.style.getPropertyValue("--slot-media-top")).toBe("");
    expect(unframedVideo.style.getPropertyValue("--slot-media-width")).toBe("");
    expect(unframedVideo.style.getPropertyValue("--slot-media-height")).toBe(
      "",
    );
  });

  it("clears failedSurface, remounts media on the same URL, and re-attaches video clock sync when reloadEpoch advances", () => {
    const stillSurface = {
      kind: "still" as const,
      url: "/api/video/assets/fp-cam-a/stills/fp-cam-a/1000.jpg",
      assetKey: "stills/fp-cam-a/1000.jpg",
      ptsMs: 1000,
    };
    const { container, rerender } = render(
      <VideoMonitorSlotMedia
        surface={stillSurface}
        fit="contain"
        reloadEpoch={0}
      />,
    );
    const img0 = container.querySelector("img") as HTMLImageElement;
    fireEvent.error(img0);
    expect(container).toBeEmptyDOMElement();

    // Advancing reloadEpoch recovers the exact same still URL with a fresh DOM node.
    rerender(
      <VideoMonitorSlotMedia
        surface={stillSurface}
        fit="contain"
        reloadEpoch={1}
      />,
    );
    const img1 = container.querySelector("img") as HTMLImageElement;
    expect(img1).not.toBeNull();
    expect(img1).not.toBe(img0);
    expect(img1).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/stills/fp-cam-a/1000.jpg",
    );

    const playStub = vi
      .spyOn(HTMLMediaElement.prototype, "play")
      .mockResolvedValue();
    const pauseStub = vi
      .spyOn(HTMLMediaElement.prototype, "pause")
      .mockImplementation(() => undefined);

    const videoSurface = {
      kind: "video" as const,
      tier: "proxy_540p" as const,
      url: "/api/video/assets/fp-cam-a/proxies/fp-cam-a/540p/0000.mp4",
      assetKey: "proxies/fp-cam-a/540p/0000.mp4",
      segmentStartSec: 0,
      segmentEndSec: 60,
    };
    useDawStore.setState({ isPlaying: false, playheadSec: 4 });
    rerender(
      <VideoMonitorSlotMedia
        surface={videoSurface}
        fit="contain"
        reloadEpoch={1}
      />,
    );
    const video1 = container.querySelector("video") as HTMLVideoElement;
    expect(video1).not.toBeNull();
    fireEvent.error(video1);
    expect(container).toBeEmptyDOMElement();

    // Advancing reloadEpoch remounts <video> on the same URL and re-attaches clock sync.
    rerender(
      <VideoMonitorSlotMedia
        surface={videoSurface}
        fit="contain"
        reloadEpoch={2}
      />,
    );
    const video2 = container.querySelector("video") as HTMLVideoElement;
    expect(video2).not.toBeNull();
    expect(video2).not.toBe(video1);
    expect(video2).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/proxies/fp-cam-a/540p/0000.mp4",
    );

    const mediaStub = stubMediaElement(video2, {
      currentTime: 0,
      paused: true,
    });
    act(() => {
      useDawStore.setState({ isPlaying: true, playheadSec: 12 });
    });
    expect(mediaStub.readTime()).toBeCloseTo(12, 2);
    expect(mediaStub.playSpy).toHaveBeenCalled();

    pauseStub.mockRestore();
    playStub.mockRestore();
  });

  it("jumps in the file at a cut and shows nothing in a hole", () => {
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    vi.spyOn(HTMLMediaElement.prototype, "pause").mockReturnValue();
    const manifestOf = (fp: string) =>
      videoManifest({
        quick_fp: fp,
        tiers: {
          "540p": [
            {
              index: 0,
              start_sec: 0,
              end_sec: 60,
              byte_size: 1000,
              asset_key: `proxies/${fp}/540p/0000.mp4`,
            },
          ],
        },
      });
    const entry: CameraMonitorState = {
      camera: videoCamera(),
      quickFp: "fp-cam-a",
      manifest: manifestOf("fp-cam-a"),
      still: null,
      tierDecision: {
        tier: "proxy_540p",
        reason: "desktop_540p",
        decodesOriginal4K: false,
        localOnlyAllowed: false,
      },
      timeline: cutTimeline(),
    };
    useDawStore.setState({ playheadSec: 9.9, isPlaying: true });
    const { container } = render(
      <VideoMonitorSlotMedia entry={entry} fit="cover" />,
    );
    const video = container.querySelector("video") as HTMLVideoElement;
    const stub = stubMediaElement(video, { currentTime: 12.9, paused: false });
    const playTo = (playheadSec: number) =>
      act(() => useDawStore.setState({ playheadSec }));

    // A jump that is still loading is left to finish.
    Object.defineProperty(video, "seeking", {
      configurable: true,
      value: true,
    });
    playTo(9.2);
    expect(stub.readTime()).toBe(12.9);
    Object.defineProperty(video, "seeking", { value: false });
    fireEvent(video, new Event("seeked"));
    expect(stub.readTime()).toBeCloseTo(12.2, 5);
    video.currentTime = 12.9;
    playTo(9.95);
    expect(stub.readTime()).toBe(12.9);
    // The same element jumps from 13 to 43 at the cut.
    playTo(10.1);
    expect(stub.readTime()).toBeCloseTo(43.1, 5);
    expect(container.querySelector("video")).toBe(video);

    playTo(16);
    expect(container).toBeEmptyDOMElement();
  });
});
