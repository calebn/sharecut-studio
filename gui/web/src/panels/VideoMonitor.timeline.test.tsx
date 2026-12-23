import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchCameraTimelines,
  fetchVideoCameras,
  fetchVideoManifest,
  fetchVideoStill,
} from "../api";
import { seekTransport } from "../commands/seek";
import { ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  cutTimeline,
  showTimelines,
  videoCamera,
  videoCameraMedia,
  videoManifest,
  videoStill,
} from "../test/videoMonitorFixtures";
import { setFullHdPreviews } from "../video/fullHdPreviewPref";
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

vi.mock("../commands/seek", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../commands/seek")>()),
  seekTransport: vi.fn(async (sec: number) => {
    useDawStore.setState({ playheadSec: sec });
    return { status: "ok" };
  }),
}));

const NO_PICTURE = "No picture here";
const models = {
  ...modelsApi({ status: modelStatus(registryRows()) }),
  video: true,
};

async function openMonitor(playheadSec: number, isPlaying = false) {
  useDawStore.getState().hydrate("/ep-cut", minimalProject());
  useDawStore.setState({ guestMode: null, playheadSec, isPlaying });
  render(
    <ModelsContext.Provider value={models}>
      <VideoMonitor />
    </ModelsContext.Provider>,
  );
  const viewport = await screen.findByRole("region", {
    name: "Compositor viewport",
  });
  await waitFor(() => expect(fetchCameraTimelines).toHaveBeenCalled());
  return viewport;
}

const playTo = (playheadSec: number) =>
  act(() => useDawStore.setState({ playheadSec }));

