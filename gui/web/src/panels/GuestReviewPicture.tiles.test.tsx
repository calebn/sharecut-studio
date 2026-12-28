import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { resetReviewPictureSync } from "../state/reviewPictureSync";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import type {
  GuestReviewPictureFrame,
  GuestReviewPicturePayload,
  GuestReviewPictureTile,
} from "../types/reviewPicture";
import { planMonitorFrame, slotPlaceVars } from "../video/monitorFrame";
import { GuestReviewPicture } from "./GuestReviewPicture";

type Entries = NonNullable<GuestReviewPicturePayload["manifest"]>["entries"];

const tile = (
  cameraId: string,
  crop: Partial<GuestReviewPictureTile> = {},
): GuestReviewPictureTile => ({ cameraId, width: 1920, height: 1080, ...crop });

/** Ten second files of one camera from 0:00 on, in both sizes and as a still. */
const filesOf = (
  cameraId: string,
  endSec: number,
  tiers: readonly string[] = ["proxy_360p", "proxy_540p", "full_res_still"],
): Entries =>
  tiers.flatMap((tier) =>
    Array.from({ length: Math.ceil(endSec / 10) }, (_, index) => ({
      tier,
      uri: `review/tok/${cameraId}/${tier}/${index}`,
      startSec: index * 10,
      endSec: Math.min(endSec, index * 10 + 10),
      cameraId,
    })),
  );

/** "a" alone, a grid of all three from 0:15 on, then "b" alone from 0:22 on. */
const FRAMES: readonly GuestReviewPictureFrame[] = [
  { startSec: 0, endSec: 15, tiles: [tile("a")] },
  { startSec: 15, endSec: 22, tiles: [tile("b"), tile("a"), tile("c")] },
  { startSec: 22, endSec: 30, tiles: [tile("b", { whole: true })] },
];
const ENTRIES = [...filesOf("a", 30), ...filesOf("b", 30), ...filesOf("c", 30)];

function seed(
  playheadSec: number,
  {
    frames = FRAMES,
    entries = ENTRIES,
    ...picture
  }: Partial<GuestReviewPicturePayload> & {
    readonly frames?: readonly GuestReviewPictureFrame[];
    readonly entries?: Entries;
  } = {},
) {
  useDawStore.setState({
    projectPath: "share:tok",
    guestMode: "comment",
    shareCapabilities: ["view", "comment", "reply"],
    frozenReview: false,
    playheadSec,
    project: minimalProject({
      review_picture: {
        enabled: true,
        cameraId: "a",
        aspectRatio: "16:9",
        manifest: {
          manifestVersion: "rev-1",
          entries: entries.map((entry, segmentIndex) => ({
            ...entry,
            segmentIndex,
          })),
          frames,
        },
        ...picture,
      },
    }),
  });
}

const playTo = (playheadSec: number, isPlaying = false) =>
  act(() => useDawStore.setState({ playheadSec, isPlaying }));

function mount() {
  const { container } = render(<GuestReviewPicture guestShare videoEnabled />);
  const slots = () => [
    ...container.querySelectorAll<HTMLElement>(".video-monitor-slot"),
  ];
  const media = (within: ParentNode) => [
    ...within.querySelectorAll<HTMLElement>(
      "video:not([data-pending]), img[data-media-kind]",
    ),
  ];
  return {
    container,
    slots,
    /** What each camera on screen shows. */
    shown: () =>
      slots()
        .filter((slot) => slot.dataset["slotKind"] === "camera")
        .map((slot) => media(slot)[0]?.getAttribute("src") ?? null),
    /** What loads out of sight. */
    ahead: () =>
      [
        ...container.querySelectorAll<HTMLElement>(
          "video[data-pending], [data-slot-kind=hidden] video",
        ),
      ].map((video) => video.getAttribute("src")),
    pictureOf: (index: number) =>
      media(slots()[index] as HTMLElement)[0] as HTMLElement,
  };
}

const url = (cameraId: string, index: number, tier = "proxy_360p") =>
  `review/tok/${cameraId}/${tier}/${index}`;

