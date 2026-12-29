import {
  act,
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Profiler } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  drawCaptionPicture,
  drawOverlayPicture,
  fetchCameraTimelines,
  fetchCaptionCues,
  fetchVideoCameras,
  fetchVideoManifest,
  fetchVideoOverlays,
  type OverlayEntryResponse,
  type ShowPictureRow,
  startVideoPrepare,
  submitDocumentCommand,
} from "../api";
import { ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { expectNoA11yViolations } from "../test/a11y";
import { programCamera, programShot } from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  cutTimeline,
  showTimelines,
  timelineWithPicture,
  videoCamera,
  videoCameraMedia,
  videoManifest,
} from "../test/videoMonitorFixtures";
import { pictureHost, showEpisode } from "../test/videoReframeFixtures";
import type { ProgramView } from "../types/project.generated";
import { PhoneVideoControls } from "./PhoneVideoControls";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  cancelVideoPrepare: async () => [],
  drawCaptionPicture: vi.fn(),
  drawOverlayPicture: vi.fn(),
  fetchCaptionCues: vi.fn(),
  fetchVideoOverlays: vi.fn(),
  fetchVideoPrepare: async () => [],
  startVideoPrepare: vi.fn(),
  fetchVideoCameras: vi.fn(),
  fetchCameraTimelines: vi.fn(),
  fetchVideoManifest: vi.fn(),
  submitDocumentCommand: vi.fn(),
}));

const PATH = "/ep-phone-show";
const NAMES = { "cam-a": "Host", "cam-b": "Guest", "cam-c": "Third" };
const CAMERAS = Object.entries(NAMES).map(([id, label]) =>
  programCamera(id, { label }),
);
const SHOTS = [
  programShot("one", 0, 5, "cam-a"),
  programShot("two", 5, 10, "cam-b", { also: ["cam-a"], layout: 2 }),
];
const PICTURE: readonly ShowPictureRow[] = [
  [0, 5, "cam-a", []],
  [5, 10, "cam-b", ["cam-a"]],
  [10, 15, null, []],
];
const OVERLAYS = [
  {
    id: "title",
    kind: "lower_third",
    start_sec: 0,
    end_sec: 5,
    ref: "dana",
    name: "Dana",
    z: 1,
  },
  {
    id: "cutaway",
    kind: "broll",
    start_sec: 0,
    end_sec: 5,
    ref: "city",
    z: 0,
    source_start: 0,
    clip: {
      quick_fp: "fp-city",
      width: 1920,
      height: 1080,
      duration_sec: 60,
    },
  },
] as unknown as OverlayEntryResponse[];
const models = {
  ...modelsApi({ status: modelStatus(registryRows()) }),
  video: true,
};
const onRender = vi.fn();
const box = (cx: number, aspect: "16:9" | "9:16" = "16:9") =>
  ({ aspect, cx, cy: 0.5, zoom: 2 }) as const;

async function openPreview(
  playheadSec: number,
  program: Partial<ProgramView> = {},
) {
  showEpisode(PATH, { cameras: CAMERAS, shots: SHOTS, ...program });
  useDawStore.setState({
    guestMode: null,
    playheadSec,
    isPlaying: true,
    programSession: emptyProgramSession(PATH),
  });
  const { container, unmount } = render(
    <ModelsContext.Provider value={models}>
      <Profiler id="phone" onRender={onRender}>
        <PhoneVideoControls />
      </Profiler>
    </ModelsContext.Provider>,
  );
  const preview = await screen.findByRole("region", {
    name: "Phone video preview",
  });
  await waitFor(() => expect(preview.querySelector("video")).not.toBeNull());
  return { container, preview, unmount, user: userEvent.setup() };
}

const playTo = (playheadSec: number) =>
  act(() => useDawStore.setState({ playheadSec }));
const slotsOf = (preview: HTMLElement, kind = "camera") => [
  ...preview.querySelectorAll<HTMLElement>(`[data-slot-kind="${kind}"]`),
];
const videoOf = (preview: HTMLElement, cameraId: string) =>
  preview.querySelector<HTMLVideoElement>(
    `video[src*="/assets/fp-${cameraId}/"]`,
  );
