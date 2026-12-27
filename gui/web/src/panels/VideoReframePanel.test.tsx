import {
  act,
  createEvent,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  autoReframeCamera,
  drawCaptionPicture,
  fetchCameraTimelines,
  fetchCaptionCues,
  fetchVideoCameras,
  fetchVideoManifest,
  makeCaptionFile,
  submitDocumentCommand,
} from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { minimalProject } from "../test/fixtures";
import { programShot, programView } from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  cutTimeline,
  showTimelines,
  videoCamera,
  videoCameraMedia,
  videoManifest,
} from "../test/videoMonitorFixtures";
import {
  autoReframeResult,
  captionFile,
  moveProgram,
  pictureHost,
  showEpisode,
  shownProgram,
} from "../test/videoReframeFixtures";
import { VideoReframePanel } from "./VideoReframePanel";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoCameras: vi.fn(),
  fetchCameraTimelines: vi.fn(async () => ({ cameras: {}, picture: [] })),
  fetchVideoManifest: vi.fn(),
  submitDocumentCommand: vi.fn(),
  autoReframeCamera: vi.fn(),
  makeCaptionFile: vi.fn(),
  drawCaptionPicture: vi.fn(async () => new Blob(["png"])),
  fetchCaptionCues: vi.fn(async () => [
    {
      start_sec: 0,
      end_sec: 2,
      lines: ["Welcome", "back friends"],
      margin_v: 0,
    },
  ]),
}));

const PROJECT_PATH = "/episodes/ep-12/episode.sharecut";

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function setHostProject() {
  useDawStore.getState().hydrate(PROJECT_PATH, minimalProject());
  useDawStore.setState({ guestMode: null });
}

function clearHostProject() {
  useDawStore.setState({ project: null, projectPath: "", guestMode: null });
}

function renderPanel(video = true) {
  return render(
    <ModelsContext.Provider value={models(video)}>
      <VideoReframePanel />
    </ModelsContext.Provider>,
  );
}

beforeEach(() => {
  clearHostProject();
  vi.clearAllMocks();
  URL.createObjectURL = vi.fn(() => "blob:caption");
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  vi.clearAllMocks();
});

