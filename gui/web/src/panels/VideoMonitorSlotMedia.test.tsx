import { act, fireEvent, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { CameraMonitorState } from "../hooks/useVideoMonitor";
import { useDawStore } from "../state/dawStore";
import { videoCamera, videoManifest } from "../test/videoMonitorFixtures";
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
        lipOffsetMs={0}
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
        lipOffsetMs={0}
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
          lipOffsetMs={100}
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
    // loadedmetadata applies initial paused segment-local time (65 + 0.1 - 60 = 5.1s).
    fireEvent(video, new Event("loadedmetadata"));
    expect(stub.readTime()).toBeCloseTo(5.1, 4);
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
              sha256: "h0",
              byte_size: 1000,
              asset_key: "proxies/fp-cam-a/540p/0000.mp4",
            },
            {
              index: 1,
              start_sec: 60,
              end_sec: 120,
              sha256: "h1",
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
      <VideoMonitorSlotMedia entry={entry} fit="cover" lipOffsetMs={0} />,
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
            sha256: "s1",
            byte_size: 100,
            asset_key: "stills/fp-cam-a/2000.jpg",
          },
          {
            pts_ms: 18000,
            sha256: "s2",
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
      <VideoMonitorSlotMedia entry={entry} fit="contain" lipOffsetMs={0} />,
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
});