/** A camera's manifest may load after another's, so wait for the one a test reads. */
const loaded = (preview: HTMLElement, cameraId: string) =>
  waitFor(() => expect(videoOf(preview, cameraId)).not.toBeNull());
const cropOf = (preview: HTMLElement, cameraId: string) =>
  ["left", "width"].map((side) =>
    videoOf(preview, cameraId)?.style.getPropertyValue(`--slot-media-${side}`),
  );
const cropBoxOf = (preview: HTMLElement) =>
  preview.querySelector(".phone-video-crop-box");
const stageAspect = (preview: HTMLElement) =>
  Number(
    preview
      .querySelector<HTMLElement>(".phone-video-preview-stage")
      ?.style.getPropertyValue("--phone-source-aspect"),
  );
const press = (name: string) => screen.getByRole("button", { name });
const pick = (name: string) =>
  within(
    screen.getByRole("radiogroup", { name: "Camera to reframe" }),
  ).getByRole("radio", { name });

describe("PhoneVideoControls playing the show", () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    vi.spyOn(HTMLMediaElement.prototype, "pause").mockReturnValue();
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines({}, PICTURE),
    );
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
    vi.mocked(submitDocumentCommand).mockImplementation(pictureHost);
    vi.mocked(startVideoPrepare).mockResolvedValue([]);
    vi.mocked(fetchCaptionCues).mockResolvedValue([]);
    vi.mocked(fetchVideoOverlays).mockResolvedValue({
      visible: true,
      overlays: [],
    });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.resetAllMocks();
    useDawStore.setState({
      project: null,
      projectPath: "",
      playheadSec: 0,
      isPlaying: false,
      programSession: null,
    });
  });

  it("shows every camera of a grid and names the lead", async () => {
    const { container, preview } = await openPreview(2);
    await loaded(preview, "cam-a");
    await loaded(preview, "cam-b");
    expect(slotsOf(preview)).toHaveLength(1);
    expect(cropBoxOf(preview)).toBeNull();

    playTo(6);
    // The second camera's own list of files may still be loading.
    await waitFor(() => expect(slotsOf(preview)).toHaveLength(2));
    const place = (cameraId: string) => {
      const slot = videoOf(preview, cameraId)?.closest<HTMLElement>(
        ".video-monitor-slot",
      );
      return Number.parseFloat(
        slot?.style.getPropertyValue("--slot-left") ?? "",
      );
    };
    expect(place("cam-b")).toBe(0);
    expect(place("cam-a")).toBeGreaterThan(50);
    expect(within(preview).getByText("Guest")).toBeVisible();
    expect(screen.getByText("Preview quality")).toBeVisible();
    for (const video of preview.querySelectorAll("video")) {
      expect(video.src).toContain("/360p/");
    }
    await expectNoA11yViolations(container);
  });

  it("shows captions, titles and b-roll over the show as an export does", async () => {
    URL.createObjectURL = vi.fn(() => "blob:drawn");
    URL.revokeObjectURL = vi.fn();
    vi.mocked(drawCaptionPicture).mockResolvedValue(new Blob(["png"]));
    vi.mocked(drawOverlayPicture).mockResolvedValue(new Blob(["png"]));
    vi.mocked(fetchCaptionCues).mockResolvedValue([
      { start_sec: 1, end_sec: 4, lines: ["Hello there"], margin_v: 0 },
    ]);
    vi.mocked(fetchVideoOverlays).mockResolvedValue({
      visible: true,
      overlays: OVERLAYS,
    });
    vi.mocked(startVideoPrepare).mockResolvedValue([
      {
        quick_fp: "fp-city",
        state: "ready",
        done: 1,
        total: 1,
        failed: 0,
        error_code: null,
      },
    ]);
    const { container, preview, user } = await openPreview(2, {
      captions: { enabled: true, style_id: "clean", max_lines: 2 },
    });
    const caption = () =>
      within(preview).queryByRole("img", { name: "Hello there" });
    await waitFor(() => expect(caption()).not.toBeNull());
    expect(fetchCaptionCues).toHaveBeenCalledWith(
      PATH,
      "16:9",
      null,
      expect.anything(),
    );
    const title = () =>
      preview.querySelector('[data-overlay-kind="lower_third"]');
    await waitFor(() => expect(title()).not.toBeNull());
    await waitFor(() =>
      expect(
        preview.querySelector<HTMLVideoElement>('video[src*="fp-city"]')?.src,
      ).toContain("/360p/"),
    );
    await expectNoA11yViolations(container);

    // One camera alone is there to frame it, so nothing covers it.
    await user.click(pick("Guest"));
    expect(caption()).toBeNull();
    expect(title()).toBeNull();
  });

  it("leaves captions out while they are off", async () => {
    await openPreview(2, {
      captions: { enabled: false, style_id: "clean", max_lines: 2 },
    });
    await waitFor(() => expect(fetchVideoOverlays).toHaveBeenCalled());
    expect(fetchCaptionCues).not.toHaveBeenCalled();
  });

  it("shows whose crop it is without speaking at every cut", async () => {
    const { container } = await openPreview(2);
    const line = screen.getByText(
      "Host · 16:9 · Crop at 50% across, 50% down, zoom 1x",
    );
    expect(line.closest("[role=status], [aria-live]")).toBeNull();
    playTo(6);
    expect(line).toHaveTextContent(/^Guest · 16:9 · /);
    playTo(11);
    expect(line).toHaveTextContent(/^The show has no camera here\.$/);
    expect(container.textContent).not.toMatch(/cam-[abc]|0\.50|proxy|360p/);
  });

  it("says so where the show has no picture", async () => {
    const { preview } = await openPreview(2);
    playTo(11);
    expect(screen.getByText("No picture here")).toBeVisible();
    expect(within(preview).getByText("No camera")).toBeVisible();
    expect(preview.querySelector("video")).toBeNull();
    expect(press("Zoom in")).toHaveAccessibleDescription(
      "The show has no camera here.",
    );
  });

  it("loads the next cut's cameras out of sight and keeps their video", async () => {
    const { preview } = await openPreview(2);
    await loaded(preview, "cam-a");
    await loaded(preview, "cam-b");
    const next = videoOf(preview, "cam-b");
    const lead = videoOf(preview, "cam-a");
    expect(next).not.toBeNull();
    expect(lead).not.toBeNull();
    expect(slotsOf(preview, "hidden")).toEqual([
      next?.closest(".video-monitor-slot"),
    ]);
    expect(videoOf(preview, "cam-c")).toBeNull();
    expect(
      vi
        .mocked(fetchVideoManifest)
        .mock.calls.map(([, fp]) => fp)
        .sort(),
    ).toEqual(["fp-cam-a", "fp-cam-b"]);

    playTo(5);
    expect(within(preview).queryByText("Loading preview…")).toBeNull();
    expect(videoOf(preview, "cam-b")).toBe(next);
    expect(videoOf(preview, "cam-a")).toBe(lead);
    expect(slotsOf(preview, "hidden")).toEqual([]);
  });

  it("does not render again while a shot plays on", async () => {
    const { preview } = await openPreview(2);
    await loaded(preview, "cam-a");
    await loaded(preview, "cam-b");
    onRender.mockClear();
    playTo(2.5);
    playTo(3);
    expect(onRender).not.toHaveBeenCalled();
    playTo(5);
    expect(onRender).toHaveBeenCalled();
  });

  it("crops the lead as its shot says and the others by their camera", async () => {
    const { preview } = await openPreview(6, {
      cameras: CAMERAS.map((cam) => ({ ...cam, framing: [box(0.5)] })),
      shots: [
        programShot("one", 0, 5, "cam-a"),
        programShot("two", 5, 10, "cam-b", {
          also: ["cam-a"],
          layout: 2,
          framing: [box(0.25)],
        }),
      ],
    });
    await loaded(preview, "cam-a");
    await loaded(preview, "cam-b");
    expect(cropOf(preview, "cam-b")).not.toEqual(cropOf(preview, "cam-a"));
    expect(screen.getByText(/This shot has its own crop/)).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: "Frame this shot" }),
    );
    expect(useDawStore.getState().programSession?.studioIntent).toMatchObject({
      tab: "reframe",
      shotId: "two",
    });
    playTo(2);
    expect(cropOf(preview, "cam-a")).toEqual(["-50.0000%", "200.0000%"]);
    expect(screen.queryByText(/This shot has its own crop/)).toBeNull();
  });

  it("shows a picked camera whole with its crop box, and Show goes back", async () => {
    const { preview, user } = await openPreview(6);
    await loaded(preview, "cam-a");
    await loaded(preview, "cam-b");
    await user.click(pick("Guest"));
    expect(cropBoxOf(preview)).not.toBeNull();
    expect(slotsOf(preview)).toEqual([]);
    expect(preview.querySelectorAll("video")).toHaveLength(1);
    playTo(2);
    expect(within(preview).getByText("Guest")).toBeVisible();

    await user.click(pick("Show"));
    expect(cropBoxOf(preview)).toBeNull();
    expect(within(preview).getByText("Host")).toBeVisible();
    expect(slotsOf(preview)).toHaveLength(1);
  });

  it("gives a picked camera the shape of its file on screen", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          label: "Host",
          media: [
            videoCameraMedia({ quick_fp: "fp-wide" }),
            videoCameraMedia({
              media_id: "m-upright",
              quick_fp: "fp-upright",
              width: 1080,
              height: 1920,
            }),
          ],
        }),
      ],
    });
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines(
        {
          "cam-a": cutTimeline({
            files: ["fp-wide", "fp-upright"],
            spans: [
              [0, 5, 0, 0, 1],
              [5, 10, 1, 0, 1],
            ],
          }),
        },
        PICTURE,
      ),
    );
    const { preview, user } = await openPreview(2);
    await user.click(pick("Host"));
    expect(stageAspect(preview)).toBeCloseTo(16 / 9);
    playTo(6);
    expect(stageAspect(preview)).toBeCloseTo(9 / 16);
  });

  it("closes a live grid up while one of its cameras is away", async () => {
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines(
        {
          "cam-a": timelineWithPicture("fp-cam-a", [0, 15]),
          "cam-b": timelineWithPicture("fp-cam-b", [0, 2], [4, 15]),
        },
        PICTURE,
      ),
    );
    const { preview } = await openPreview(1);
    act(() =>
      useDawStore.getState().patchProgramSession({
        livePin: {
          kind: "grid",
          pick: { cam: "cam-b", also: ["cam-a"] },
          startedAtSec: 1,
        },
      }),
    );
    expect(slotsOf(preview)).toHaveLength(2);
    playTo(3);
    expect(slotsOf(preview)).toHaveLength(1);
    expect(preview).not.toHaveTextContent("No picture here");
    playTo(4);
    expect(slotsOf(preview)).toHaveLength(2);
  });

  it("shows a reframe before it is saved, and takes it back when that fails", async () => {
    let fail!: (reason: Error) => void;
    vi.mocked(submitDocumentCommand).mockReturnValue(
      new Promise((_resolve, reject) => {
        fail = reject;
      }),
    );
    const { preview, user } = await openPreview(2);
    await loaded(preview, "cam-a");
    expect(cropOf(preview, "cam-a")[1]).toBe("");
    await user.click(press("Zoom in"));
    expect(cropOf(preview, "cam-a")).toEqual(["-12.5000%", "125.0000%"]);
    await act(async () => fail(new Error("Save failed")));
    expect(cropOf(preview, "cam-a")[1]).toBe("");
    expect(screen.getByRole("alert")).toHaveTextContent("Save failed");
  });

  it("keeps a queued reframe on screen, also when the next one fails", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue({ queued: true });
    const { preview, user } = await openPreview(2);
    await loaded(preview, "cam-a");
    await user.click(press("Zoom in"));
    expect(cropOf(preview, "cam-a")[1]).toBe("125.0000%");
    vi.mocked(submitDocumentCommand).mockRejectedValue(new Error("No room"));
    await user.click(press("Zoom in"));
    expect(screen.getByRole("alert")).toHaveTextContent("No room");
    expect(cropOf(preview, "cam-a")[1]).toBe("125.0000%");
  });

  it("keeps the chosen aspect from camera to camera", async () => {
    const { preview, user } = await openPreview(2, {
      cameras: CAMERAS.map((cam, index) =>
        index === 2 ? { ...cam, framing: [box(0.5)] } : cam,
      ),
    });
    await loaded(preview, "cam-a");
    await loaded(preview, "cam-b");
    expect(stageAspect(preview)).toBeCloseTo(16 / 9);
    await user.click(press("Aspect 9:16"));
    expect(stageAspect(preview)).toBeCloseTo(9 / 16);
    playTo(6);
    expect(stageAspect(preview)).toBeCloseTo(9 / 16);
    expect(press("Aspect 9:16")).toHaveAttribute("aria-pressed", "true");
    // Stacked, as export places two cameras on a tall frame.
    const [, second] = slotsOf(preview).map((slot) =>
      slot.style.getPropertyValue("--slot-width"),
    );
    expect(second).toBe("100.0000%");
    playTo(11);
    expect(stageAspect(preview)).toBeCloseTo(9 / 16);
  });

  it("changes no crop with an aspect press, and remembers it on this device", async () => {
    const { user, preview, unmount } = await openPreview(2);
    await user.click(press("Aspect 1:1"));
    expect(stageAspect(preview)).toBe(1);
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    unmount();
    expect(stageAspect((await openPreview(2)).preview)).toBe(1);
  });

  it("names a grid tile that has no video yet", async () => {
    let answer: ((manifest: ReturnType<typeof videoManifest>) => void) | null =
      null;
    vi.mocked(fetchVideoManifest).mockImplementation((_path, fp) =>
      fp === "fp-cam-a"
        ? new Promise((resolve) => {
            answer = resolve;
          })
        : Promise.resolve(videoManifest({ quick_fp: fp })),
    );
    const { container, preview } = await openPreview(6);
    await loaded(preview, "cam-b");
    const [tile] = slotsOf(preview, "slate");
    if (!tile) throw new Error("A tile without a picture expected.");
    expect(tile).toHaveTextContent("Host");
    expect(tile).toHaveTextContent("Loading…");
    const place = tile.style.getPropertyValue("--slot-left");
    expect(Number.parseFloat(place)).toBeGreaterThan(50);

    const none = videoManifest({
      quick_fp: "fp-cam-a",
      tiers: {},
      sprites: [],
    });
    await waitFor(() => expect(answer).not.toBeNull());
    await act(async () => answer?.(none));
    expect(tile).toHaveTextContent("No video yet");
    // The other camera has its picture, so its name is only under the preview.
    expect(within(preview).getAllByText("Guest")).toHaveLength(1);
    await expectNoA11yViolations(container);
  });

  it("names a tile whose file is not built at the playhead yet", async () => {
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, fp) =>
      videoManifest({
        quick_fp: fp,
        ...(fp === "fp-cam-a" ? { tiers: {} } : {}),
      }),
    );
    const { preview } = await openPreview(6);
    const tile = (await within(preview).findByText("No video yet")).closest(
      ".video-monitor-slot",
    );
    expect(tile).toHaveTextContent("Host");
  });

  it("loads no video while it is off", async () => {
    const { user } = await openPreview(2);
    await user.click(screen.getByRole("radio", { name: "Off" }));
    vi.mocked(fetchVideoManifest).mockClear();
    playTo(6);
    expect(document.querySelector("video")).toBeNull();
    expect(fetchVideoManifest).not.toHaveBeenCalled();
  });

  it("shows one camera with its crop box on a project without a Program", async () => {
    const { preview } = await openPreview(2, {
      cameras: CAMERAS.map((cam) => ({ ...cam, synced: false })),
      shots: [],
    });
    await loaded(preview, "cam-a");
    expect(cropBoxOf(preview)).not.toBeNull();
    expect(slotsOf(preview)).toEqual([]);
    expect(preview.querySelectorAll("video")).toHaveLength(1);
    playTo(6);
    expect(within(preview).getByText("Host")).toBeVisible();
  });
});