describe("VideoReframePanel", () => {
  it("renders nothing and issues zero network calls when video is off, on Home, or for guests", () => {
    setHostProject();
    const off = renderPanel(false);
    expect(off.container).toBeEmptyDOMElement();
    expect(fetchVideoCameras).not.toHaveBeenCalled();

    useDawStore.setState({ guestMode: "view" });
    const guest = renderPanel(true);
    expect(guest.container).toBeEmptyDOMElement();
    expect(fetchVideoCameras).not.toHaveBeenCalled();

    clearHostProject();
    const home = renderPanel(true);
    expect(home.container).toBeEmptyDOMElement();
    expect(fetchVideoCameras).not.toHaveBeenCalled();
  });

  it("renders nothing on audio-only episodes when cameras API returns visible=false", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });

    const { container } = renderPanel(true);
    await waitFor(() => expect(fetchVideoCameras).toHaveBeenCalledTimes(1));
    expect(container).toBeEmptyDOMElement();
  });

  it("frames the camera and a shot, auto-frames, saves captions as they change, makes a caption file, and passes axe", async () => {
    showEpisode(PROJECT_PATH);
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({ camera_id: "cam-a", label: "  " }),
        videoCamera({ camera_id: "cam-b", label: "Guest" }),
      ],
    });
    vi.mocked(submitDocumentCommand).mockImplementation(pictureHost);
    vi.mocked(autoReframeCamera).mockResolvedValue(
      autoReframeResult({ camera_id: "cam-b", split_recommended: true }),
    );
    vi.mocked(makeCaptionFile).mockResolvedValue(
      captionFile({
        fmt: "vtt",
        output_relpath: "export/Tea captions 9x16.vtt",
        cue_count: 8,
      }),
    );

    const user = userEvent.setup();
    const { container } = renderPanel(true);

    const panel = await screen.findByRole("region", {
      name: "Video reframe and captions",
    });

    // A camera without a name goes by its number.
    const camGroup = within(panel).getByRole("group", {
      name: "Reframe camera",
    });
    expect(
      within(camGroup).getByRole("button", { name: "Camera 1" }),
    ).toBeInTheDocument();
    await user.click(within(camGroup).getByRole("button", { name: "Guest" }));

    // Guest has no shot at the playhead, so the steps frame the camera.
    expect(
      within(panel).getByRole("button", { name: "Whole camera" }),
    ).toHaveAttribute("aria-pressed", "true");
    await user.click(within(panel).getByRole("button", { name: "Zoom in" }));
    await waitFor(() =>
      expect(submitDocumentCommand).toHaveBeenCalledWith(
        PROJECT_PATH,
        "SetCameraFraming",
        {
          camera_id: "cam-b",
          framing: { aspect: "9:16", cx: 0.5, cy: 0.5, zoom: 1.25 },
        },
      ),
    );

    expectTip(
      within(panel).getByRole("button", { name: "This shot" }),
      "The shot at the playhead is from another camera. Pick a shot here.",
    );
    await user.selectOptions(
      within(panel).getByLabelText("Shot"),
      "0:05 to 0:10",
    );
    expect(
      within(panel).getByText(
        "This shot has no 9:16 crop of its own, so it uses the camera's.",
      ),
    ).toBeInTheDocument();
    expect(
      within(panel).getByRole("button", { name: "This shot" }),
    ).toHaveAttribute("aria-pressed", "true");
    await user.click(within(panel).getByRole("button", { name: "Zoom in" }));
    expect(
      await within(panel).findByText(
        "This shot's own 9:16 crop: 50% across, 50% down, zoom 1.5x",
      ),
    ).toBeInTheDocument();

    const autoFrame = within(panel).getByRole("button", { name: "Auto-frame" });
    await user.click(autoFrame);
    expect(
      await within(panel).findByText(/Split view suggested/),
    ).toBeInTheDocument();
    expect(within(panel).getByText("Auto-frame applied")).toBeInTheDocument();
    await waitFor(() => expect(autoFrame).toBeEnabled());

    const capGroup = within(panel).getByRole("group", {
      name: "Program captions",
    });
    await user.click(within(capGroup).getByRole("button", { name: "Bold" }));
    await user.click(within(capGroup).getByRole("button", { name: "+1 line" }));
    expect(shownProgram().captions).toMatchObject({
      enabled: false,
      style_id: "bold",
      max_lines: 3,
    });
    act(() => {
      moveProgram({
        captions: { ...shownProgram().captions, enabled: true, max_lines: 1 },
      });
    });
    expect(within(capGroup).getByText("1 line")).toBeInTheDocument();
    expect(
      within(capGroup).getByRole("button", { name: "Captions on" }),
    ).toHaveAttribute("aria-pressed", "true");
    const markWord = within(capGroup).getByRole("button", {
      name: "Mark the word being said",
    });
    await user.click(markWord);
    expect(markWord).toHaveAttribute("aria-pressed", "true");
    await user.click(within(capGroup).getByRole("button", { name: "VTT" }));
    expect(markWord).toHaveAttribute("aria-pressed", "false");
    expect(markWord).toBeGated();
    expectTip(markWord, "SRT and VTT files can't mark a word. Choose ASS.");
    const makeFile = within(capGroup).getByRole("button", {
      name: "Make caption file",
    });
    await user.click(makeFile);
    const ready = await within(capGroup).findByText(
      "Caption file ready: 8 captions.",
    );
    expect(ready).toHaveAttribute("role", "status");
    expect(
      within(capGroup).getByRole("button", {
        name: "Download: Tea captions 9x16.vtt",
      }),
    ).toBeInTheDocument();

    const aspectGroup = within(panel).getByRole("group", {
      name: "Reframe aspect",
    });
    await user.click(within(aspectGroup).getByRole("button", { name: "4:5" }));
    for (const name of ["Clear camera framing", "Clear shot framing"]) {
      expectTip(
        within(panel).getByRole("button", { name }),
        "4:5 uses the 9:16 crop. Change that one instead.",
      );
    }
    expect(autoFrame).toBeEnabled();

    await expectNoA11yViolations(container);
  });

  it("shows all of a shot's picture in the frame, and says why there is no crop to move", async () => {
    showEpisode(PROJECT_PATH);
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Ann" })],
    });
    vi.mocked(submitDocumentCommand).mockImplementation(pictureHost);
    const user = userEvent.setup();
    const { container } = renderPanel(true);
    const button = (name: string) => screen.getByRole("button", { name });
    const preview = await screen.findByRole("region", {
      name: "Reframe crop preview",
    });
    const shape = () => preview.style.getPropertyValue("--source-aspect");
    expect(button("Fill the frame")).toHaveAttribute("aria-pressed", "true");
    expect(shape()).toBe(String(16 / 9));

    await user.click(button("Show all of it"));
    expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
      PROJECT_PATH,
      "SetShotFraming",
      {
        shot_id: "shot-1",
        camera_id: "cam-a",
        framing: { aspect: "9:16", cx: 0.5, cy: 0.5, zoom: 1, whole: true },
      },
    );
    expect(button("Show all of it")).toHaveAttribute("aria-pressed", "true");
    // The preview has the frame's shape now, with the room beside the picture.
    expect(shape()).toBe(String(9 / 16));
    expect(
      screen.getByText("This shot shows all of the picture in 9:16."),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "All of the picture shows. The room beside it is black. Choose Fill the frame to crop it.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("slider", { name: "Crop frame controls" }),
    ).toHaveAttribute("aria-valuetext", "All of the picture shows");
    for (const name of ["Nudge left", "Nudge down", "Zoom in", "Zoom out"]) {
      expectTip(
        button(name),
        "All of the picture shows. Choose Fill the frame to crop it.",
      );
    }
    expectTip(
      button("Auto-frame"),
      "All of the picture shows, so there is no crop to move.",
    );

    await user.click(button("4:5"));
    // It borrows the 9:16 framing, whole too.
    expect(button("Show all of it")).toHaveAttribute("aria-pressed", "true");
    expectTip(
      button("Fill the frame"),
      "4:5 uses the 9:16 crop. Change that one instead.",
    );
    await user.click(button("9:16"));
    await expectNoA11yViolations(container);

    await user.click(button("Reset framing"));
    await waitFor(() => expect(button("Zoom in")).toBeEnabled());
  });

  it("shows an accessible inline error when camera fetch fails", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockRejectedValue(
      new Error("Cameras temporarily unavailable"),
    );

    renderPanel(true);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Cameras temporarily unavailable");
  });

  it("picks the camera and shot it was opened for", async () => {
    const projectWithShots = {
      ...minimalProject(),
      video: programView({
        shots: [
          programShot("shot-prog-1", 0, 4, "cam-a"),
          programShot("shot-prog-2", 4, 8, "cam-b"),
        ],
      }),
    };
    useDawStore.getState().hydrate(PROJECT_PATH, projectWithShots);
    useDawStore.setState({ guestMode: null });

    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({ camera_id: "cam-a", label: "Host Cam" }),
        videoCamera({ camera_id: "cam-b", label: "Guest Cam" }),
      ],
    });
    vi.mocked(submitDocumentCommand).mockImplementation(pictureHost);

    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoReframePanel
          initialCameraId="cam-b"
          initialShotId="shot-prog-2"
        />
      </ModelsContext.Provider>,
    );

    const panel = await screen.findByRole("region", {
      name: "Video reframe and captions",
    });
    expect(
      within(panel).getByRole("button", { name: "Guest Cam" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(within(panel).getByLabelText("Shot")).toHaveDisplayValue(
      "0:04 to 0:08",
    );

    await user.click(within(panel).getByRole("button", { name: "Zoom in" }));
    await waitFor(() =>
      expect(submitDocumentCommand).toHaveBeenCalledWith(
        PROJECT_PATH,
        "SetShotFraming",
        {
          shot_id: "shot-prog-2",
          camera_id: "cam-b",
          framing: { aspect: "9:16", cx: 0.5, cy: 0.5, zoom: 1.25 },
        },
      ),
    );
  });

  it("renders live still and proxy video frames behind crop box and switches manifests on camera switch", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({ camera_id: "cam-a", label: "Host Cam" }),
        videoCamera({
          camera_id: "cam-b",
          label: "Guest Cam",
          media: [videoCameraMedia({ quick_fp: "fp-cam-b" })],
        }),
      ],
    });
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, fp) => {
      if (fp === "fp-cam-a") {
        return videoManifest({
          quick_fp: "fp-cam-a",
          tiers: {},
          sprites: [],
          stills: [
            {
              pts_ms: 0,
              byte_size: 40_000,
              asset_key: "stills/fp-cam-a/0.jpg",
            },
          ],
        });
      }
      return videoManifest({
        quick_fp: "fp-cam-b",
        stills: [],
        tiers: {
          "540p": [
            {
              index: 0,
              start_sec: 0,
              end_sec: 60,
              byte_size: 512_000,
              asset_key: "proxies/fp-cam-b/540p/0000.mp4",
            },
          ],
        },
      });
    });

    const user = userEvent.setup();
    const { container } = renderPanel(true);

    const preview = await screen.findByRole("region", {
      name: "Reframe crop preview",
    });
    await waitFor(() =>
      expect(preview).toHaveAttribute("data-has-media", "true"),
    );
    await waitFor(() => expect(preview.querySelector("img")).not.toBeNull());
    const img = preview.querySelector("img");
    expect(img).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/stills/fp-cam-a/0.jpg",
    );
    expect(preview.querySelector(".video-reframe-crop-box")).not.toBeNull();

    // Switch to Guest Cam -> renders proxy video behind crop box
    await user.click(screen.getByRole("button", { name: "Guest Cam" }));
    await waitFor(() => expect(preview.querySelector("video")).not.toBeNull());
    const video = preview.querySelector("video");
    expect(video).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-b/proxies/fp-cam-b/540p/0000.mp4",
    );
    await expectNoA11yViolations(container);
  });

  it("previews the file that the show reads and says why when it cannot tell", async () => {
    setHostProject();
    useDawStore.setState({ playheadSec: 25 });
    vi.mocked(fetchVideoCameras).mockImplementation(async () => ({
      visible: true,
      cameras: [videoCamera()],
    }));
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, fp) =>
      videoManifest({
        quick_fp: fp,
        stills: [],
        tiers: {
          "540p": [
            {
              index: 0,
              start_sec: 0,
              end_sec: 60,
              byte_size: 1,
              asset_key: `proxies/${fp}/540p/0000.mp4`,
            },
          ],
        },
      }),
    );
    vi.mocked(fetchCameraTimelines)
      .mockResolvedValueOnce(showTimelines({ "cam-a": cutTimeline() }))
      .mockRejectedValueOnce(new Error("Host is busy."));

    renderPanel(true);
    const preview = await screen.findByRole("region", {
      name: "Reframe crop preview",
    });
    await waitFor(() =>
      expect(preview.querySelector("video")?.getAttribute("src")).toContain(
        "proxies/fp-cam-a-2/540p/0000.mp4",
      ),
    );

    await userEvent.click(screen.getByRole("button", { name: "Refresh" }));
    await screen.findByText("Host is busy.");
    expect(preview.querySelector("video")).not.toBeNull();
  });

  it("falls back cleanly without preview manifest fetches on audio-only episodes", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });

    const { container } = renderPanel(true);
    await waitFor(() => expect(fetchVideoCameras).toHaveBeenCalledTimes(1));
    expect(fetchVideoManifest).not.toHaveBeenCalled();
    expect(container).toBeEmptyDOMElement();
  });

  it("updates crop-box geometry on aspect toggles, previews the captions as an export draws them, supports keyboard nudging/zoom/reset, and passes axe", async () => {
    showEpisode(PROJECT_PATH);
    vi.mocked(submitDocumentCommand).mockImplementation(pictureHost);
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          label: "Host",
          media: [videoCameraMedia({ width: 1920, height: 1080 })],
        }),
      ],
    });
    const user = userEvent.setup();
    const { container } = renderPanel(true);

    const panel = await screen.findByRole("region", {
      name: "Video reframe and captions",
    });
    const preview = within(panel).getByRole("region", {
      name: "Reframe crop preview",
    });
    const cropFocus = within(preview).getByRole("slider", {
      name: "Crop frame controls",
    });
    expect(cropFocus).toHaveAttribute("tabindex", "0");
    expect(preview.style.getPropertyValue("--source-aspect")).toBe(
      String(16 / 9),
    );

    const cropBox = preview.querySelector(
      ".video-reframe-crop-box",
    ) as HTMLElement;
    expect(cropBox).not.toBeNull();
    // Default aspect is 9:16 on 16:9 source -> width 31.60%, height 100.00%.
    expect(cropBox.style.getPropertyValue("--crop-width")).toBe("31.60%");
    expect(cropBox.style.getPropertyValue("--crop-height")).toBe("100.00%");

    const aspectGroup = within(panel).getByRole("group", {
      name: "Reframe aspect",
    });
    await user.click(within(aspectGroup).getByRole("button", { name: "1:1" }));
    expect(cropBox.style.getPropertyValue("--crop-width")).toBe("56.30%");
    expect(cropBox.style.getPropertyValue("--crop-height")).toBe("100.00%");

    await user.click(within(aspectGroup).getByRole("button", { name: "4:5" }));
    expect(cropBox.style.getPropertyValue("--crop-width")).toBe("45.00%");
    expect(cropBox.style.getPropertyValue("--crop-height")).toBe("100.00%");

    await user.click(within(aspectGroup).getByRole("button", { name: "16:9" }));
    expect(cropBox.style.getPropertyValue("--crop-width")).toBe("100.00%");
    expect(cropBox.style.getPropertyValue("--crop-height")).toBe("100.00%");

    // Keyboard controls on the focused crop frame controls.
    cropFocus.focus();
    await user.keyboard("{ArrowRight}");
    expect(panel).toHaveTextContent("Crop at 55% across, 50% down, zoom 1x");
    await user.keyboard("{Shift>}{ArrowLeft}{/Shift}");
    expect(panel).toHaveTextContent("Crop at 54% across, 50% down, zoom 1x");
    await user.keyboard("{ArrowDown}{Shift>}{ArrowUp}{/Shift}");
    expect(panel).toHaveTextContent("Crop at 54% across, 54% down, zoom 1x");
    await user.keyboard("=");
    expect(panel).toHaveTextContent("Crop at 54% across, 54% down, zoom 1.25x");
    await user.keyboard("-");
    expect(panel).toHaveTextContent("Crop at 54% across, 54% down, zoom 1x");
    // Modified keys must pass through without mutating framing.
    await user.keyboard("{Alt>}{ArrowLeft}{/Alt}");
    await user.keyboard("{Control>}{ArrowLeft}{/Control}");
    expect(panel).toHaveTextContent("Crop at 54% across, 54% down, zoom 1x");
    await user.keyboard("0");
    expect(panel).toHaveTextContent("Crop at 50% across, 50% down, zoom 1x");

    const capGroup = within(panel).getByRole("group", {
      name: "Program captions",
    });
    const picture = () => cropBox.querySelector("img");
    // A new project starts with captions off.
    expect(picture()).toBeNull();
    await user.click(
      within(capGroup).getByRole("button", { name: "Captions off" }),
    );
    await waitFor(() =>
      expect(picture()).toHaveAttribute("alt", "Welcome back friends"),
    );
    await user.click(within(capGroup).getByRole("button", { name: "Bold" }));
    await user.click(within(capGroup).getByRole("button", { name: "+1 line" }));
    await waitFor(() =>
      expect(fetchCaptionCues).toHaveBeenLastCalledWith(
        PROJECT_PATH,
        "16:9",
        { style_id: "bold", max_lines: 3 },
        expect.anything(),
      ),
    );
    await waitFor(() =>
      expect(drawCaptionPicture).toHaveBeenLastCalledWith(
        PROJECT_PATH,
        "16:9",
        {
          lines: ["Welcome", "back friends"],
          margin_v: 0,
          style_id: "bold",
        },
        expect.anything(),
      ),
    );
    await expectNoA11yViolations(container);

    // Hiding captions removes the overlay cleanly.
    await user.click(
      within(capGroup).getByRole("button", { name: "Captions on" }),
    );
    expect(picture()).toBeNull();

    await expectNoA11yViolations(container);
  });

  it("renders null for share:* and record:* keys via useHostVideoProjectPath with zero network calls", () => {
    for (const syntheticPath of ["share:tok-1", "record:rec-1"]) {
      useDawStore.getState().hydrate(syntheticPath, minimalProject());
      useDawStore.setState({ guestMode: null });
      const { container, unmount } = renderPanel(true);
      expect(container).toBeEmptyDOMElement();
      unmount();
    }
    expect(fetchVideoCameras).not.toHaveBeenCalled();
  });

  it("shows Checking cameras status when emptyFallback is provided, recovers via Retry after error, and wires Refresh in toolbar", async () => {
    setHostProject();
    let resolveInitial!: (value: {
      visible: boolean;
      cameras: ReturnType<typeof videoCamera>[];
    }) => void;
    let resolveRetry!: (value: {
      visible: boolean;
      cameras: ReturnType<typeof videoCamera>[];
    }) => void;
    let resolveToolbarRefresh!: (value: {
      visible: boolean;
      cameras: ReturnType<typeof videoCamera>[];
    }) => void;

    vi.mocked(fetchVideoCameras).mockReturnValueOnce(
      new Promise((res) => {
        resolveInitial = res;
      }),
    );

    const user = userEvent.setup();
    const { container, unmount } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoReframePanel emptyFallback={<p>No cameras connected</p>} />
      </ModelsContext.Provider>,
    );

    const status = screen.getByRole("status");
    expect(status).toHaveTextContent("Checking cameras…");
    expect(
      screen.getByRole("region", { name: "Video reframe and captions" }),
    ).toHaveAttribute("aria-busy", "true");
    expect(screen.queryByText("No cameras connected")).toBeNull();

    resolveInitial({ visible: false, cameras: [] });
    expect(await screen.findByText("No cameras connected")).toBeInTheDocument();
    await expectNoA11yViolations(container);
    unmount();

    // Standalone error state renders Retry and recovers via refresh(), then toolbar Refresh reloads.
    vi.mocked(fetchVideoCameras)
      .mockReset()
      .mockRejectedValueOnce(new Error("Reframe cameras failed"))
      .mockReturnValueOnce(
        new Promise((res) => {
          resolveRetry = res;
        }),
      )
      .mockReturnValueOnce(
        new Promise((res) => {
          resolveToolbarRefresh = res;
        }),
      );

    const errView = renderPanel(true);
    expect(
      await within(errView.container).findByText("Reframe cameras failed"),
    ).toBeInTheDocument();
    await expectNoA11yViolations(errView.container);

    const retryBtn = within(errView.container).getByRole("button", {
      name: "Retry",
    });
    await user.click(retryBtn);
    const busyRetry = within(errView.container).getByRole("button", {
      name: "Retry",
    });
    expect(busyRetry).toBeGated();
    expectTip(busyRetry, "Refreshing cameras.");
    expect(
      within(errView.container).getByRole("region", {
        name: "Video reframe and captions",
      }),
    ).toHaveAttribute("aria-busy", "true");

    resolveRetry({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Host Cam" })],
    });
    const recoveredPanel = await within(errView.container).findByRole(
      "region",
      {
        name: "Video reframe and captions",
      },
    );
    await waitFor(() => {
      expect(recoveredPanel).not.toHaveAttribute("aria-busy");
    });
    // Retry is gone, so the focus goes to the button that does the same.
    await waitFor(() =>
      expect(
        within(recoveredPanel).getByRole("button", { name: "Refresh" }),
      ).toHaveFocus(),
    );

    await user.click(
      within(recoveredPanel).getByRole("button", { name: "Refresh" }),
    );
    const busyRefresh = within(recoveredPanel).getByRole("button", {
      name: "Refresh",
    });
    expect(busyRefresh).toBeGated();
    expectTip(busyRefresh, "Refreshing cameras.");
    expect(recoveredPanel).toHaveAttribute("aria-busy", "true");

    resolveToolbarRefresh({
      visible: true,
      cameras: [
        videoCamera({ camera_id: "cam-a", label: "Host Cam" }),
        videoCamera({ camera_id: "cam-b", label: "Guest Cam" }),
      ],
    });
    expect(
      await within(recoveredPanel).findByRole("button", { name: "Guest Cam" }),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(recoveredPanel).not.toHaveAttribute("aria-busy");
    });
    await expectNoA11yViolations(errView.container);
  });

  describe("dragging the crop", () => {
    const LINE = /^(Sharp|Soft):/;

    async function openCrop(size = { width: 3840, height: 2160 }) {
      vi.mocked(fetchVideoCameras).mockResolvedValue({
        visible: true,
        cameras: [
          videoCamera({ media: [videoCameraMedia(size)] }),
          videoCamera({ camera_id: "cam-b", label: "Guest" }),
        ],
      });
      vi.mocked(submitDocumentCommand).mockImplementation(pictureHost);
      const view = renderPanel(true);
      const slider = await screen.findByRole("slider", {
        name: "Crop frame controls",
      });
      vi.spyOn(slider, "getBoundingClientRect").mockReturnValue(
        new DOMRect(0, 0, 400, 200),
      );
      const crop = slider.querySelector(".video-reframe-crop-box");
      if (!(crop instanceof HTMLElement)) throw new Error("No crop frame.");
      const press = (init = {}) =>
        fireEvent.pointerDown(crop, {
          pointerId: 1,
          button: 0,
          clientX: 200,
          clientY: 100,
          ...init,
        });
      const moveTo = (clientX: number) =>
        fireEvent.pointerMove(crop, { pointerId: 1, clientX, clientY: 100 });
      const release = async (clientX: number, shiftKey = false) => {
        await act(async () => {
          fireEvent.pointerUp(crop, {
            pointerId: 1,
            clientX,
            clientY: 100,
            shiftKey,
          });
          fireEvent.lostPointerCapture(crop, { pointerId: 1 });
          await Promise.resolve();
        });
      };
      return { ...view, slider, crop, press, moveTo, release };
    }

    beforeEach(() => {
      showEpisode(PROJECT_PATH);
      useDawStore.setState({ playheadSec: 0 });
    });

    it("moves the crop live and saves the shot once", async () => {
      const { container, slider, press, moveTo, release } = await openCrop();
      expect(screen.getByLabelText("Shot")).toHaveDisplayValue(
        "Shot at the playhead: 0:00 to 0:05",
      );
      expect(slider).toHaveAccessibleDescription(
        "Drag to frame this shot. Hold Shift to frame the camera's shots that have no crop of their own.",
      );
      press();
      moveTo(220);
      moveTo(240);
      expect(container).toHaveTextContent(
        "Crop at 60% across, 50% down, zoom 1x",
      );
      expect(submitDocumentCommand).not.toHaveBeenCalled();
      await release(240);
      expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
        PROJECT_PATH,
        "SetShotFraming",
        {
          shot_id: "shot-1",
          camera_id: "cam-a",
          framing: { aspect: "9:16", cx: 0.6, cy: 0.5, zoom: 1 },
        },
      );
      expect(container).toHaveTextContent(
        "This shot's own 9:16 crop: 60% across",
      );
      await expectNoA11yViolations(container);
    });

    it("saves the camera when Shift is down at release", async () => {
      const { press, moveTo, release } = await openCrop();
      press();
      moveTo(240);
      await release(240, true);
      expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
        PROJECT_PATH,
        "SetCameraFraming",
        {
          camera_id: "cam-a",
          framing: { aspect: "9:16", cx: 0.6, cy: 0.5, zoom: 1 },
        },
      );
    });

    it.each([
      ["Escape", () => fireEvent.keyDown(document.body, { key: "Escape" })],
      [
        "pointercancel",
        (crop: HTMLElement) => fireEvent.pointerCancel(crop, { pointerId: 1 }),
      ],
      [
        "a lost capture",
        (crop: HTMLElement) =>
          fireEvent.lostPointerCapture(crop, { pointerId: 1 }),
      ],
    ])("puts the crop back on %s and saves nothing", async (_name, stop) => {
      const { container, crop, press, moveTo, release } = await openCrop();
      press();
      moveTo(240);
      expect(container).toHaveTextContent("Crop at 60% across");
      stop(crop);
      expect(container).toHaveTextContent(
        "Crop at 50% across, 50% down, zoom 1x",
      );
      await release(260);
      expect(container).toHaveTextContent(
        "Crop at 50% across, 50% down, zoom 1x",
      );
      expect(submitDocumentCommand).not.toHaveBeenCalled();
    });

    it("saves nothing for a press without a move or another button", async () => {
      const { press, moveTo, release } = await openCrop();
      press();
      await release(200);
      press({ button: 2 });
      moveTo(240);
      await release(240);
      expect(submitDocumentCommand).not.toHaveBeenCalled();
    });

    it("keeps the arrow keys out of a drag", async () => {
      const { container, slider, press, moveTo, release } = await openCrop();
      press();
      moveTo(240);
      const key = createEvent.keyDown(slider, { key: "ArrowLeft" });
      fireEvent(slider, key);
      expect(key.defaultPrevented).toBe(true);
      await release(240);
      expect(container).toHaveTextContent("Crop at 60% across");
    });

    it("says what a drag does without a shot, in 4:5 and with no room", async () => {
      const user = userEvent.setup();
      const { slider } = await openCrop();
      act(() => useDawStore.setState({ playheadSec: 6 }));
      expect(slider).toHaveAccessibleDescription(
        "Drag to frame the camera's shots that have no crop of their own.",
      );
      act(() => useDawStore.setState({ playheadSec: 60 }));
      expect(
        screen.getByText(
          "No shot at the playhead. Pick a shot here or move the playhead.",
        ),
      ).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "4:5" }));
      expect(slider).toHaveAccessibleDescription(
        "Dragging moves this preview only. 4:5 uses the 9:16 crop. Change that one instead.",
      );
      await user.click(screen.getByRole("button", { name: "16:9" }));
      expect(slider).toHaveAccessibleDescription(
        "The crop fills the picture. Zoom in to drag it.",
      );
    });

    it("names the shot the drag began on while the show plays on", async () => {
      const { slider, press, moveTo, release } = await openCrop();
      press();
      moveTo(240);
      act(() => useDawStore.setState({ playheadSec: 6 }));
      expect(slider).toHaveAccessibleDescription(
        "Let go to frame the shot 0:00 to 0:05. Hold Shift to frame the camera's shots that have no crop of their own.",
      );
      await release(240);
      expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
        PROJECT_PATH,
        "SetShotFraming",
        expect.objectContaining({ shot_id: "shot-1" }),
      );
      expect(slider).toHaveAccessibleDescription(
        "Drag to frame the camera's shots that have no crop of their own.",
      );
    });

    it("can be grabbed only when it has room to move", async () => {
      const user = userEvent.setup();
      const { container, crop, press, moveTo, release } = await openCrop();
      expect(crop).toHaveAttribute("data-movable", "true");
      await user.click(screen.getByRole("button", { name: "16:9" }));
      expect(crop).not.toHaveAttribute("data-movable");
      press();
      moveTo(240);
      expect(container).toHaveTextContent("Crop at 50% across");
      await release(240);
      expect(submitDocumentCommand).not.toHaveBeenCalled();
    });

    it("speaks each run of presses, drag and auto-frame once, and not each step of a drag", async () => {
      vi.mocked(autoReframeCamera).mockResolvedValue(autoReframeResult());
      const say = vi.fn();
      useDawStore.setState({ announceStatus: say });
      const user = userEvent.setup();
      const { container, slider, press, moveTo, release } = await openCrop();
      const click = (name: string) =>
        user.click(screen.getByRole("button", { name }));
      const saved = (place: string) =>
        waitFor(() =>
          expect(say).toHaveBeenCalledExactlyOnceWith(
            `${place}. Saved for this shot, which is now pinned.`,
            expect.objectContaining({ undo: expect.any(String) }),
          ),
        );

      await click("Nudge right");
      await click("Nudge up");
      await click("Zoom in");
      await saved("Crop at 55% across, 45% down, zoom 1.25x");

      say.mockClear();
      await click("Auto-frame");
      await saved(
        "Found a face in 22 of 24 frames. Crop at 48% across, 36% down, zoom 1.2x",
      );
      say.mockClear();
      await click("Auto-frame");
      await waitFor(() =>
        expect(say).toHaveBeenCalledExactlyOnceWith(
          "Found a face in 22 of 24 frames.",
          { toast: false },
        ),
      );

      const pill = screen.getByText("Auto-frame applied");
      expect(pill.closest("output, [aria-live], [role=status]")).toBeNull();
      const place = "Crop at 48% across, 36% down, zoom 1.2x";
      const readout = screen.getByText(place);
      expect(readout.closest("output, [aria-live], [role=status]")).toBeNull();
      expect(slider).toHaveAttribute("aria-valuetext", place);

      say.mockClear();
      press();
      moveTo(220);
      moveTo(240);
      expect(container).toHaveTextContent("Crop at 58% across");
      expect(slider).toHaveAttribute("aria-valuetext", place);
      expect(say).not.toHaveBeenCalled();
      await release(240);
      await saved("Crop at 58% across, 42% down, zoom 1.2x");
      expect(slider).toHaveAttribute(
        "aria-valuetext",
        "Crop at 58% across, 42% down, zoom 1.2x",
      );
      act(() => useDawStore.setState({ playheadSec: 6 }));
      expect(screen.queryByText("Auto-frame applied")).toBeNull();
      await expectNoA11yViolations(container);
    });

    it("keeps the focus on a button that works, and hands it over at a limit", async () => {
      const user = userEvent.setup();
      let answer!: (value: ReturnType<typeof autoReframeResult>) => void;
      vi.mocked(autoReframeCamera).mockReturnValue(
        new Promise((resolve) => {
          answer = resolve;
        }),
      );
      await openCrop();
      const auto = screen.getByRole("button", { name: "Auto-frame" });
      await user.click(auto);
      expect(auto).toBeGated();
      expect(auto).toHaveFocus();
      await act(async () => answer(autoReframeResult()));
      await waitFor(() => expect(auto).toHaveFocus());

      const more = screen.getByRole("button", { name: "+1 line" });
      const less = screen.getByRole("button", { name: "-1 line" });
      await user.click(more);
      expect(more).toHaveFocus();
      await user.click(more);
      expect(more).toBeGated();
      expect(less).toHaveFocus();
    });

    it("tells two short shots in the list apart", async () => {
      showEpisode(PROJECT_PATH, {
        shots: [
          programShot("shot-1", 0, 4.1, "cam-a"),
          programShot("shot-2", 4.1, 4.25, "cam-a"),
          programShot("shot-3", 4.25, 4.4, "cam-a"),
        ],
      });
      await openCrop();
      expect(
        within(screen.getByLabelText("Shot"))
          .getAllByRole("option")
          .map((option) => option.textContent),
      ).toEqual([
        "Shot at the playhead: 0:00 to 0:04",
        "0:00 to 0:04",
        "00:04.100 to 00:04.250",
        "00:04.250 to 00:04.400",
      ]);
    });

    it("says how sharp the crop exports", async () => {
      const user = userEvent.setup();
      const uhd = await openCrop();
      expect(screen.getByText(LINE)).toHaveTextContent(
        "Sharp: 1215 × 2160 pixels for a 1080 × 1920 export",
      );
      uhd.unmount();

      const hd = await openCrop({ width: 1920, height: 1080 });
      expect(screen.getByText(LINE)).toHaveTextContent(
        "Soft: enlarged 1.8 times for a 1080 × 1920 export",
      );
      await user.click(screen.getByRole("button", { name: "Zoom in" }));
      expect(screen.getByText(LINE)).toHaveTextContent("enlarged 2.2 times");
      hd.unmount();

      await openCrop({ width: 0, height: 0 });
      expect(screen.queryByText(LINE)).toBeNull();
    });
  });
});
