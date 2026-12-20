import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import type { GuestReviewPicturePayload } from "../types/project";
import { GuestReviewPicture } from "./GuestReviewPicture";

const PAYLOAD: GuestReviewPicturePayload = {
  enabled: true,
  cameraId: "cam-host",
  manifest: {
    manifestVersion: "rev-v1",
    entries: [
      {
        tier: "proxy_1080p_local",
        uri: "/var/host/raw-4k.mov",
        localOnly: true,
      },
      {
        tier: "proxy_360p",
        uri: "review/tok-1/360p/seg-0.mp4",
        segmentIndex: 0,
        segmentHash: "hash-360",
        bytes: 900_000,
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
  },
};

function hydrateGuest(
  mode: string | null,
  caps: string[] | null,
  path = "share:tok-1",
  payload: GuestReviewPicturePayload | null = PAYLOAD,
) {
  useDawStore
    .getState()
    .hydrate(path, minimalProject({ review_picture: payload }), mode, caps);
}

describe("GuestReviewPicture", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
    window.localStorage.clear();
  });

  it("renders null with zero video storage reads on host, video-off, Deliver Listen, or unsafe manifest", () => {
    const getItemSpy = vi.spyOn(Storage.prototype, "getItem");

    hydrateGuest(null, null, "/episodes/ep-1/episode.sharecut", PAYLOAD);
    const { container: hostContainer, unmount: unmountHost } = render(
      <main>
        <GuestReviewPicture videoEnabled={true} />
      </main>,
    );
    expect(hostContainer.querySelector("section")).toBeNull();
    unmountHost();

    hydrateGuest(
      "comment",
      ["play", "view", "comment"],
      "share:tok-1",
      PAYLOAD,
    );
    const { container: videoOff, unmount: unmountVideoOff } = render(
      <main>
        <GuestReviewPicture videoEnabled={false} />
      </main>,
    );
    expect(videoOff.querySelector("section")).toBeNull();
    unmountVideoOff();

    hydrateGuest(
      "deliver_listen",
      ["play", "view"],
      "share:tok-listen",
      PAYLOAD,
    );
    const { container: deliverListen, unmount: unmountListen } = render(
      <main>
        <GuestReviewPicture videoEnabled={true} />
      </main>,
    );
    expect(deliverListen.querySelector("section")).toBeNull();
    unmountListen();

    hydrateGuest("view", ["play"], "share:tok-play", PAYLOAD);
    const { container: playOnly, unmount: unmountPlayOnly } = render(
      <main>
        <GuestReviewPicture videoEnabled={true} />
      </main>,
    );
    expect(playOnly.querySelector("section")).toBeNull();
    unmountPlayOnly();

    hydrateGuest("comment", ["play", "view", "comment"], "share:tok-unsafe", {
      enabled: true,
      manifest: {
        manifestVersion: "rev-bad",
        entries: [{ tier: "original", uri: "file:///Volumes/RAW/a.mov" }],
      },
    });
    const { container: unsafeOnly, unmount: unmountUnsafe } = render(
      <main>
        <GuestReviewPicture videoEnabled={true} />
      </main>,
    );
    expect(unsafeOnly.querySelector("section")).toBeNull();
    unmountUnsafe();

    expect(
      getItemSpy.mock.calls.filter(([k]) =>
        String(k).startsWith("sharecut:review-picture:save-data:"),
      ),
    ).toEqual([]);
  });

  it("mounts ReviewPictureView with h2 heading, Save-Data persistence, frame anchor, and axe clean", async () => {
    hydrateGuest(
      "comment",
      ["play", "view", "comment"],
      "share:tok-1",
      PAYLOAD,
    );
    const onAttach = vi.fn();
    const user = userEvent.setup();

    const { container } = render(
      <>
        <h1 className="sr-only">Review</h1>
        <main>
          <GuestReviewPicture
            videoEnabled={true}
            currentTimeSec={4.5}
            onAttachFrame={onAttach}
          />
        </main>
      </>,
    );

    expect(
      screen.getByRole("heading", { level: 2, name: "Review picture" }),
    ).toBeInTheDocument();
    expect(screen.getByText("review/tok-1/360p/seg-0.mp4")).toBeInTheDocument();
    expect(container.querySelector("video")).toHaveAttribute(
      "src",
      "review/tok-1/360p/seg-0.mp4",
    );
    expect(container.textContent).not.toContain("/var/host");

    await user.click(screen.getByRole("radio", { name: "Save data" }));
    expect(
      window.localStorage.getItem(
        "sharecut:review-picture:save-data:share:tok-1",
      ),
    ).toBe("save_data");

    await user.click(
      screen.getByRole("button", { name: "Attach frame to comment" }),
    );
    expect(onAttach).toHaveBeenCalledTimes(1);

    await expectNoA11yViolations(container);
  });

  it("reads shareVideoEnabled from store on guest shares when videoEnabled prop is omitted", () => {
    useDawStore
      .getState()
      .hydrate(
        "share:tok-store",
        minimalProject({ review_picture: PAYLOAD }),
        "comment",
        ["view", "comment"],
        null,
        false,
        false,
      );
    const { container: offContainer, unmount: unmountOff } = render(
      <GuestReviewPicture guestShare />,
    );
    expect(offContainer.querySelector("section")).toBeNull();
    unmountOff();

    useDawStore
      .getState()
      .hydrate(
        "share:tok-store",
        minimalProject({ review_picture: PAYLOAD }),
        "comment",
        ["view", "comment"],
        null,
        false,
        true,
      );
    render(
      <main>
        <GuestReviewPicture guestShare />
      </main>,
    );
    expect(
      screen.getByRole("heading", { level: 2, name: "Review picture" }),
    ).toBeInTheDocument();
  });
});
