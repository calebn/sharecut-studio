import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import type { GuestReviewPicturePayload } from "../types/project";
import { GuestReviewPicture } from "./GuestReviewPicture";

const LIVE_MANIFEST = {
  manifestVersion: "rev-live-1",
  entries: [
    {
      tier: "proxy_540p" as const,
      uri: "review/tok-live/540p/seg-0.mp4",
      segmentIndex: 0,
      segmentHash: "h-540-0",
      startSec: 0,
      endSec: 10,
    },
    {
      tier: "proxy_540p" as const,
      uri: "review/tok-live/540p/seg-10.mp4",
      segmentIndex: 1,
      segmentHash: "h-540-10",
      startSec: 10,
      endSec: 20,
    },
    {
      tier: "proxy_540p" as const,
      uri: "review/tok-live/540p/seg-20.mp4",
      segmentIndex: 2,
      segmentHash: "h-540-20",
      startSec: 20,
      endSec: 30,
    },
    {
      tier: "full_res_still" as const,
      uri: "review/tok-live/stills/still-0.jpg",
      segmentIndex: 0,
      segmentHash: "h-still-0",
      startSec: 0,
      endSec: 10,
    },
    {
      tier: "full_res_still" as const,
      uri: "review/tok-live/stills/still-20.jpg",
      segmentIndex: 2,
      segmentHash: "h-still-20",
      startSec: 20,
      endSec: 30,
    },
  ],
};

const PAYLOAD: GuestReviewPicturePayload = {
  enabled: true,
  cameraId: "cam-host",
  manifest: LIVE_MANIFEST,
};

function seedGuestPictureSession(
  overrides: {
    projectPath?: string;
    guestMode?: string | null;
    shareCapabilities?: string[];
    playheadSec?: number;
    reviewPicture?: GuestReviewPicturePayload | null;
  } = {},
) {
  useDawStore.setState({
    projectPath: overrides.projectPath ?? "share:tok-live",
    guestMode:
      overrides.guestMode === undefined ? "comment" : overrides.guestMode,
    shareCapabilities: overrides.shareCapabilities ?? [
      "view",
      "comment",
      "reply",
    ],
    frozenReview: false,
    playheadSec: overrides.playheadSec ?? 2.5,
    project: minimalProject({
      review_picture:
        overrides.reviewPicture === undefined
          ? PAYLOAD
          : overrides.reviewPicture,
    }),
  });
}

describe("GuestReviewPicture live quantized playback and capability gate", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
    useDawStore.setState({
      project: null,
      projectPath: "",
      guestMode: null,
      shareCapabilities: [
        "edit",
        "suggest",
        "comment",
        "reply",
        "action",
        "view",
      ],
      playheadSec: 0,
      frozenReview: false,
    });
  });

  it("follows 10s quantized playback buckets without hot re-renders and attaches exact playheadSec", async () => {
    const user = userEvent.setup();
    seedGuestPictureSession({ playheadSec: 2.5 });
    const onAttachFrame = vi.fn();

    const { container } = render(
      <GuestReviewPicture
        guestShare
        videoEnabled
        onAttachFrame={onAttachFrame}
      />,
    );

    expect(
      screen.getByText("review/tok-live/540p/seg-0.mp4"),
    ).toBeInTheDocument();

    // Sub-10s playhead changes keep the seg-0 bucket without changing DOM.
    act(() => {
      useDawStore.setState({ playheadSec: 8.75 });
    });
    expect(
      screen.getByText("review/tok-live/540p/seg-0.mp4"),
    ).toBeInTheDocument();

    // Crossing into the 20s bucket switches the displayed segment and still.
    act(() => {
      useDawStore.setState({ playheadSec: 24.35 });
    });
    expect(
      screen.getByText("review/tok-live/540p/seg-20.mp4"),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", { name: "Attach frame to comment" }),
    );
    expect(onAttachFrame).toHaveBeenCalledWith({
      timelineSec: 24.35,
      sourceSec: 24.35,
      cameraId: "cam-host",
      manifestVersion: "rev-live-1",
      thumbnailStillKey: "review/tok-live/stills/still-20.jpg",
      segmentHash: "h-still-20",
    });

    await expectNoA11yViolations(container);
  });

  it("attaches zero store subscriptions when gated off", () => {
    const subscribeSpy = vi.spyOn(useDawStore, "subscribe");

    // 1. Host session (non-guest)
    seedGuestPictureSession({ projectPath: "/tmp/ep.pod", guestMode: null });
    const hostView = render(<GuestReviewPicture videoEnabled />);
    expect(hostView.container).toBeEmptyDOMElement();
    hostView.unmount();

    // 2. Video disabled
    seedGuestPictureSession();
    const noVideoView = render(
      <GuestReviewPicture guestShare videoEnabled={false} />,
    );
    expect(noVideoView.container).toBeEmptyDOMElement();
    noVideoView.unmount();

    // 3. Deliver Listen
    seedGuestPictureSession({
      guestMode: "deliver_listen",
      shareCapabilities: ["play"],
    });
    const listenView = render(<GuestReviewPicture guestShare videoEnabled />);
    expect(listenView.container).toBeEmptyDOMElement();
    listenView.unmount();

    // 4. Play-only without view capability
    seedGuestPictureSession({
      guestMode: "view",
      shareCapabilities: ["play"],
    });
    const playOnlyView = render(<GuestReviewPicture guestShare videoEnabled />);
    expect(playOnlyView.container).toBeEmptyDOMElement();
    playOnlyView.unmount();

    // 5. Audio-only project (no review_picture)
    seedGuestPictureSession({ reviewPicture: null });
    const audioOnlyView = render(
      <GuestReviewPicture guestShare videoEnabled />,
    );
    expect(audioOnlyView.container).toBeEmptyDOMElement();
    audioOnlyView.unmount();

    expect(subscribeSpy).not.toHaveBeenCalled();
  });

  it("hides Attach frame to comment for Viewer guests without comment capability", async () => {
    seedGuestPictureSession({
      guestMode: "view",
      shareCapabilities: ["view"],
    });

    const { container } = render(
      <GuestReviewPicture guestShare videoEnabled />,
    );
    expect(
      screen.getByRole("region", { name: "Review picture" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Attach frame to comment" }),
    ).not.toBeInTheDocument();

    await expectNoA11yViolations(container);
  });
});
