import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchCameraTimelines,
  fetchVideoCameras,
  fetchVideoManifest,
  fetchVideoStill,
  type ShowPictureRow,
  type ShowTimelines,
} from "../api";
import { ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { expectNoA11yViolations } from "../test/a11y";
import { programCamera, programShot } from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  showTimelines,
  timelineWithPicture,
  videoCamera,
  videoCameraMedia,
  videoManifest,
  videoStill,
} from "../test/videoMonitorFixtures";
import { showEpisode } from "../test/videoReframeFixtures";
import type { ProgramView } from "../types/project.generated";
import { VideoMonitor } from "./VideoMonitor";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  cancelVideoPrepare: async () => [],
  fetchVideoPrepare: async () => [],
  startVideoPrepare: async () => [],
  fetchVideoCameras: vi.fn(),
  fetchCameraTimelines: vi.fn(),
  fetchVideoManifest: vi.fn(),
  fetchVideoStill: vi.fn(),
}));

const PATH = "/ep-program";
const LAYOUT_KEY = "sharecut:videoMonitor:layout";
const NAMES = { "cam-a": "Host", "cam-b": "Guest", "cam-c": "Wide" };
const CAMERAS = Object.keys(NAMES).map((id) => programCamera(id));
const SHOTS = [
  programShot("one", 0, 5, "cam-a"),
  programShot("two", 5, 10, "cam-b"),
  programShot("three", 10, 15, "cam-b", { also: ["cam-a"], layout: 2 }),
];
const PICTURE: readonly ShowPictureRow[] = [
  [0, 5, "cam-a", []],
  [5, 10, "cam-b", []],
  [10, 15, "cam-b", ["cam-a"]],
  [15, 20, null, []],
];
const models = {
  ...modelsApi({ status: modelStatus(registryRows()) }),
  video: true,
};

async function openMonitor(
  playheadSec: number,
  {
    picture = PICTURE,
    cameras = {},
    program = {},
    onOpenReframe,
  }: {
    readonly picture?: readonly ShowPictureRow[] | "loading";
    readonly cameras?: ShowTimelines["cameras"];
    readonly program?: Partial<ProgramView>;
    readonly onOpenReframe?: (cameraId: string) => void;
  } = {},
) {
  vi.mocked(fetchCameraTimelines).mockReturnValue(
    picture === "loading"
      ? new Promise(() => undefined)
      : Promise.resolve(showTimelines(cameras, picture)),
  );
  showEpisode(PATH, { cameras: CAMERAS, shots: SHOTS, ...program });
  useDawStore.setState({
    guestMode: null,
    playheadSec,
    isPlaying: true,
    programSession: emptyProgramSession(PATH),
  });
  const { container } = render(
    <ModelsContext.Provider value={models}>
      <VideoMonitor onOpenReframe={onOpenReframe} />
    </ModelsContext.Provider>,
  );
  const viewport = await screen.findByRole("region", {
    name: "Picture",
  });
  await waitFor(() => expect(fetchCameraTimelines).toHaveBeenCalled());
  await act(async () => undefined);
  return { container, viewport, user: userEvent.setup() };
}

const playTo = (playheadSec: number) =>
  act(() => useDawStore.setState({ playheadSec }));
const slots = (viewport: HTMLElement, kind = "camera") => [
  ...viewport.querySelectorAll<HTMLElement>(`[data-slot-kind="${kind}"]`),
];
const shown = (viewport: HTMLElement) =>
  slots(viewport).map(
    (slot) =>
      slot.querySelector(".video-monitor-slot-top > :first-child")?.textContent,
  );
const videoOf = (viewport: HTMLElement, cameraId: string) =>
  viewport.querySelector<HTMLVideoElement>(
    `video[src*="/assets/fp-${cameraId}/"]`,
  );
/** Waits for the video of each camera a test reads. */
const loaded = async (viewport: HTMLElement, ...cameraIds: string[]) => {
  for (const id of cameraIds) {
    await waitFor(() => expect(videoOf(viewport, id)).not.toBeNull());
  }
};
const pressed = (group: string) =>
  within(screen.getByRole("group", { name: group }))
    .getAllByRole("button", { pressed: true })
    .map((button) => button.textContent);
const press = (group: string, name: string) =>
  within(screen.getByRole("group", { name: group })).getByRole("button", {
    name,
  });

