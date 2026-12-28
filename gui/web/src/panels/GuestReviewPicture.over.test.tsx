import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { drawReviewCaption, drawReviewOverlay } from "../api";
import { useDawStore } from "../state/dawStore";
import {
  normalizeGuestReviewPicture,
  resetReviewPictureSync,
} from "../state/reviewPictureSync";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import type { GuestReviewPicturePayload } from "../types/project";
import { GuestReviewPicture } from "./GuestReviewPicture";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  drawReviewOverlay: vi.fn(),
  drawReviewCaption: vi.fn(),
}));

type Manifest = NonNullable<GuestReviewPicturePayload["manifest"]>;

const filesOf = (cameraId: string, startSec: number, endSec: number) =>
  ["proxy_360p", "full_res_still"].map((tier) => ({
    tier,
    uri: `review/tok/${cameraId}/${tier}`,
    startSec,
    endSec,
    cameraId,
  }));

/** One camera, with b-roll from 0:04, a still from 0:10, a name from 0:14 and two captions. */
const MANIFEST: Manifest = {
  manifestVersion: "rev-1",
  entries: [...filesOf("a", 0, 30), ...filesOf("over-city", 4, 8)],
  frames: [
    {
      startSec: 0,
      endSec: 30,
      tiles: [{ cameraId: "a", width: 1920, height: 1080 }],
    },
  ],
  layers: [
    {
      key: "over-city",
      kind: "broll",
      startSec: 4,
      endSec: 8,
      row: 0,
      look: "city-1",
      clip: {
        cameraId: "over-city",
        width: 1920,
        height: 1080,
        cx: 0.25,
        cy: 0.5,
        zoom: 2,
      },
    },
    {
      key: "over-map",
      kind: "still",
      startSec: 10,
      endSec: 13,
      row: 0,
      look: "map-1",
    },
    {
      key: "over-name",
      kind: "lower_third",
      startSec: 14,
      endSec: 18,
      row: 0,
      look: "name-1",
      name: "Ana Diaz",
    },
  ],
  captions: [
    { key: "cap-1", startSec: 1, endSec: 2, lines: ["Hello", "there"] },
    { key: "cap-2", startSec: 20, endSec: 22, lines: ["Bye"] },
  ],
  captionLook: "white",
};

function seed(
  playheadSec: number,
  manifest: Manifest = MANIFEST,
  picture: Partial<GuestReviewPicturePayload> = {},
) {
  useDawStore.setState({
    projectPath: "share:tok",
    guestMode: "comment",
    shareCapabilities: ["view", "comment", "reply"],
    frozenReview: false,
    playheadSec,
    project: minimalProject({
      review_picture: normalizeGuestReviewPicture({
        enabled: true,
        cameraId: "a",
        aspectRatio: "16:9",
        manifest,
        ...picture,
      }),
    }),
  });
}
const mount = () =>
  render(<GuestReviewPicture guestShare videoEnabled />).container;
const at = (playheadSec: number, isPlaying = false) =>
  act(async () => useDawStore.setState({ playheadSec, isPlaying }));
const clipVideo = () =>
  document.querySelector<HTMLVideoElement>(".video-monitor-overlay-clip video");
const overlaysAsked = () =>
  vi.mocked(drawReviewOverlay).mock.calls.map(([, { id }]) => id);
const captionsAsked = () =>
  vi.mocked(drawReviewCaption).mock.calls.map(([, { key }]) => key);

