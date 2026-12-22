import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  autoReframeCamera,
  fetchCameraTimelines,
  fetchVideoCameras,
  fetchVideoManifest,
  renderVideoCaptions,
  submitDocumentCommand,
} from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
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
  moveProgram,
  pictureHost,
  renderedCaptions,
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
  renderVideoCaptions: vi.fn(),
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

  it("adjusts framing, saves camera & shot reframe, runs auto-reframe, saves/renders captions, and passes axe", async () => {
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
    vi.mocked(renderVideoCaptions).mockResolvedValue(
      renderedCaptions({ fmt: "vtt", cue_count: 8, word_count: 42 }),
    );

    const user = userEvent.setup();
    const { container } = renderPanel(true);

    const panel = await screen.findByRole("region", {
      name: "Video reframe and captions",
    });

    // Blank label falls back cleanly to camera_id ("cam-a").
    const camGroup = within(panel).getByRole("group", {
      name: "Reframe camera",
    });
    expect(
      within(camGroup).getByRole("button", { name: "cam-a" }),
    ).toBeInTheDocument();
    await user.click(within(camGroup).getByRole("button", { name: "Guest" }));

    await user.click(within(panel).getByRole("button", { name: "Zoom in" }));
    await user.click(
      within(panel).getByRole("button", { name: "Save camera framing" }),
    );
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

    const shotInput = within(panel).getByLabelText("Shot ID");
    await user.clear(shotInput);
    await user.type(shotInput, "shot-2");
    expect(
      within(panel).getByText(
        "No 9:16 framing on this shot. It uses the camera's.",
      ),
    ).toBeInTheDocument();
    await user.click(
      within(panel).getByRole("button", { name: "Save shot framing" }),
    );
    expect(
      await within(panel).findByText(
        "Shot 9:16 framing: cx=0.50 cy=0.50 zoom=1.25x",
      ),
    ).toBeInTheDocument();

    await user.click(
      within(panel).getByRole("button", { name: "Apply auto-frame" }),
    );
    expect(
      await within(panel).findByText("Split view suggested"),
    ).toBeInTheDocument();
    expect(within(panel).getByText("Auto-frame applied")).toBeInTheDocument();

    const capGroup = within(panel).getByRole("group", {
      name: "Program captions",
    });
    await user.click(within(capGroup).getByRole("button", { name: "Bold" }));
    await user.click(within(capGroup).getByRole("button", { name: "+1 line" }));
    await user.click(within(capGroup).getByRole("button", { name: "VTT" }));
    await user.click(
      within(capGroup).getByRole("button", { name: "Save caption settings" }),
    );
    expect(
      await within(capGroup).findByText("Saved captions (off, bold, 3 lines)."),
    ).toBeInTheDocument();
    act(() => {
      moveProgram({
        captions: { ...shownProgram().captions, enabled: true, max_lines: 1 },
      });
    });
    expect(
      within(capGroup).getByText("Saved captions (on, bold, 1 lines)."),
    ).toBeInTheDocument();
    expect(
      within(capGroup).getByRole("button", { name: "Captions on" }),
    ).toHaveAttribute("aria-pressed", "true");
    await user.click(
      within(capGroup).getByRole("button", { name: "Render captions" }),
    );
    expect(
      await within(capGroup).findByText(/Rendered VTT \(8 cues, 42 words/),
    ).toBeInTheDocument();

    const aspectGroup = within(panel).getByRole("group", {
      name: "Reframe aspect",
    });
    await user.click(within(aspectGroup).getByRole("button", { name: "4:5" }));
    expect(
      within(panel).getByRole("button", { name: "Save camera framing" }),
    ).toBeDisabled();
    expect(
      within(panel).getByRole("button", { name: "Apply auto-frame" }),
    ).toBeDisabled();
    expect(
      within(panel).getByRole("button", { name: "Save shot framing" }),
    ).toBeDisabled();
    expect(
      within(panel).getByRole("button", { name: "Clear shot framing" }),
    ).toBeDisabled();
    expect(
      within(panel).getByRole("button", { name: "Preview auto-frame" }),
    ).toBeEnabled();

    await expectNoA11yViolations(container);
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

  it("extracts real episode Program shotIds in VideoReframePanelHost and honors initialCameraId/initialShotId", async () => {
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
    expect(within(panel).getByLabelText("Shot ID")).toHaveValue("shot-prog-2");

    await user.click(
      within(panel).getByRole("button", { name: "Save shot framing" }),
    );
    await waitFor(() =>
      expect(submitDocumentCommand).toHaveBeenCalledWith(
        PROJECT_PATH,
        "SetShotFraming",
        {
          shot_id: "shot-prog-2",
          framing: { aspect: "9:16", cx: 0.5, cy: 0.5, zoom: 1 },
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
              sha256: "still0",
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
              sha256: "abc123",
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
              sha256: fp,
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

  it("updates crop-box geometry on aspect toggles, previews ASS/VTT captions, supports keyboard nudging/zoom/reset, and passes axe", async () => {
    setHostProject();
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
    vi.mocked(renderVideoCaptions)
      .mockResolvedValueOnce(
        renderedCaptions({
          fmt: "ass",
          text: "[Script Info]\nTitle: ShareCut Captions\n[Events]\nDialogue: 0,0:00:00.00,0:00:02.00,Bold,Host,0,0,0,,{\\b1}Welcome\\N{\\k25}back friends",
        }),
      )
      .mockResolvedValueOnce(
        renderedCaptions({
          fmt: "vtt",
          text: "WEBVTT\nKind: captions\nLanguage: en\n\n1\n00:00:01.000 --> 00:00:03.000\n<c>Live</c> VTT caption\nSecond VTT line",
        }),
      );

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
    expect(panel).toHaveTextContent("cx=0.55 cy=0.50 zoom=1.00x");
    await user.keyboard("{Shift>}{ArrowLeft}{/Shift}");
    expect(panel).toHaveTextContent("cx=0.54 cy=0.50 zoom=1.00x");
    await user.keyboard("{ArrowDown}{Shift>}{ArrowUp}{/Shift}");
    expect(panel).toHaveTextContent("cx=0.54 cy=0.54 zoom=1.00x");
    await user.keyboard("=");
    expect(panel).toHaveTextContent("cx=0.54 cy=0.54 zoom=1.25x");
    await user.keyboard("-");
    expect(panel).toHaveTextContent("cx=0.54 cy=0.54 zoom=1.00x");
    // Modified keys must pass through without mutating framing.
    await user.keyboard("{Alt>}{ArrowLeft}{/Alt}");
    await user.keyboard("{Control>}{ArrowLeft}{/Control}");
    expect(panel).toHaveTextContent("cx=0.54 cy=0.54 zoom=1.00x");
    await user.keyboard("0");
    expect(panel).toHaveTextContent("cx=0.50 cy=0.50 zoom=1.00x");

    // Caption overlay updates style, maxLines, active-word highlight, and parsed ASS/VTT cues.
    const capGroup = within(panel).getByRole("group", {
      name: "Program captions",
    });
    // A new project starts with captions off.
    expect(cropBox.querySelector(".video-reframe-caption-preview")).toBeNull();
    await user.click(
      within(capGroup).getByRole("button", { name: "Captions off" }),
    );
    const overlay = cropBox.querySelector(
      ".video-reframe-caption-preview",
    ) as HTMLElement;
    expect(overlay).not.toBeNull();
    expect(overlay).toHaveAttribute("data-caption-style", "default");
    expect(overlay).toHaveAttribute("data-max-lines", "2");
    expect(overlay).toHaveAttribute("data-highlight-active", "false");
    expect(overlay).toHaveTextContent("Sample live caption preview");

    await user.click(within(capGroup).getByRole("button", { name: "Bold" }));
    await user.click(within(capGroup).getByRole("button", { name: "+1 line" }));
    await user.click(
      within(capGroup).getByRole("button", { name: "Highlight active word" }),
    );
    await user.click(
      within(capGroup).getByRole("button", { name: "Render captions" }),
    );

    await waitFor(() => expect(overlay).toHaveTextContent("Welcome"));
    expect(overlay).toHaveAttribute("data-caption-style", "bold");
    expect(overlay).toHaveAttribute("data-max-lines", "3");
    expect(overlay).toHaveAttribute("data-highlight-active", "true");
    expect(overlay).toHaveTextContent("back friends");
    expect(overlay.textContent).not.toContain("{");
    expect(overlay.textContent).not.toContain("Dialogue:");
    const activeSpan = overlay.querySelector(".video-reframe-caption-active");
    expect(activeSpan).toHaveTextContent("Welcome");

    await user.click(within(capGroup).getByRole("button", { name: "VTT" }));
    await user.click(
      within(capGroup).getByRole("button", { name: "Render captions" }),
    );
    await waitFor(() => expect(overlay).toHaveTextContent("Live VTT caption"));
    expect(overlay).toHaveTextContent("Second VTT line");
    expect(overlay.textContent).not.toContain("-->");
    expect(overlay.textContent).not.toContain("<c>");
    expect(
      overlay.querySelector(".video-reframe-caption-active"),
    ).toHaveTextContent("Live");
    await expectNoA11yViolations(container);

    // Hiding captions removes the overlay cleanly.
    await user.click(
      within(capGroup).getByRole("button", { name: "Captions on" }),
    );
    expect(cropBox.querySelector(".video-reframe-caption-preview")).toBeNull();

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
    expect(busyRetry).toBeDisabled();
    expect(busyRetry).toHaveAttribute("title", "Refreshing cameras.");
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

    await user.click(
      within(recoveredPanel).getByRole("button", { name: "Refresh" }),
    );
    const busyRefresh = within(recoveredPanel).getByRole("button", {
      name: "Refresh",
    });
    expect(busyRefresh).toBeDisabled();
    expect(busyRefresh).toHaveAttribute("title", "Refreshing cameras.");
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
});
