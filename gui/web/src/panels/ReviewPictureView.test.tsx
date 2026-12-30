import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import type { RawGuestVideoManifest } from "../video/reviewPicture";
import { ReviewPictureView } from "./ReviewPictureView";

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

const GUEST_MANIFEST: RawGuestVideoManifest = {
  manifestVersion: "rev-v2",
  entries: [
    {
      tier: "proxy_1080p_local",
      uri: "/var/host/secret-4k-proxy.mp4",
      localOnly: true,
    },
    {
      tier: "proxy_360p",
      uri: "review/tok-1/360p/seg-0.mp4",
      segmentIndex: 0,
      segmentHash: "hash-360",
      bytes: 1_000_000,
      startSec: 0,
      endSec: 10,
    },
    {
      tier: "proxy_540p",
      uri: "review/tok-1/540p/seg-0.mp4",
      segmentIndex: 0,
      segmentHash: "hash-540",
      bytes: 2_000_000,
      startSec: 0,
      endSec: 10,
    },
    {
      tier: "full_res_still",
      uri: "review/tok-1/stills/still-0.jpg",
      segmentIndex: 0,
      segmentHash: "hash-still",
      startSec: 0,
      endSec: 10,
    },
  ],
};

describe("ReviewPictureView", () => {
  afterEach(() => {
    window.localStorage.clear();
    vi.restoreAllMocks();
    useDawStore.setState({ playheadSec: 0, isPlaying: false });
  });

  it("renders null when video is disabled, picture is disabled, or no safe guest entries exist", () => {
    const { container: videoOff } = render(
      <ReviewPictureView
        videoEnabled={false}
        pictureEnabled={true}
        rawManifest={GUEST_MANIFEST}
      />,
    );
    expect(videoOff.firstChild).toBeNull();

    const { container: audioOnly } = render(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={false}
        rawManifest={GUEST_MANIFEST}
      />,
    );
    expect(audioOnly.firstChild).toBeNull();

    const { container: stripped } = render(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        rawManifest={{
          manifestVersion: "rev-unsafe",
          entries: [{ tier: "original", uri: "file:///Volumes/media/cam.mov" }],
        }}
      />,
    );
    expect(stripped.firstChild).toBeNull();
  });

  it("switches Data Saver modes, never exposes host paths, attaches frame anchors, and passes axe", async () => {
    const onAttachFrame = vi.fn();
    const user = userEvent.setup();

    const { container } = render(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        rawManifest={GUEST_MANIFEST}
        bandwidthMbps={5.0}
        storageKeyScope="tok-1"
        currentTimeSec={6.5}
        cameraId="cam-host"
        onAttachFrame={onAttachFrame}
      />,
    );

    expect(screen.getByText("540p")).toBeInTheDocument();
    expect(container.querySelector("video")).toHaveAttribute(
      "src",
      "review/tok-1/540p/seg-0.mp4",
    );
    expect(container.textContent).not.toContain("tok-1");
    expect(container.textContent).not.toContain("/var/host");

    await user.click(screen.getByRole("radio", { name: "Save data" }));
    expect(screen.getByText("360p")).toBeInTheDocument();
    expect(container.querySelector("video")).toHaveAttribute(
      "src",
      "review/tok-1/360p/seg-0.mp4",
    );
    expect(
      window.localStorage.getItem("sharecut:review-picture:save-data:tok-1"),
    ).toBe("save_data");

    await user.click(
      screen.getByRole("button", { name: "Attach frame to comment" }),
    );
    expect(onAttachFrame).toHaveBeenCalledWith({
      timelineSec: 6.5,
      sourceSec: 6.5,
      cameraId: "cam-host",
      manifestVersion: "rev-v2",
      thumbnailStillKey: "review/tok-1/stills/still-0.jpg",
      segmentHash: "hash-still",
    });
    expect(screen.getByText("Attached the frame at 0:07.")).toBeInTheDocument();

    await expectNoA11yViolations(container);
  });

  it("loads nothing of the picture once it is off, and remembers that", async () => {
    const user = userEvent.setup();
    const view = () => (
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        rawManifest={GUEST_MANIFEST}
        storageKeyScope="tok-off"
        quantizedTimeSec={4}
      />
    );
    const { container, unmount } = render(view());
    // Passing over a choice loads or drops nothing; Enter picks it.
    screen.getByRole("radio", { name: "Auto" }).focus();
    await user.keyboard("{End}");
    expect(screen.getByRole("radio", { name: "Off" })).toHaveFocus();
    expect(container.querySelector("video")).not.toBeNull();
    await user.keyboard("{Enter}");
    expect(container.querySelector("video, img")).toBeNull();
    expect(
      screen.getByText("Picture is off. Audio plays as usual."),
    ).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Attach frame to comment" }),
    ).toBeGated();
    await expectNoA11yViolations(container);
    unmount();

    const again = render(view());
    expect(again.container.querySelector("video, img")).toBeNull();
    expect(screen.getByRole("radio", { name: "Off" })).toBeChecked();
    await user.click(screen.getByRole("radio", { name: "Auto" }));
    expect(again.container.querySelector("video")).not.toBeNull();
  });

  it("shows only a still before the first play, and no video without one", () => {
    const { container, rerender } = render(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        rawManifest={GUEST_MANIFEST}
        started={false}
      />,
    );
    expect(container.querySelector("img")).toHaveAttribute(
      "src",
      "review/tok-1/stills/still-0.jpg",
    );
    expect(container.querySelector("video")).toBeNull();
    expect(screen.getByText("Still")).toBeInTheDocument();

    const noStill = {
      ...GUEST_MANIFEST,
      entries: GUEST_MANIFEST.entries.filter(
        (entry) => entry.tier !== "full_res_still",
      ),
    };
    rerender(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        rawManifest={noStill}
        started={false}
      />,
    );
    expect(container.querySelector("video, img")).toBeNull();
    expect(screen.getByText("Press Play to see the picture.")).toBeVisible();

    const opensLater = {
      ...noStill,
      entries: noStill.entries.map((entry) => ({ ...entry, startSec: 5 })),
    };
    rerender(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        rawManifest={opensLater}
        started={false}
      />,
    );
    expect(screen.getByText("No picture here; audio continues.")).toBeVisible();
    expect(screen.queryByText("360p")).toBeNull();

    rerender(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        rawManifest={noStill}
        started={true}
      />,
    );
    expect(container.querySelector("video")).not.toBeNull();
  });

  it("shows pinned missing fallback and egress-exhausted audio-only state cleanly", () => {
    const { rerender } = render(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        rawManifest={GUEST_MANIFEST}
        pinnedVersion={{
          versionId: "ver-99",
          manifestVersion: "rev-v99",
          expectedSegmentHashes: ["h-99"],
        }}
      />,
    );
    expect(screen.getByText("Pinned version unavailable")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Attach frame to comment" }),
    ).toBeGated();

    rerender(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        rawManifest={{
          manifestVersion: "rev-proxy-only",
          entries: [
            {
              tier: "proxy_360p",
              uri: "review/tok-1/360p/seg-0.mp4",
              segmentIndex: 0,
            },
          ],
        }}
        egressExhausted={true}
      />,
    );
    expect(screen.getByText("Audio only")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Video paused to save bandwidth; audio continues unaffected.",
      ),
    ).toBeInTheDocument();
  });

  it("hides attach button when canAttachFrame is false and reads getCurrentTimeSec when currentTimeSec is omitted", async () => {
    const user = userEvent.setup();
    const onAttachFrame = vi.fn();
    const getCurrentTimeSec = vi.fn(() => 8.25);

    const { rerender } = render(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        rawManifest={GUEST_MANIFEST}
        canAttachFrame={false}
        onAttachFrame={onAttachFrame}
      />,
    );
    expect(
      screen.queryByRole("button", { name: "Attach frame to comment" }),
    ).not.toBeInTheDocument();

    rerender(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        rawManifest={GUEST_MANIFEST}
        canAttachFrame={true}
        getCurrentTimeSec={getCurrentTimeSec}
        onAttachFrame={onAttachFrame}
      />,
    );
    await user.click(
      screen.getByRole("button", { name: "Attach frame to comment" }),
    );
    expect(getCurrentTimeSec).toHaveBeenCalledTimes(1);
    expect(onAttachFrame).toHaveBeenCalledWith(
      expect.objectContaining({
        timelineSec: 8.25,
        sourceSec: 8.25,
      }),
    );
  });

  it("renders <video> for proxy tiers, syncs imperatively to useDawStore playhead without React re-renders, and cleans up", () => {
    const subscribeSpy = vi.spyOn(useDawStore, "subscribe");
    useDawStore.setState({ playheadSec: 14.2, isPlaying: false });
    let renderCount = 0;

    function Probe() {
      renderCount += 1;
      return (
        <ReviewPictureView
          videoEnabled={true}
          pictureEnabled={true}
          bandwidthMbps={5.0}
          quantizedTimeSec={10}
          rawManifest={{
            manifestVersion: "rev-seg",
            entries: [
              {
                tier: "proxy_540p",
                uri: "/api/review/tok-1/540p/seg-10.mp4",
                segmentIndex: 1,
                segmentHash: "hash-10",
                startSec: 10,
                endSec: 20,
              },
            ],
          }}
        />
      );
    }

    const { container, unmount } = render(<Probe />);
    const video = container.querySelector("video") as HTMLVideoElement | null;
    expect(video).not.toBeNull();
    if (!video) return;

    expect(video).toHaveAttribute("src", "/api/review/tok-1/540p/seg-10.mp4");
    expect(video).toHaveAttribute("data-media-kind", "video");
    expect(video).toHaveAttribute("aria-hidden", "true");
    expect(subscribeSpy).toHaveBeenCalledTimes(1);

    const media = stubMediaElement(video, { currentTime: 0, paused: true });
    act(() => {
      useDawStore.setState({ playheadSec: 14.25, isPlaying: true });
    });
    expect(media.readTime()).toBeCloseTo(4.25, 2);
    expect(media.playSpy).toHaveBeenCalled();
    expect(renderCount).toBe(1);

    act(() => {
      useDawStore.setState({ playheadSec: 14.3, isPlaying: false });
    });
    expect(media.pauseSpy).toHaveBeenCalled();
    expect(renderCount).toBe(1);

    video.playbackRate = 1.04;
    unmount();
    expect(video.playbackRate).toBe(1);
    expect(media.isPaused()).toBe(true);
  });

  it("renders <img> for full_res_still with zero store subscriptions and handles onError fallback & recovery", async () => {
    const user = userEvent.setup();
    const subscribeSpy = vi.spyOn(useDawStore, "subscribe");
    const stillOnlyManifest: RawGuestVideoManifest = {
      manifestVersion: "rev-still",
      entries: [
        {
          tier: "full_res_still",
          uri: "/api/review/tok-1/stills/still-0.jpg",
          segmentIndex: 0,
          segmentHash: "hash-still",
          startSec: 0,
          endSec: 10,
        },
      ],
    };

    const { container, rerender } = render(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        interactionMode="paused"
        rawManifest={stillOnlyManifest}
      />,
    );
    expect(subscribeSpy).not.toHaveBeenCalled();

    const img = container.querySelector("img");
    expect(img).not.toBeNull();
    expect(img).toHaveAttribute("src", "/api/review/tok-1/stills/still-0.jpg");
    expect(img).toHaveAttribute("alt", "");
    expect(img).toHaveAttribute("data-media-kind", "still");
    await expectNoA11yViolations(container);

    // Media error hides the broken <img> and says so, without showing the address.
    fireEvent.error(img as HTMLImageElement);
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).not.toContain("tok-1");

    // Switching to another active URL recovers cleanly; switching to proxy renders <video>.
    rerender(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        bandwidthMbps={5.0}
        rawManifest={GUEST_MANIFEST}
        storageKeyScope="tok-recover"
      />,
    );
    const video = container.querySelector("video");
    expect(video).not.toBeNull();
    expect(video).toHaveAttribute("src", "review/tok-1/540p/seg-0.mp4");

    fireEvent.error(video as HTMLVideoElement);
    expect(container.querySelector("video")).toBeNull();

    // Switching Data Saver loads the 360p entry cleanly.
    await user.click(screen.getByRole("radio", { name: "Save data" }));
    const sdVideo = container.querySelector("video");
    expect(sdVideo).not.toBeNull();
    expect(sdVideo).toHaveAttribute("src", "review/tok-1/360p/seg-0.mp4");
    fireEvent.loadedData(sdVideo as HTMLVideoElement);

    // Gated/unavailable/paused render zero media elements and zero store subscriptions.
    subscribeSpy.mockClear();
    rerender(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        rawManifest={{
          manifestVersion: "rev-proxy-only",
          entries: [
            {
              tier: "proxy_360p",
              uri: "review/tok-1/360p/seg-0.mp4",
              segmentIndex: 0,
            },
          ],
        }}
        egressExhausted={true}
      />,
    );
    expect(container.querySelector("img")).toBeNull();
    expect(container.querySelector("video")).toBeNull();
    expect(subscribeSpy).not.toHaveBeenCalled();
  });

  it("shows fallback notice and Retry picture on <img> still and <video> proxy errors and remounts media cleanly", async () => {
    const user = userEvent.setup();
    const stillManifest: RawGuestVideoManifest = {
      manifestVersion: "rev-still-retry",
      entries: [
        {
          tier: "full_res_still",
          uri: "/api/review/tok-1/stills/still-retry.jpg",
          segmentIndex: 0,
          segmentHash: "hash-still",
          startSec: 0,
          endSec: 10,
        },
      ],
    };

    const { container, rerender } = render(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        interactionMode="paused"
        rawManifest={stillManifest}
      />,
    );

    const firstImg = container.querySelector("img");
    expect(firstImg).not.toBeNull();
    fireEvent.error(firstImg as HTMLImageElement);

    expect(container.querySelector("img")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Picture couldn't load; audio review stays active.",
    );
    await expectNoA11yViolations(container);

    await user.click(screen.getByRole("button", { name: "Retry picture" }));
    const retriedImg = container.querySelector("img");
    expect(retriedImg).not.toBeNull();
    expect(retriedImg).not.toBe(firstImg);
    expect(
      screen.queryByRole("button", { name: "Retry picture" }),
    ).not.toBeInTheDocument();
    fireEvent.load(retriedImg as HTMLImageElement);
    expect(container.querySelector("img")).toBe(retriedImg);

    // Retry flow on <video> proxy tier remounts video element on retry and recovers on loadedData.
    rerender(
      <ReviewPictureView
        videoEnabled={true}
        pictureEnabled={true}
        bandwidthMbps={5.0}
        rawManifest={GUEST_MANIFEST}
        storageKeyScope="tok-video-retry"
      />,
    );
    const firstVideo = container.querySelector("video");
    expect(firstVideo).not.toBeNull();
    fireEvent.error(firstVideo as HTMLVideoElement);
    expect(container.querySelector("video")).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Picture couldn't load; audio review stays active.",
    );

    await user.click(screen.getByRole("button", { name: "Retry picture" }));
    const retriedVideo = container.querySelector("video");
    expect(retriedVideo).not.toBeNull();
    expect(retriedVideo).not.toBe(firstVideo);
    fireEvent.loadedData(retriedVideo as HTMLVideoElement);
    expect(container.querySelector("video")).toBe(retriedVideo);
    await expectNoA11yViolations(container);
  });
});