describe("the cameras on screen of a review link", () => {
  beforeEach(() => window.localStorage.clear());
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    resetReviewPictureSync();
    useDawStore.setState({
      project: null,
      projectPath: "",
      guestMode: null,
      playheadSec: 0,
      isPlaying: false,
    });
  });

  it("shows a grid where the host's monitor has it, and one camera alone", async () => {
    seed(3);
    const view = mount();
    expect(view.shown()).toEqual([url("a", 0)]);

    playTo(16);
    expect(view.shown()).toEqual([url("b", 1), url("a", 1), url("c", 1)]);
    const monitor = planMonitorFrame({
      layout: "grid_3up",
      aspectRatio: "16:9",
      cameraIds: ["b", "a", "c"],
      cameras: [],
      cropOf: () => null,
    });
    for (const [index, slot] of view.slots().entries()) {
      const place = monitor.slots[index];
      if (!place) throw new Error("no slot");
      for (const [name, value] of Object.entries(
        slotPlaceVars(place, monitor),
      )) {
        expect(slot.style.getPropertyValue(name)).toBe(value);
      }
    }
    await expectNoA11yViolations(view.container);

    playTo(24);
    expect(view.shown()).toEqual([url("b", 2)]);
    expect(view.pictureOf(0)).toHaveAttribute("data-fit", "contain");
  });

  it("crops each camera as the show does", () => {
    seed(1, {
      frames: [
        {
          startSec: 0,
          endSec: 5,
          tiles: [tile("a", { cx: 0.25, cy: 0.5, zoom: 2 })],
        },
        { startSec: 5, endSec: 10, tiles: [tile("a")] },
      ],
      entries: filesOf("a", 10),
    });
    const view = mount();
    const picture = view.pictureOf(0);
    const cropOf = (name: string) =>
      picture.style.getPropertyValue(`--slot-media-${name}`);
    expect(["left", "top", "width", "height"].map(cropOf)).toEqual([
      "0.0000%",
      "-50.0000%",
      "200.0000%",
      "200.0000%",
    ]);
    // The next shot goes on in the same file, without its crop.
    playTo(6);
    expect(view.pictureOf(0)).toBe(picture);
    expect(picture).toHaveAttribute("data-fit", "cover");
    expect(picture).not.toHaveAttribute("data-framed");
    expect(cropOf("width")).toBe("");
  });

  it("takes the smallest preview for a grid, and goes back to the chosen size after it", () => {
    vi.stubGlobal("navigator", {
      onLine: true,
      connection: { effectiveType: "4g", downlink: 10 },
    });
    // "c" has no small preview: a bigger one is better than none.
    seed(3, {
      entries: [
        ...filesOf("a", 30),
        ...filesOf("b", 30),
        ...filesOf("c", 30, ["proxy_540p"]),
      ],
    });
    const view = mount();
    expect(view.shown()).toEqual([url("a", 0, "proxy_540p")]);
    playTo(16);
    expect(view.shown()).toEqual([
      url("b", 1),
      url("a", 1),
      url("c", 1, "proxy_540p"),
    ]);
    playTo(24);
    expect(view.shown()).toEqual([url("b", 2, "proxy_540p")]);
  });

  it("has every camera of a grid ready before it opens, and shows no empty tile at the cut", () => {
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    vi.spyOn(HTMLMediaElement.prototype, "pause").mockReturnValue();
    vi.spyOn(HTMLMediaElement.prototype, "readyState", "get").mockReturnValue(
      2,
    );
    seed(11);
    const view = mount();
    fireEvent.loadedData(view.pictureOf(0));
    playTo(11.4, true);
    expect(view.ahead()).toEqual([]);
    playTo(13, true);
    expect(view.ahead()).toEqual([url("b", 1), url("a", 1), url("c", 1)]);
    const waiting = [...view.container.querySelectorAll("video")].filter(
      (video) =>
        video.hasAttribute("data-pending") ||
        video.closest("[data-slot-kind=hidden]"),
    );
    playTo(15.02, true);
    expect(view.shown()).toEqual([url("b", 1), url("a", 1), url("c", 1)]);
    expect([0, 1, 2].map(view.pictureOf)).toEqual(waiting);
    expect(screen.queryByText("No picture here")).toBeNull();
  });

  it("says where a camera of a grid has no picture, and plays the others", async () => {
    const user = userEvent.setup();
    seed(16, { entries: [...filesOf("a", 30), ...filesOf("b", 30)] });
    const view = mount();
    expect(view.shown()).toEqual([url("b", 1), url("a", 1), null]);
    expect(screen.getByText("No picture here")).toBeVisible();

    fireEvent.error(view.pictureOf(1));
    expect(view.shown()).toEqual([url("b", 1), null, null]);
    expect(screen.getByText("Picture couldn't load")).toBeVisible();
    await expectNoA11yViolations(view.container);
    await user.click(screen.getByRole("button", { name: "Retry picture" }));
    expect(view.shown()).toEqual([url("b", 1), url("a", 1), null]);
    expect(screen.queryByRole("button", { name: "Retry picture" })).toBeNull();

    for (const index of [0, 1]) fireEvent.error(view.pictureOf(index));
    expect(screen.getByRole("status")).toHaveTextContent(
      "Picture couldn't load; audio review stays active.",
    );
  });

  it("asks for no picture of any camera once the picture is off", async () => {
    const user = userEvent.setup();
    seed(16);
    const view = mount();
    await user.click(screen.getByRole("radio", { name: "Off" }));
    expect(view.container.querySelector("video, img")).toBeNull();
    playTo(24, true);
    expect(view.container.querySelector("video, img")).toBeNull();
  });

  it("shows stills in their tiles once the link sent all the video it may", () => {
    seed(16, { egressExhausted: true });
    const view = mount();
    const still = "full_res_still";
    expect(view.shown()).toEqual([
      url("b", 1, still),
      url("a", 1, still),
      url("c", 1, still),
    ]);
    expect(view.container.querySelector("video")).toBeNull();
  });

  it("shows all of one camera for a version published before grids", () => {
    seed(3);
    const project = useDawStore.getState().project;
    const picture = project?.review_picture;
    if (!project || !picture?.manifest) throw new Error("no picture");
    const { frames: _frames, ...manifest } = picture.manifest;
    act(() =>
      useDawStore.setState({
        project: { ...project, review_picture: { ...picture, manifest } },
      }),
    );
    const view = mount();
    expect(view.shown()).toEqual([url("a", 0)]);
    expect(view.pictureOf(0)).toHaveAttribute("data-fit", "contain");
  });
});
