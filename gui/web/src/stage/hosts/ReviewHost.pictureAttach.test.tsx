import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const wire = vi.hoisted(() => ({
  createComment: vi.fn(),
}));

vi.mock("../../api/comments", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/comments")>()),
  createComment: wire.createComment,
}));

import { dispatchComposer } from "../../commands/composer";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import {
  minimalProject,
  sampleComment,
  sampleTrack,
} from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import type { GuestReviewPicturePayload } from "../../types/reviewPicture";
import { ReviewHost } from "./ReviewHost";

const PICTURE_MANIFEST = {
  manifestVersion: "rev-host-1",
  entries: [
    {
      tier: "proxy_540p" as const,
      uri: "review/tok-host/540p/seg-20.mp4",
      segmentIndex: 2,
      segmentHash: "h-540-20",
      startSec: 20,
      endSec: 30,
    },
    {
      tier: "full_res_still" as const,
      uri: "review/tok-host/stills/still-20.jpg",
      segmentIndex: 2,
      segmentHash: "h-still-20",
      startSec: 20,
      endSec: 30,
    },
  ],
};

const PICTURE_PAYLOAD: GuestReviewPicturePayload = {
  enabled: true,
  cameraId: "cam-host",
  manifest: PICTURE_MANIFEST,
};

function setupGuestReview(options: {
  guestMode: "comment" | "view";
  shareCapabilities: string[];
  playheadSec?: number;
}) {
  useDawStore.setState({
    projectPath: "share:tok-host",
    guestMode: options.guestMode,
    shareCapabilities: options.shareCapabilities,
    frozenReview: false,
    playheadSec: options.playheadSec ?? 24.35,
    project: minimalProject({
      tracks: [sampleTrack()],
      timeline_duration_sec: 120,
      review_picture: PICTURE_PAYLOAD,
    }),
  });
}

describe("ReviewHost default picture-frame attachment", () => {
  beforeEach(() => {
    window.localStorage.clear();
    stubViewportShell("desktop");
    wire.createComment.mockReset();
    wire.createComment.mockImplementation(
      async (
        _path: string,
        input: {
          body: string;
          author: string;
          timelineStart: number;
          timelineEnd: number | null;
        },
      ) =>
        sampleComment({
          id: "c-new",
          body: input.body,
          author: input.author,
          timeline_start: input.timelineStart,
          timeline_end: input.timelineEnd,
        }),
    );
  });

  afterEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
    dispatchComposer({ type: "reset" });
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
      sourcePreview: null,
      sourcePreviewPositionSec: 0,
    });
  });

  it("opens and anchors the composer at playheadSec, displays removable badge, and clears on post", async () => {
    const user = userEvent.setup();
    setupGuestReview({
      guestMode: "comment",
      shareCapabilities: ["view", "comment", "reply"],
      playheadSec: 24.35,
    });

    const { container } = render(
      <ReviewHost guestShare videoEnabled reviewPicture={PICTURE_PAYLOAD} />,
    );

    await user.click(
      screen.getByRole("button", { name: "Attach frame to comment" }),
    );

    const textarea = screen.getByRole("textbox", { name: "Comment" });
    expect(textarea).toHaveFocus();
    expect(useDawStore.getState().commentDraft).toMatchObject({
      startSec: 24.35,
      endSec: null,
    });
    expect(screen.getByText("Picture frame @ 0:24")).toBeInTheDocument();

    await expectNoA11yViolations(container);

    // Clicking Remove clears the attached frame chip while keeping composer focus.
    await user.click(
      screen.getByRole("button", {
        name: "Remove attached picture frame at 0:24",
      }),
    );
    expect(screen.queryByText("Picture frame @ 0:24")).not.toBeInTheDocument();
    expect(textarea).toHaveFocus();

    // Attach again, then post: attachment clears on successful post.
    await user.click(
      screen.getByRole("button", { name: "Attach frame to comment" }),
    );
    expect(screen.getByText("Picture frame @ 0:24")).toBeInTheDocument();

    await user.type(
      screen.getByRole("textbox", { name: "Comment" }),
      "Cut this camera jump",
    );
    await user.click(screen.getByRole("button", { name: "Post" }));

    await waitFor(() => {
      expect(wire.createComment).toHaveBeenCalledTimes(1);
    });
    expect(wire.createComment.mock.calls[0]?.[1]).toMatchObject({
      body: "Cut this camera jump",
      timelineStart: 24.35,
      timelineEnd: null,
    });
    await waitFor(() => {
      expect(
        screen.queryByText("Picture frame @ 0:24"),
      ).not.toBeInTheDocument();
    });
  });

  it("attaches the frame on screen while a suggestion's before or after plays", async () => {
    const user = userEvent.setup();
    setupGuestReview({
      guestMode: "comment",
      shareCapabilities: ["view", "comment", "reply"],
      playheadSec: 80,
    });
    useDawStore.setState({
      sourcePreview: {
        startSec: 0,
        endSec: 4,
        playing: true,
        places: [{ atSec: 0, showSec: 23 }],
      } as never,
      sourcePreviewPositionSec: 2,
    });
    render(
      <ReviewHost guestShare videoEnabled reviewPicture={PICTURE_PAYLOAD} />,
    );
    await user.click(
      screen.getByRole("button", { name: "Attach frame to comment" }),
    );
    expect(screen.getByText("Picture frame @ 0:25")).toBeInTheDocument();
    expect(useDawStore.getState().commentDraft?.startSec).toBeCloseTo(25, 1);
  });

  it("clears attached frame when project switches and hides attach button for Viewer", async () => {
    const user = userEvent.setup();
    setupGuestReview({
      guestMode: "comment",
      shareCapabilities: ["view", "comment", "reply"],
      playheadSec: 24.35,
    });

    render(
      <ReviewHost guestShare videoEnabled reviewPicture={PICTURE_PAYLOAD} />,
    );

    await user.click(
      screen.getByRole("button", { name: "Attach frame to comment" }),
    );
    expect(screen.getByText("Picture frame @ 0:24")).toBeInTheDocument();

    // Project switch clears attached frame state cleanly.
    act(() => {
      useDawStore.setState({
        projectPath: "share:tok-other",
      });
    });
    expect(screen.queryByText("Picture frame @ 0:24")).not.toBeInTheDocument();

    // Viewer guest cannot attach frames.
    act(() => {
      useDawStore.setState({
        projectPath: "share:tok-host",
        guestMode: "view",
        shareCapabilities: ["view"],
      });
    });
    expect(
      screen.queryByRole("button", { name: "Attach frame to comment" }),
    ).not.toBeInTheDocument();
  });

  it("preserves explicit onAttachPictureFrame override when supplied", async () => {
    const user = userEvent.setup();
    const overrideSpy = vi.fn();
    setupGuestReview({
      guestMode: "comment",
      shareCapabilities: ["view", "comment", "reply"],
      playheadSec: 24.35,
    });

    render(
      <ReviewHost
        guestShare
        videoEnabled
        reviewPicture={PICTURE_PAYLOAD}
        onAttachPictureFrame={overrideSpy}
      />,
    );

    await user.click(
      screen.getByRole("button", { name: "Attach frame to comment" }),
    );
    expect(overrideSpy).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("Picture frame @ 0:24")).not.toBeInTheDocument();
  });
});
