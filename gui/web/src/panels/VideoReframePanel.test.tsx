import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  autoReframeCamera,
  configureVideoCaptions,
  fetchVideoCameras,
  renderVideoCaptions,
  setCameraReframe,
  setShotReframe,
} from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { videoCamera } from "../test/videoMonitorFixtures";
import {
  autoReframeResult,
  captionsConfig,
  reframeUpdate,
  renderedCaptions,
} from "../test/videoReframeFixtures";
import { VideoReframePanel } from "./VideoReframePanel";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoCameras: vi.fn(),
  setCameraReframe: vi.fn(),
  setShotReframe: vi.fn(),
  autoReframeCamera: vi.fn(),
  configureVideoCaptions: vi.fn(),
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
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({ camera_id: "cam-a", label: "  " }),
        videoCamera({ camera_id: "cam-b", label: "Guest" }),
      ],
    });
    vi.mocked(setCameraReframe).mockResolvedValue(reframeUpdate());
    vi.mocked(setShotReframe).mockResolvedValue(
      reframeUpdate({ target_kind: "shot", target_id: "shot-2" }),
    );
    vi.mocked(autoReframeCamera).mockResolvedValue(
      autoReframeResult({ applied: true, split_recommended: true }),
    );
    vi.mocked(configureVideoCaptions).mockResolvedValue(
      captionsConfig({ style_id: "bold", max_lines: 3 }),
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
      expect(setCameraReframe).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          cameraId: "cam-b",
          framing: { aspect: "9:16", cx: 0.5, cy: 0.5, zoom: 1.25 },
        }),
      ),
    );

    const shotInput = within(panel).getByLabelText("Shot ID");
    await user.clear(shotInput);
    await user.type(shotInput, "shot-2");
    await user.click(
      within(panel).getByRole("button", { name: "Save shot framing" }),
    );
    await waitFor(() =>
      expect(setShotReframe).toHaveBeenCalledWith(
        expect.objectContaining({ shotId: "shot-2", aspect: "9:16" }),
      ),
    );

    await user.click(
      within(panel).getByRole("button", { name: "Apply auto-frame" }),
    );
    expect(
      await within(panel).findByText("Split view suggested"),
    ).toBeInTheDocument();

    const capGroup = within(panel).getByRole("group", {
      name: "Program captions",
    });
    await user.click(within(capGroup).getByRole("button", { name: "Bold" }));
    await user.click(within(capGroup).getByRole("button", { name: "+1 line" }));
    await user.click(within(capGroup).getByRole("button", { name: "VTT" }));
    await user.click(
      within(capGroup).getByRole("button", { name: "Save caption settings" }),
    );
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
      video: {
        program: {
          shots: [
            { id: "shot-prog-1", s: 0, e: 4, c: "cam-a" },
            { id: "shot-prog-2", s: 4, e: 8, c: "cam-b" },
          ],
        },
      },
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
    vi.mocked(setShotReframe).mockResolvedValue(
      reframeUpdate({ target_kind: "shot", target_id: "shot-prog-2" }),
    );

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
      expect(setShotReframe).toHaveBeenCalledWith(
        expect.objectContaining({
          shotId: "shot-prog-2",
          aspect: "9:16",
        }),
      ),
    );
  });
});