describe("VideoMonitor on an edited show", () => {
  beforeEach(() => {
    window.localStorage.clear();
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    vi.spyOn(HTMLMediaElement.prototype, "pause").mockReturnValue();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          media: [
            videoCameraMedia(),
            videoCameraMedia({ media_id: "m2", quick_fp: "fp-cam-a-2" }),
          ],
        }),
      ],
    });
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, fp) =>
      videoManifest({
        quick_fp: fp,
        sprites: [],
        // Only the second file has playback files yet.
        tiers:
          fp === "fp-cam-a"
            ? {}
            : {
                "540p": [
                  {
                    index: 0,
                    start_sec: 0,
                    end_sec: 60,
                    sha256: fp,
                    byte_size: 1,
                    asset_key: `proxies/${fp}/540p/0000.mp4`,
                  },
                ],
              },
      }),
    );
    vi.mocked(fetchVideoStill).mockImplementation(async (_path, fp, sec) =>
      videoStill({
        quick_fp: fp,
        asset_key: `stills/${fp}/${sec * 1000}.jpg`,
        pts_ms: sec * 1000,
      }),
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
    });
  });

  it("captures and shows the frame of a camera that started after the show", async () => {
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines({
        "cam-a": cutTimeline({ spans: [[5, 30, 0, 0, 1]] }),
      }),
    );
    const viewport = await openMonitor(12);
    await userEvent.click(
      await screen.findByRole("button", { name: "Capture frame" }),
    );
    await waitFor(() =>
      expect(viewport.querySelector("img")?.getAttribute("src")).toContain(
        "stills/fp-cam-a/7000.jpg",
      ),
    );
    expect(within(viewport).queryByText(NO_PICTURE)).toBeNull();

    playTo(2);
    expect(viewport.querySelector("img")).toBeNull();
    expect(within(viewport).getByText(NO_PICTURE)).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Capture frame" }),
    ).toHaveAccessibleDescription(
      "The show has no picture from this camera here.",
    );
  });

  it("plays the camera's next file and says where the show has no picture", async () => {
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines({
        "cam-a": cutTimeline({
          spans: [
            [0, 20, 0, 3, 1],
            [20, 30, 1, 0, 1],
            [35, 40, 1, 20, 1],
          ],
        }),
      }),
    );
    const viewport = await openMonitor(12, true);
    await screen.findByRole("slider", { name: /filmstrip/ });

    // The first file has no playback files; the second is shown all the same.
    playTo(25);
    await waitFor(() =>
      expect(viewport.querySelector("video")?.getAttribute("src")).toContain(
        "proxies/fp-cam-a-2/540p/0000.mp4",
      ),
    );
    expect(within(viewport).queryByText(NO_PICTURE)).toBeNull();

    playTo(32);
    expect(viewport.querySelector("video:not([data-pending])")).toBeNull();
    expect(within(viewport).getByText(NO_PICTURE)).toBeVisible();
    playTo(36);
    expect(viewport.querySelector("video")).not.toBeNull();
  });

  it("shows the frame at the playhead while paused, not a still from elsewhere", async () => {
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines({
        "cam-a": cutTimeline(),
      }),
    );
    const viewport = await openMonitor(25);
    await userEvent.click(
      await screen.findByRole("button", { name: "Capture frame" }),
    );
    await waitFor(() => expect(viewport.querySelector("img")).not.toBeNull());
    expect(within(viewport).getByText("Still frame")).toBeVisible();

    // A still that does not load gives way to the playback file.
    fireEvent.error(viewport.querySelector("img") as HTMLImageElement);
    fireEvent.loadedData(viewport.querySelector("video") as HTMLVideoElement);
    expect(viewport.querySelector("img")).toBeNull();

    playTo(28);
    expect(viewport.querySelector("img")).toBeNull();
    const video = viewport.querySelector("video") as HTMLVideoElement;
    fireEvent(video, new Event("loadedmetadata"));
    expect(video.currentTime).toBeCloseTo(8, 5);
    expect(within(viewport).getByText("540p proxy")).toBeVisible();
    // The first file has nothing built yet.
    playTo(5);
    expect(within(viewport).getByText("No video yet")).toBeVisible();
  });

  it("sharpens the paused picture by itself and plays on without a gap", async () => {
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines({ "cam-a": cutTimeline() }),
    );
    const viewport = await openMonitor(25);
    const still = await waitFor(() => {
      const img = viewport.querySelector("img");
      expect(img).not.toBeNull();
      return img as HTMLImageElement;
    });
    expect(still.getAttribute("src")).toContain("stills/fp-cam-a-2/5000.jpg");
    // The playback file stays in sight until the still has loaded.
    const video = viewport.querySelector("video");
    expect(video).not.toBeNull();
    expect(still).toHaveAttribute("data-pending");
    fireEvent.load(still);
    expect(still).not.toHaveAttribute("data-pending");
    expect(viewport.querySelector("video")).toBe(video);

    act(() => {
      useDawStore.setState({ isPlaying: true });
    });
    expect(viewport.querySelector("img")).toBeNull();
    expect(viewport.querySelector("video")).toBe(video);
  });

  it("plays the 1080p file when this computer is set to", async () => {
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines({ "cam-a": cutTimeline() }),
    );
    const file = {
      index: 0,
      start_sec: 0,
      end_sec: 60,
      sha256: "a",
      byte_size: 1,
    };
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, fp) =>
      videoManifest({
        quick_fp: fp,
        tiers: {
          "540p": [{ ...file, asset_key: `proxies/${fp}/540p/0000.mp4` }],
          "1080p_local": [
            { ...file, asset_key: `proxies/${fp}/1080p/0000.mp4` },
          ],
        },
      }),
    );
    const viewport = await openMonitor(25, true);
    const src = () => viewport.querySelector("video")?.getAttribute("src");
    await waitFor(() => expect(src()).toContain("540p/0000.mp4"));
    act(() => setFullHdPreviews(true));
    expect(src()).toContain("1080p/0000.mp4");
    act(() => setFullHdPreviews(false));
    expect(src()).toContain("540p/0000.mp4");
  });

  it("keeps the picture when the timing cannot be read again after an edit", async () => {
    vi.mocked(fetchCameraTimelines).mockResolvedValueOnce(
      showTimelines({
        "cam-a": cutTimeline(),
      }),
    );
    const viewport = await openMonitor(25, true);
    await waitFor(() => expect(viewport.querySelector("video")).not.toBeNull());
    vi.mocked(fetchCameraTimelines).mockRejectedValueOnce(
      new Error("Host is busy."),
    );
    act(() => {
      const project = useDawStore.getState().project;
      useDawStore.setState({
        project: project && { ...project, clips: { ...project.clips } },
      });
    });
    await screen.findByText("Host is busy.");
    expect(viewport.querySelector("video")).not.toBeNull();
  });

  it.each([
    ["while the show plays on", true, 0],
    ["with the picture ahead of the sound", false, 40],
  ])("drags within one file %s", async (_name, isPlaying, offsetMs) => {
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines({
        "cam-a": cutTimeline({
          spans: [
            [0, 120, 0, 0, 1],
            [120, 240, 1, 0, 1],
          ],
        }),
      }),
    );
    await openMonitor(50, isPlaying);
    for (let step = 0; step < offsetMs; step += 10) {
      await userEvent.click(screen.getByRole("button", { name: "+10 ms" }));
    }
    const slider = await screen.findByRole("slider", { name: /filmstrip/ });
    vi.spyOn(slider, "getBoundingClientRect").mockReturnValue(
      DOMRect.fromRect({ width: 120, height: 40 }),
    );
    // The browser's own range input reports each pointer move as well.
    const dragTo = (clientX: number) => {
      fireEvent.pointerMove(slider, { clientX, buttons: 1, pointerId: 1 });
      fireEvent.change(slider, { target: { value: String(clientX) } });
    };
    fireEvent.pointerDown(slider, { clientX: 110, button: 0, pointerId: 1 });
    dragTo(120);
    if (isPlaying) playTo(121);
    dragTo(119);
    const { calls } = vi.mocked(seekTransport).mock;
    expect(calls.at(-1)?.[0]).toBeCloseTo(119, 5);
    if (isPlaying) playTo(125);
    fireEvent.pointerUp(slider, { clientX: 119, pointerId: 1 });
    // Let go, the strip shows the file and the moment of the picture.
    expect(Number((slider as HTMLInputElement).value)).toBeCloseTo(
      isPlaying ? 5 : 119,
      5,
    );
  });

  it("waits with the filmstrip and Capture frame until the timing is in", async () => {
    let fail: (reason: Error) => void = () => undefined;
    vi.mocked(fetchCameraTimelines).mockReturnValueOnce(
      new Promise((_resolve, reject) => {
        fail = reject;
      }),
    );
    await openMonitor(12);
    const capture = screen.getByRole("button", { name: "Capture frame" });
    expect(capture).toHaveAccessibleDescription(
      "Still reading where the show uses this camera.",
    );
    expect(screen.queryByRole("slider", { name: /filmstrip/ })).toBeNull();
    await act(async () => fail(new Error("Host is busy.")));
    expect(screen.getByText("Host is busy.")).toBeVisible();
    expect(screen.getByText("No video yet")).toBeVisible();
    expect(capture).toHaveAccessibleDescription("Refresh the cameras first.");
  });
});
