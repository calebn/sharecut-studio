import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import type { RawGuestVideoManifest } from "../video/reviewPicture";
import { ReviewPictureView } from "./ReviewPictureView";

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
    expect(screen.getByText("review/tok-1/540p/seg-0.mp4")).toBeInTheDocument();
    expect(container.textContent).not.toContain("/var/host");

    await user.click(screen.getByRole("radio", { name: "Save data" }));
    expect(screen.getByText("360p")).toBeInTheDocument();
    expect(screen.getByText("review/tok-1/360p/seg-0.mp4")).toBeInTheDocument();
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
    expect(
      screen.getByText(
        /Attached frame @ 6\.50s \(rev-v2\): review\/tok-1\/stills\/still-0\.jpg/,
      ),
    ).toBeInTheDocument();

    await expectNoA11yViolations(container);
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
    ).toBeDisabled();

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
});