describe("VideoMonitor playing the show", () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    vi.spyOn(HTMLMediaElement.prototype, "pause").mockReturnValue();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: Object.entries(NAMES).map(([id, label]) =>
        videoCamera({
          camera_id: id,
          label,
          media: [
            videoCameraMedia({ media_id: `m-${id}`, quick_fp: `fp-${id}` }),
          ],
        }),
      ),
    });
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, fp) =>
      videoManifest({ quick_fp: fp }),
    );
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.clearAllMocks();
    useDawStore.setState({
      project: null,
      projectPath: "",
      playheadSec: 0,
      isPlaying: false,
      programSession: null,
    });
  });

  it("switches camera and grid at every cut", async () => {
    const { container, viewport } = await openMonitor(2);
    expect(pressed("Monitor layout")).toEqual(["Program"]);
    expect(shown(viewport)).toEqual(["Host"]);
    expect(pressed("Camera angle")).toEqual(["Host"]);

    playTo(6);
    expect(shown(viewport)).toEqual(["Guest"]);
    expect(pressed("Camera angle")).toEqual(["Guest"]);
    expect(
      screen.getByRole("slider", { name: /Guest filmstrip/ }),
    ).toBeVisible();

    playTo(11);
    await loaded(viewport, "cam-b");
    expect(viewport).toHaveAttribute("data-layout", "split_2up");
    expect(shown(viewport).sort()).toEqual(["Guest", "Host"]);
    const lead = videoOf(viewport, "cam-b")?.closest<HTMLElement>(
      ".video-monitor-slot",
    );
    expect(lead?.style.getPropertyValue("--slot-left")).toBe("0.0000%");
    await expectNoA11yViolations(container);

    playTo(16);
    expect(slots(viewport)).toEqual([]);
    const [slate] = slots(viewport, "slate");
    expect(slate).toHaveTextContent("No camera assigned");
  });

  it("closes a grid up while one camera is away, and keeps the other's video", async () => {
    const { viewport } = await openMonitor(11, {
      picture: [
        [10, 12, "cam-b", ["cam-a"]],
        [12, 14, "cam-a", []],
        [14, 15, "cam-b", ["cam-a"]],
      ],
    });
    const host = videoOf(viewport, "cam-a");
    const place = () => {
      const { style } =
        host?.closest<HTMLElement>(".video-monitor-slot") ?? document.body;
      return ["--slot-left", "--slot-width", "--slot-height"].map((name) =>
        Number.parseFloat(style.getPropertyValue(name)),
      );
    };
    expect(place()[0]).toBeGreaterThan(50);

    // The first camera of the shot is away, so the other one has the whole frame.
    playTo(13);
    expect(viewport).toHaveAttribute("data-layout", "single");
    expect(shown(viewport)).toEqual(["Host"]);
    expect(place()).toEqual([0, 100, 100]);
    expect(slots(viewport, "slate")).toEqual([]);
    expect(videoOf(viewport, "cam-a")).toBe(host);

    playTo(14.5);
    expect(viewport).toHaveAttribute("data-layout", "split_2up");
    expect(place()[0]).toBeGreaterThan(50);
    expect(videoOf(viewport, "cam-a")).toBe(host);
  });

  it("closes a live grid up too, before its shot is saved", async () => {
    const { viewport } = await openMonitor(1, {
      cameras: {
        "cam-a": timelineWithPicture("fp-cam-a", [0, 20]),
        "cam-b": timelineWithPicture("fp-cam-b", [0, 2], [4, 20]),
      },
    });
    act(() =>
      useDawStore.getState().patchProgramSession({
        livePin: {
          kind: "grid",
          pick: { cam: "cam-b", also: ["cam-a"] },
          startedAtSec: 1,
        },
      }),
    );
    expect(viewport).toHaveAttribute("data-layout", "split_2up");
    await loaded(viewport, "cam-a", "cam-b");
    const guest = videoOf(viewport, "cam-b");

    playTo(3);
    expect(viewport).toHaveAttribute("data-layout", "single");
    expect(shown(viewport)).toEqual(["Host"]);
    expect(viewport).not.toHaveTextContent("No picture here");
    expect(videoOf(viewport, "cam-b")).toBe(guest);

    playTo(4);
    expect(viewport).toHaveAttribute("data-layout", "split_2up");
    expect(shown(viewport)).toEqual(expect.arrayContaining(["Host", "Guest"]));
  });

  it("keeps the next camera's video through the cut", async () => {
    const { viewport } = await openMonitor(2);
    await loaded(viewport, "cam-a", "cam-b");
    const next = videoOf(viewport, "cam-b");
    const hidden = next?.closest(".video-monitor-slot");
    expect(hidden).toHaveAttribute("data-slot-kind", "hidden");
    expect(hidden).toHaveAttribute("aria-hidden", "true");
    expect(hidden?.querySelector("button")).toBeNull();
    expect(videoOf(viewport, "cam-c")).toBeNull();

    playTo(5);
    expect(videoOf(viewport, "cam-b")).toBe(next);
    expect(hidden).toHaveAttribute("data-slot-kind", "camera");
    expect(hidden).not.toHaveAttribute("aria-hidden");
    // The host comes back in the grid at 10 s.
    const host = videoOf(viewport, "cam-a");
    expect(host).not.toBeNull();
    playTo(10);
    expect(videoOf(viewport, "cam-a")).toBe(host);
    expect(videoOf(viewport, "cam-b")).toBe(next);
  });

  it("plays one size of file through the show", async () => {
    const { viewport } = await openMonitor(2, {
      picture: [
        [0, 5, "cam-a", []],
        [5, 10, "cam-a", ["cam-b", "cam-c", "cam-d", "cam-e"]],
      ],
    });
    await loaded(viewport, "cam-a");
    expect(videoOf(viewport, "cam-a")?.src).toContain("/360p/");
  });

  it("crops the lead camera as its shot says, and the others by their default", async () => {
    const box = (cx: number) =>
      ({ aspect: "16:9", cx, cy: 0.5, zoom: 2 }) as const;
    const onOpenReframe = vi.fn();
    const { viewport, user } = await openMonitor(2, {
      onOpenReframe,
      picture: [[0, 15, "cam-a", ["cam-b"]]],
      program: {
        cameras: CAMERAS.map((cam) => ({ ...cam, framing: [box(0.5)] })),
        shots: [
          programShot("one", 0, 5, "cam-a", { framing: [box(0.25)] }),
          // Saved for another shape, so the camera's own crop shows.
          programShot("two", 5, 10, "cam-a", {
            framing: [{ ...box(0.25), aspect: "9:16" }],
          }),
          // The show falls back from this shot's camera to another one.
          programShot("three", 10, 15, "cam-c", { framing: [box(0.25)] }),
        ],
      },
    });
    await loaded(viewport, "cam-a", "cam-b");
    const left = (cameraId: string) =>
      videoOf(viewport, cameraId)?.style.getPropertyValue("--slot-media-left");
    const [shotCrop, ownCrop] = [left("cam-a"), left("cam-b")];
    expect(shotCrop).not.toBe(ownCrop);
    await user.click(screen.getByRole("button", { name: "Reframe" }));
    expect(onOpenReframe).toHaveBeenLastCalledWith("cam-a", "one");
    playTo(6);
    expect(left("cam-a")).toBe(ownCrop);
    playTo(11);
    expect(left("cam-a")).toBe(ownCrop);
    playTo(4);
    expect(left("cam-a")).toBe(shotCrop);
  });

  it("shows a camera whole where it is set to, and crops the next shot of it", async () => {
    const box = { aspect: "16:9", cx: 0.25, cy: 0.5, zoom: 2 } as const;
    const { viewport } = await openMonitor(2, {
      picture: [[0, 15, "cam-a", ["cam-b"]]],
      program: {
        cameras: CAMERAS.map((cam) => ({
          ...cam,
          framing: cam.id === "cam-a" ? [{ ...box, whole: true }] : [],
        })),
        shots: [
          programShot("one", 0, 5, "cam-a"),
          programShot("two", 5, 10, "cam-a", { framing: [box] }),
        ],
      },
    });
    const drawn = (cameraId: string) => {
      const video = videoOf(viewport, cameraId);
      return [video?.dataset.fit, video?.dataset.framed];
    };
    expect(drawn("cam-a")).toEqual(["contain", undefined]);
    expect(drawn("cam-b")).toEqual(["cover", undefined]);
    playTo(6);
    expect(drawn("cam-a")).toEqual(["cover", "true"]);
  });

  it("acts on the camera on screen", async () => {
    vi.mocked(fetchVideoStill).mockResolvedValue(videoStill());
    const onOpenReframe = vi.fn();
    const { user } = await openMonitor(6, { onOpenReframe });
    await user.click(screen.getByRole("button", { name: "Capture frame" }));
    expect(fetchVideoStill).toHaveBeenCalledWith(PATH, "fp-cam-b", 6, {
      signal: expect.any(AbortSignal),
    });
    await user.click(screen.getByRole("button", { name: "Reframe" }));
    expect(onOpenReframe).toHaveBeenCalledWith("cam-b", undefined);
  });

  it("keeps the filmstrip and its focus through a cut", async () => {
    await openMonitor(2);
    const strip = screen.getByRole("slider", { name: /Host filmstrip/ });
    act(() => strip.focus());
    playTo(6);
    expect(strip).toHaveFocus();
    expect(strip).toHaveAccessibleName("Scrub Guest filmstrip");
    expect(strip).toHaveValue("6");
  });

  it("shows one camera after an angle press, without storing that", async () => {
    const { viewport, user } = await openMonitor(2);
    await user.click(press("Camera angle", "Wide"));
    expect(pressed("Monitor layout")).toEqual(["Single"]);
    playTo(6);
    expect(shown(viewport)).toEqual(["Wide"]);
    expect(slots(viewport, "hidden")).toEqual([]);
    expect(window.localStorage.getItem(LAYOUT_KEY)).toBeNull();

    await user.click(press("Monitor layout", "Program"));
    expect(shown(viewport)).toEqual(["Guest"]);
    expect(window.localStorage.getItem(LAYOUT_KEY)).toBe("program");
    expect(within(viewport).queryByRole("button")).toBeNull();
  });

  it("opens in the stored layout", async () => {
    window.localStorage.setItem(LAYOUT_KEY, "single");
    const { viewport } = await openMonitor(6);
    expect(pressed("Monitor layout")).toEqual(["Single"]);
    expect(shown(viewport)).toEqual(["Host"]);
  });

  it("has no Program layout on a project that shows no Program", async () => {
    window.localStorage.setItem(LAYOUT_KEY, "program");
    const { viewport } = await openMonitor(6, {
      program: {
        shots: [],
        cameras: CAMERAS.map((cam) => ({ ...cam, synced: false })),
      },
    });
    expect(pressed("Monitor layout")).toEqual(["Single"]);
    expect(screen.queryByRole("button", { name: "Program" })).toBeNull();
    expect(shown(viewport)).toEqual(["Host"]);
  });

  it.each(["program", "split_2up", "pip"])(
    "previews one camera while Alt and a digit are held over %s",
    async (layout) => {
      window.localStorage.setItem(LAYOUT_KEY, layout);
      const { viewport } = await openMonitor(2);
      await loaded(viewport, "cam-a", "cam-b");
      const before = shown(viewport);
      const kept = ["cam-a", "cam-b"].map((id) => videoOf(viewport, id));
      const preview = (previewIndex: number | null) =>
        act(() => useDawStore.getState().patchProgramSession({ previewIndex }));
      preview(2);
      expect(shown(viewport)).toEqual(["Wide"]);
      expect(viewport).toHaveAttribute("data-layout", "single");
      preview(null);
      expect(shown(viewport)).toEqual(before);
      expect(["cam-a", "cam-b"].map((id) => videoOf(viewport, id))).toEqual(
        kept,
      );
      for (const video of kept) expect(viewport).toContainElement(video);
    },
  );

  it("shows a live pin at once", async () => {
    const { viewport } = await openMonitor(2);
    act(() =>
      useDawStore.getState().patchProgramSession({
        livePin: {
          kind: "camera",
          pick: { cam: "cam-c", also: [] },
          startedAtSec: 2,
        },
      }),
    );
    expect(shown(viewport)).toEqual(["Wide"]);
    await loaded(viewport, "cam-c");
    const live = videoOf(viewport, "cam-c");
    act(() => useDawStore.getState().patchProgramSession({ previewIndex: 0 }));
    act(() =>
      useDawStore.getState().patchProgramSession({ previewIndex: null }),
    );
    expect(videoOf(viewport, "cam-c")).toBe(live);
  });

  it("shows the Program's camera alone until the picture is known", async () => {
    const { viewport } = await openMonitor(11, { picture: "loading" });
    expect(shown(viewport)).toEqual(["Guest"]);
    playTo(2);
    expect(shown(viewport)).toEqual(["Host"]);
  });
});
