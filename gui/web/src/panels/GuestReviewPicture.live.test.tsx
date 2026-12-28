import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import {
  normalizeGuestReviewPicture,
  readGuestReviewPictureSeed,
  rememberGuestReviewPicture,
  resetReviewPictureSync,
} from "../state/reviewPictureSync";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import type { HistoryEntryId } from "../types/project";
import type { GuestReviewPicturePayload } from "../types/reviewPicture";
import { rememberSharingPaused } from "../utils/pausedShares";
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
    resetReviewPictureSync();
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

    expect(container.querySelector("video")).toHaveAttribute(
      "src",
      "review/tok-live/540p/seg-0.mp4",
    );

    // Sub-10s playhead changes keep the seg-0 bucket without changing DOM.
    act(() => {
      useDawStore.setState({ playheadSec: 8.75 });
    });
    expect(container.querySelector("video")).toHaveAttribute(
      "src",
      "review/tok-live/540p/seg-0.mp4",
    );

    // Crossing into the 20s bucket switches the displayed segment and still.
    act(() => {
      useDawStore.setState({ playheadSec: 24.35 });
    });
    expect(container.querySelector("video")).toHaveAttribute(
      "src",
      "review/tok-live/540p/seg-20.mp4",
    );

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

  it("jumps inside the file at a cut, switches cameras, and says so when there is no picture", async () => {
    const user = userEvent.setup();
    const entry = { tier: "proxy_540p" as const, segmentHash: "h" };
    seedGuestPictureSession({
      playheadSec: 1,
      reviewPicture: {
        ...PAYLOAD,
        manifest: {
          manifestVersion: "rev-cut",
          entries: [
            {
              ...entry,
              uri: "review/tok-live/left/seg-0.mp4",
              segmentIndex: 0,
              startSec: 0,
              endSec: 3,
              cameraId: "left",
            },
            {
              ...entry,
              uri: "review/tok-live/left/seg-0.mp4",
              segmentIndex: 1,
              startSec: 3,
              endSec: 5,
              mediaStartSec: 7,
              cameraId: "left",
            },
            {
              ...entry,
              uri: "review/tok-live/right/seg-4.mp4",
              segmentIndex: 2,
              startSec: 5,
              endSec: 9,
              mediaStartSec: 2,
              cameraId: "right",
            },
          ],
        },
      },
    });
    const onAttachFrame = vi.fn();
    const { container } = render(
      <GuestReviewPicture
        guestShare
        videoEnabled
        onAttachFrame={onAttachFrame}
      />,
    );
    const video = () => {
      const found = container.querySelector("video");
      if (!found) throw new Error("no video");
      return found;
    };
    const first = video();
    expect(first.currentTime).toBeCloseTo(1, 5);

    act(() => {
      useDawStore.setState({ playheadSec: 3.5 });
    });
    expect(video()).toBe(first);
    expect(first.currentTime).toBeCloseTo(7.5, 5);

    act(() => {
      useDawStore.setState({ playheadSec: 6 });
    });
    expect(video().getAttribute("src")).toBe("review/tok-live/right/seg-4.mp4");
    expect(video().currentTime).toBeCloseTo(3, 5);
    await user.click(
      screen.getByRole("button", { name: "Attach frame to comment" }),
    );
    expect(onAttachFrame).toHaveBeenCalledWith(
      expect.objectContaining({ cameraId: "right", timelineSec: 6 }),
    );

    act(() => {
      useDawStore.setState({ playheadSec: 12 });
    });
    expect(container.querySelector("video")).toBeNull();
    expect(
      screen.getByText("No picture here; audio continues."),
    ).toBeInTheDocument();
  });

  it("starts with the small preview on mobile data", () => {
    const connection = { type: "cellular", effectiveType: "4g", downlink: 10 };
    vi.stubGlobal("navigator", { onLine: true, connection });
    try {
      seedGuestPictureSession({
        playheadSec: 2,
        reviewPicture: {
          ...PAYLOAD,
          manifest: {
            manifestVersion: "rev-both",
            entries: [
              ...LIVE_MANIFEST.entries.slice(0, 1),
              {
                tier: "proxy_360p" as const,
                uri: "review/tok-live/360p/seg-0.mp4",
                segmentIndex: 0,
                startSec: 0,
                endSec: 10,
              },
            ],
          },
        },
      });
      const { container } = render(
        <GuestReviewPicture guestShare videoEnabled />,
      );
      expect(container.querySelector("video")?.getAttribute("src")).toBe(
        "review/tok-live/360p/seg-0.mp4",
      );
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("keeps the last picture up when playback stops at the end", () => {
    seedGuestPictureSession({ playheadSec: 30 });
    const { container } = render(
      <GuestReviewPicture guestShare videoEnabled />,
    );
    const video = container.querySelector("video");
    expect(video?.getAttribute("src")).toBe("review/tok-live/540p/seg-20.mp4");
    expect(video?.currentTime).toBeCloseTo(10, 5);
  });

  it("shows a cheaper preview where the chosen size isn't ready", () => {
    seedGuestPictureSession({
      playheadSec: 12,
      reviewPicture: {
        ...PAYLOAD,
        manifest: {
          manifestVersion: "rev-partial",
          entries: [
            ...LIVE_MANIFEST.entries.slice(0, 1),
            {
              tier: "proxy_360p" as const,
              uri: "review/tok-live/360p/seg-10.mp4",
              segmentIndex: 1,
              startSec: 10,
              endSec: 20,
            },
          ],
        },
      },
    });
    const { container } = render(
      <GuestReviewPicture guestShare videoEnabled />,
    );
    expect(container.querySelector("video")?.getAttribute("src")).toBe(
      "review/tok-live/360p/seg-10.mp4",
    );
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

  describe("while the show goes on", () => {
    const playTo = (playheadSec: number, isPlaying = true) =>
      act(() => useDawStore.setState({ playheadSec, isPlaying }));
    const mount = () => {
      vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
      vi.spyOn(HTMLMediaElement.prototype, "pause").mockReturnValue();
      vi.spyOn(HTMLMediaElement.prototype, "readyState", "get").mockReturnValue(
        2,
      );
      const { container } = render(
        <GuestReviewPicture guestShare videoEnabled />,
      );
      const video = (which: string) =>
        container.querySelector(`video${which}`) as HTMLVideoElement;
      return {
        container,
        on: () => video(":not([data-pending])"),
        ahead: () => video("[data-pending]"),
      };
    };
    afterEach(() => useDawStore.setState({ isPlaying: false }));

    it("has the next ten seconds ready, and never more than those", () => {
      seedGuestPictureSession({ playheadSec: 5 });
      const view = mount();
      fireEvent.loadedData(view.on());
      const first = view.on();
      playTo(6);
      expect(view.ahead()).toBeNull();
      playTo(7.5);
      const next = view.ahead();
      expect(next).toHaveAttribute("src", "review/tok-live/540p/seg-10.mp4");
      expect(next).toHaveAttribute("preload", "auto");
      // A guest who pauses keeps what is there and loads nothing more.
      playTo(7.6, false);
      expect(view.container.querySelectorAll("video")).toHaveLength(2);
      playTo(9.9);
      expect(view.on()).toBe(first);
      playTo(10.02);
      expect(view.on()).toBe(next);
      expect(view.ahead()).toBe(first);
      expect(first).toHaveAttribute("src", "review/tok-live/540p/seg-0.mp4");
    });

    it("says nothing of a video that fails ahead until the show gets there", () => {
      seedGuestPictureSession({ playheadSec: 8 });
      const fetched = vi
        .spyOn(globalThis, "fetch")
        .mockImplementation(async () =>
          Response.json({ review_picture: PAYLOAD }),
        );
      const view = mount();
      fireEvent.loadedData(view.on());
      playTo(8.6);
      const failed = view.ahead();
      fireEvent.error(failed);
      expect(screen.queryByText(/couldn't load/)).toBeNull();
      expect(fetched).not.toHaveBeenCalled();
      playTo(10.1);
      const again = [...view.container.querySelectorAll("video")].find(
        (video) => video.src.includes("seg-10"),
      ) as HTMLVideoElement;
      expect(again).not.toBe(failed);
      fireEvent.error(again);
      expect(screen.getByText(/couldn't load/)).toBeVisible();
      expect(fetched).toHaveBeenCalledTimes(1);
    });
  });

  describe("after an edit", () => {
    const edited = (id: string) => {
      const edit_head_id = id as HistoryEntryId;
      act(() =>
        useDawStore.setState(({ project }) => ({
          project: project && {
            ...project,
            history: {
              ...project.history,
              head_id: edit_head_id,
              edit_head_id,
            },
          },
        })),
      );
    };
    const wait = (ms: number) =>
      act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
      });
    const answer = (picture: GuestReviewPicturePayload) =>
      vi
        .spyOn(globalThis, "fetch")
        .mockImplementation(async () =>
          Response.json({ review_picture: picture }),
        );
    beforeEach(() => {
      vi.useFakeTimers();
      seedGuestPictureSession({ playheadSec: 5, reviewPicture: null });
      edited("a");
      rememberGuestReviewPicture(
        "share:tok-live",
        normalizeGuestReviewPicture(PAYLOAD),
      );
    });
    afterEach(() => vi.useRealTimers());

    it("shows the new cut a moment after the last one of a burst", async () => {
      const cut = {
        ...PAYLOAD,
        manifest: {
          manifestVersion: "rev-live-2",
          entries: [
            {
              ...LIVE_MANIFEST.entries[2],
              tier: "proxy_540p" as const,
              uri: "review/tok-live/540p/seg-20.mp4",
              startSec: 0,
              endSec: 10,
            },
          ],
        },
      };
      const fetched = answer(cut);
      const { container } = render(
        <GuestReviewPicture guestShare videoEnabled />,
      );
      await wait(5000);
      expect(fetched).not.toHaveBeenCalled();
      for (const head of ["b", "c", "d"]) {
        edited(head);
        await wait(600);
      }
      expect(fetched).not.toHaveBeenCalled();
      await wait(500);
      expect(fetched).toHaveBeenCalledTimes(1);
      expect(container.querySelector("video")).toHaveAttribute(
        "src",
        "review/tok-live/540p/seg-20.mp4",
      );
    });

    it("leaves the picture alone when the edit did not move it, or the link is pinned", async () => {
      const fetched = answer(PAYLOAD);
      const { container } = render(
        <GuestReviewPicture guestShare videoEnabled />,
      );
      const video = container.querySelector("video");
      const seed = readGuestReviewPictureSeed("share:tok-live");
      edited("b");
      await wait(1100);
      expect(fetched).toHaveBeenCalledTimes(1);
      expect(container.querySelector("video")).toBe(video);
      expect(readGuestReviewPictureSeed("share:tok-live")).toBe(seed);

      act(() => {
        useDawStore.setState({ frozenReview: true });
        rememberGuestReviewPicture("share:tok-live", {
          ...PAYLOAD,
          pinnedVersion: {
            versionId: "v1",
            manifestVersion: "rev-live-1",
            expectedSegmentHashes: [],
          },
        });
      });
      edited("c");
      await wait(5000);
      expect(fetched).toHaveBeenCalledTimes(1);
    });

    it("does not ask while the host has paused the link", async () => {
      const fetched = answer(PAYLOAD);
      render(<GuestReviewPicture guestShare videoEnabled />);
      act(() => rememberSharingPaused("tok-live", true));
      edited("b");
      await wait(5000);
      expect(fetched).not.toHaveBeenCalled();
      act(() => rememberSharingPaused("tok-live", false));
    });
  });

  it("switches to stills when the link sent all the video it may", async () => {
    seedGuestPictureSession({ playheadSec: 2.5, reviewPicture: null });
    rememberGuestReviewPicture("share:tok-live", PAYLOAD);
    const fetched = vi.spyOn(globalThis, "fetch").mockImplementation(async () =>
      Response.json({
        review_picture: { ...PAYLOAD, egressExhausted: true },
      }),
    );
    const { container } = render(
      <GuestReviewPicture guestShare videoEnabled />,
    );
    const video = container.querySelector("video");
    if (!video) throw new Error("no video");

    fireEvent.error(video);

    await waitFor(() =>
      expect(container.querySelector("img")).toHaveAttribute(
        "src",
        "review/tok-live/stills/still-0.jpg",
      ),
    );
    expect(fetched.mock.calls[0]?.[0]).toEqual(
      expect.stringContaining("/api/review/tok-live/project"),
    );

    act(() => useDawStore.setState({ playheadSec: 12 }));
    expect(
      await screen.findByText(
        "Video paused to save bandwidth; audio continues unaffected.",
      ),
    ).toBeVisible();
    expect(container.querySelector("video")).toBeNull();

    // The link may send video again: the file that was refused is tried again by itself.
    act(() => useDawStore.setState({ playheadSec: 2.5 }));
    act(() => rememberGuestReviewPicture("share:tok-live", PAYLOAD));
    await waitFor(() =>
      expect(container.querySelector("video")).toHaveAttribute(
        "src",
        "review/tok-live/540p/seg-0.mp4",
      ),
    );
    expect(screen.queryByText(/couldn't load/)).toBeNull();
  });
});
