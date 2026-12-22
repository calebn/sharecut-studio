import { act, fireEvent, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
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

  it("plays the smaller file where the 1080p one was cleared, and tries 1080p again later", () => {
    useDawStore.setState({ playheadSec: 5, isPlaying: true });
    const segments = (size: string) =>
      [0, 1].map((index) => ({
        index,
        start_sec: index * 10,
        end_sec: index * 10 + 10,
        sha256: `${size}-${index}`,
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
      <VideoMonitorSlotMedia entry={entry} fit="contain" lipOffsetMs={0} />,
    );
    const video = () => container.querySelector("video") as HTMLVideoElement;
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
    shows("1080p/seg_00001");
    fireEvent.loadedData(video());
    act(() => useDawStore.setState({ playheadSec: 5 }));
    shows("1080p/seg_00000");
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
      <VideoMonitorSlotMedia entry={entry} fit="contain" lipOffsetMs={0} />,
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
      <VideoMonitorSlotMedia entry={entry} fit="contain" lipOffsetMs={0} />,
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
      <VideoMonitorSlotMedia
        surface={stillSurface}
        fit="cover"
        lipOffsetMs={0}
      />,
    );
    const unframedImg = container.querySelector("img") as HTMLImageElement;
    expect(unframedImg).not.toHaveAttribute("data-framed");
    expect(unframedImg).not.toHaveAttribute("style");

    rerender(
      <VideoMonitorSlotMedia
        surface={stillSurface}
        fit="cover"
        lipOffsetMs={0}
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
        lipOffsetMs={0}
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
        lipOffsetMs={0}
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
        lipOffsetMs={0}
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
        lipOffsetMs={0}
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
        lipOffsetMs={0}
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
        lipOffsetMs={0}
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
              sha256: fp,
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
      <VideoMonitorSlotMedia entry={entry} fit="cover" lipOffsetMs={0} />,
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
