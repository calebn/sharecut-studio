import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchVideoCameras, setCameraReframe } from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import { PhoneVideoControls } from "./PhoneVideoControls";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoCameras: vi.fn(),
  setCameraReframe: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-12-mobile/episode.sharecut";

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function setHostProject() {
  useDawStore.getState().hydrate(
    PROJECT_PATH,
    minimalProject({
      tracks: [sampleTrack({ id: "track-1", label: "Host" })],
    }),
  );
  useDawStore.setState({ guestMode: null });
}

function clearHostProject() {
  useDawStore.setState({ project: null, projectPath: "", guestMode: null });
}

describe("PhoneVideoControls", () => {
  beforeEach(() => {
    clearHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          label: "   ",
          media: [videoCameraMedia({ synced: true })],
        }),
        videoCamera({
          camera_id: "cam-b",
          label: "Guest angle",
          media: [videoCameraMedia({ media_id: "m-b", synced: true })],
        }),
      ],
    });
    vi.mocked(setCameraReframe).mockResolvedValue({
      target_kind: "camera",
      target_id: "cam-b",
      aspect: "9:16",
      cx: 0.45,
      cy: 0.5,
      zoom: 1.25,
      cleared: false,
    });
  });

  afterEach(() => {
    clearHostProject();
    vi.resetAllMocks();
  });

  it("renders nothing and makes zero requests when video disabled, guest mode, or Home", () => {
    setHostProject();
    const { container: off } = render(
      <ModelsContext.Provider value={models(false)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );
    expect(off.firstChild).toBeNull();

    useDawStore.setState({ guestMode: "view" });
    const { container: guest } = render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );
    expect(guest.firstChild).toBeNull();

    clearHostProject();
    const { container: home } = render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );
    expect(home.firstChild).toBeNull();
    expect(fetchVideoCameras).not.toHaveBeenCalled();
  });

  it("renders nothing when visible === false (audio-only sovereignty)", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });

    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(fetchVideoCameras).toHaveBeenCalledTimes(1);
    });
    expect(container.firstChild).toBeNull();
  });

  it("switches monitor size, picks angle & layout, saves compact reframe, and passes axe", async () => {
    setHostProject();
    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("region", { name: "Phone video controls" }),
      ).toBeInTheDocument();
    });

    expect(screen.getByText("360p mobile")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /cam-a camera/ }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Aspect 4:5" }),
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole("radio", { name: "Collapsed" }));
    await user.click(screen.getByRole("radio", { name: "Full" }));
    expect(screen.getByText(/Monitor: full/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Grid layout" }));
    await user.click(
      screen.getByRole("button", { name: "Guest angle camera" }),
    );
    await user.click(screen.getByRole("button", { name: "Aspect 9:16" }));
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    await user.click(screen.getByRole("button", { name: "Left" }));

    await waitFor(() => {
      expect(setCameraReframe).toHaveBeenLastCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          cameraId: "cam-b",
          framing: { aspect: "9:16", cx: 0.45, cy: 0.5, zoom: 1.25 },
        }),
      );
    });
    expect(
      screen.getByText(/Camera: Guest angle · Layout: grid · Aspect: 9:16/),
    ).toBeInTheDocument();

    await expectNoA11yViolations(container);
  });

  it("shows Retry action when initial camera load fails", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras)
      .mockRejectedValueOnce(new Error("Cameras unavailable"))
      .mockResolvedValueOnce({
        visible: true,
        cameras: [videoCamera()],
      });

    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Cameras unavailable",
      );
    });
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(screen.getByText("360p mobile")).toBeInTheDocument();
    });
  });
});