describe("what lies over the cameras of a review link", () => {
  beforeEach(() => {
    window.localStorage.clear();
    let count = 0;
    URL.createObjectURL = vi.fn(() => `blob:${++count}`);
    URL.revokeObjectURL = vi.fn();
    vi.mocked(drawReviewOverlay).mockImplementation(async () => new Blob());
    vi.mocked(drawReviewCaption).mockImplementation(async () => new Blob());
  });
  afterEach(() => {
    vi.clearAllMocks();
    vi.restoreAllMocks();
    resetReviewPictureSync();
    useDawStore.setState({
      project: null,
      projectPath: "",
      guestMode: null,
      playheadSec: 0,
      isPlaying: false,
    });
  });

  it("shows a still, a name title and captions while the show has them", async () => {
    seed(1.5);
    const container = mount();
    expect(await screen.findByAltText("Hello there")).toBeVisible();

    await at(11);
    expect(await screen.findByAltText("Still picture")).toBeVisible();
    expect(screen.queryByAltText("Hello there")).toBeNull();

    await at(15);
    expect(await screen.findByAltText("Ana Diaz")).toBeVisible();
    await expectNoA11yViolations(container);

    await at(19);
    expect(container.querySelector("img")).toBeNull();
  });

  it("asks for each picture before its time, and not again after the link is read anew", async () => {
    seed(1.5);
    mount();
    await waitFor(() => expect(captionsAsked()).toEqual(["cap-1", "cap-2"]));
    await waitFor(() => expect(overlaysAsked()).toEqual(["over-city"]));

    // Another preview was made, and the edit is the same.
    await act(async () =>
      seed(1.5, {
        ...MANIFEST,
        entries: MANIFEST.entries.slice(0, 3),
        manifestVersion: "rev-2",
      }),
    );
    expect(screen.getByAltText("Hello there")).toBeVisible();
    expect(captionsAsked()).toHaveLength(2);
    expect(overlaysAsked()).toHaveLength(1);
  });

  it("plays b-roll in its crop, over the picture that stands in for it", async () => {
    seed(5);
    mount();
    const picture = await screen.findByAltText("B-roll");
    const video = clipVideo();
    expect(video).toHaveAttribute("src", "review/tok/over-city/proxy_360p");
    expect(video).toHaveAttribute("data-fit", "cover");
    expect(video?.style.getPropertyValue("--slot-media-width")).toBe(
      "200.0000%",
    );
    // Where the video can't load, the picture stays.
    if (video) fireEvent.error(video);
    expect(picture).toBeVisible();
    expect(clipVideo()).toBeNull();
    expect(screen.queryByText("Picture couldn't load")).toBeNull();
  });

  it.each([
    ["before the first Play", 0, {}, "Auto"],
    ["on Save data", 5, {}, "Save data"],
    [
      "once the link sent all the video it may",
      5,
      { egressExhausted: true },
      "Auto",
    ],
  ])("loads no video of b-roll %s", async (_when, sec, picture, choice) => {
    const startsAtOnce = {
      ...MANIFEST,
      entries: [...filesOf("a", 0, 30), ...filesOf("over-city", 0, 8)],
      layers: MANIFEST.layers?.map((layer) =>
        layer.key === "over-city" ? { ...layer, startSec: 0 } : layer,
      ),
    };
    seed(sec, startsAtOnce, picture);
    mount();
    await userEvent.click(screen.getByRole("radio", { name: choice }));
    expect(await screen.findByAltText("B-roll")).toBeVisible();
    expect(clipVideo()).toBeNull();
  });

  it("asks for nothing once the picture is off", async () => {
    window.localStorage.setItem(
      "sharecut:review-picture:save-data:share:tok",
      "off",
    );
    seed(1.5);
    const container = mount();
    await at(5, true);
    await at(15, true);
    expect(container.querySelector("video, img")).toBeNull();
    expect(overlaysAsked()).toEqual([]);
    expect(captionsAsked()).toEqual([]);
  });

  it("shows the cameras where an overlay can't be drawn", async () => {
    vi.mocked(drawReviewOverlay).mockRejectedValue(new Error("gone"));
    seed(11);
    const container = mount();
    await waitFor(() => expect(overlaysAsked().length).toBeGreaterThan(1));
    await act(async () => undefined);
    expect(container.querySelector(".video-monitor-overlay-layer")).toBeNull();
    expect(container.querySelector("video")).toHaveAttribute(
      "src",
      "review/tok/a/proxy_360p",
    );
  });

  it("asks for nothing over a version published before links showed it", async () => {
    const { layers, captions, captionLook, ...before } = MANIFEST;
    expect([layers, captions, captionLook]).not.toContain(undefined);
    seed(5, before);
    const container = mount();
    await at(15);
    expect(container.querySelector("video")).not.toBeNull();
    expect(overlaysAsked()).toEqual([]);
    expect(captionsAsked()).toEqual([]);
  });
});
