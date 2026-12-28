import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { noComposer } from "../../test/composerStore";
import {
  minimalProject,
  sampleComment,
  sampleTrack,
} from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import type { GuestReviewPicturePayload } from "../../types/reviewPicture";
import { ReviewHost } from "./ReviewHost";

const PAYLOAD: GuestReviewPicturePayload = {
  enabled: true,
  cameraId: "cam-host",
  manifest: {
    manifestVersion: "rev-v2",
    entries: [
      {
        tier: "proxy_360p",
        uri: "review/tok-stage/360p/seg-0.mp4",
        segmentIndex: 0,
        segmentHash: "h-360",
        bytes: 800_000,
        startSec: 0,
        endSec: 10,
      },
      {
        tier: "full_res_still",
        uri: "review/tok-stage/stills/still-0.jpg",
        segmentIndex: 0,
        segmentHash: "h-still",
        startSec: 0,
        endSec: 10,
      },
    ],
  },
};

function setupGuest(
  mode: string,
  caps: string[],
  payload: GuestReviewPicturePayload | null,
) {
  useDawStore.getState().hydrate(
    "share:tok-stage",
    minimalProject({
      comments: [sampleComment()],
      timeline_duration_sec: 120,
      tracks: [sampleTrack()],
      review_picture: payload,
    }),
    mode,
    caps,
  );
  useDawStore.setState({
    stage: "review",
    playheadSec: 0,
    selection: null,
    ...noComposer,
  });
}

describe("ReviewHost picture wiring (VID-17 Slice 2)", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    useDawStore.setState({ handheldLandscape: false });
    window.localStorage.clear();
  });

  it("renders zero picture DOM nodes or storage reads on audio-only or Deliver Listen ReviewHost", () => {
    stubViewportShell("desktop");
    const getItemSpy = vi.spyOn(Storage.prototype, "getItem");

    setupGuest("comment", ["play", "view", "comment"], PAYLOAD);
    const { unmount } = render(<ReviewHost guestShare videoEnabled={false} />);
    expect(screen.queryByRole("region", { name: "Review picture" })).toBeNull();
    unmount();

    setupGuest("deliver_listen", ["play", "view"], PAYLOAD);
    render(<ReviewHost guestShare videoEnabled={true} />);
    expect(screen.queryByRole("region", { name: "Review picture" })).toBeNull();
    expect(
      getItemSpy.mock.calls.filter(([k]) =>
        String(k).startsWith("sharecut:review-picture:save-data:"),
      ),
    ).toEqual([]);
  });

  it("mounts ReviewPictureView in both desktop and phone GuestListen ReviewHost and passes axe", async () => {
    stubViewportShell("desktop");
    setupGuest("comment", ["play", "view", "comment"], PAYLOAD);
    const { container: desktopContainer, unmount } = render(
      <>
        <h1 className="sr-only">Review</h1>
        <ReviewHost guestShare videoEnabled={true} />
      </>,
    );
    expect(
      screen.getByRole("heading", { level: 2, name: "Review picture" }),
    ).toBeInTheDocument();
    await expectNoA11yViolations(desktopContainer);
    unmount();

    stubViewportShell("phone");
    setupGuest("view", ["play", "view"], PAYLOAD);
    const { container: phoneContainer, unmount: unmountPhone } = render(
      <>
        <h1 className="sr-only">Review</h1>
        <ReviewHost guestShare videoEnabled={true} />
      </>,
    );
    expect(
      screen.getByRole("heading", { level: 2, name: "Review picture" }),
    ).toBeInTheDocument();
    await expectNoA11yViolations(phoneContainer);
    unmountPhone();

    // Handheld landscape phone on a wider viewport still caps at phone 360p tier.
    stubViewportShell("desktop");
    setupGuest("view", ["play", "view"], {
      ...PAYLOAD,
      manifest: {
        manifestVersion: "rev-v3",
        entries: [
          ...PAYLOAD.manifest!.entries,
          {
            tier: "proxy_540p",
            uri: "review/tok-stage/540p/seg-0.mp4",
            segmentIndex: 0,
            segmentHash: "h-540",
            bytes: 1_500_000,
            startSec: 0,
            endSec: 10,
          },
        ],
      },
    });
    useDawStore.setState({ handheldLandscape: true, playheadSec: 1 });
    render(
      <>
        <h1 className="sr-only">Review</h1>
        <ReviewHost guestShare videoEnabled={true} />
      </>,
    );
    expect(screen.getByText("360p")).toBeInTheDocument();
  });
});
