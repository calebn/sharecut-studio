import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  addVideoOverlay,
  fetchVideoOverlays,
  planVideoOverlayLayout,
  removeVideoOverlay,
} from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  overlayEntry,
  overlayLayoutPlanResponse,
  overlayListResponse,
  overlayMutationResponse,
} from "../test/videoOverlaysFixtures";
import { VideoOverlaysPanel } from "./VideoOverlaysPanel";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoOverlays: vi.fn(),
  addVideoOverlay: vi.fn(),
  removeVideoOverlay: vi.fn(),
  planVideoOverlayLayout: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-18/episode.sharecut";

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

describe("VideoOverlaysPanel", () => {
  beforeEach(() => {
    clearHostProject();
    vi.mocked(fetchVideoOverlays).mockResolvedValue(overlayListResponse());
  });

  afterEach(() => {
    clearHostProject();
    vi.resetAllMocks();
  });

  it("renders nothing and makes zero requests when video disabled, guest mode, or Home", () => {
    setHostProject();
    const { container: off } = render(
      <ModelsContext.Provider value={models(false)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    expect(off.firstChild).toBeNull();

    useDawStore.setState({ guestMode: "view" });
    const { container: guest } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    expect(guest.firstChild).toBeNull();

    clearHostProject();
    const { container: home } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    expect(home.firstChild).toBeNull();
    expect(fetchVideoOverlays).not.toHaveBeenCalled();
  });

  it("renders nothing when visible === false (audio-only sovereignty)", async () => {
    setHostProject();
    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({ visible: false, overlays: [] }),
    );

    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(fetchVideoOverlays).toHaveBeenCalledTimes(1);
    });
    expect(container.firstChild).toBeNull();
  });

  it("adds, removes, and previews overlay layout cleanly with axe clean", async () => {
    setHostProject();
    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({ overlays: [] }),
    );
    const added = overlayEntry({
      id: "ov-broll-1",
      kind: "broll",
      ref: "desk-broll",
      start_sec: 1,
      end_sec: 5,
      z: 1,
      media_path: "broll/desk.mp4",
    });
    vi.mocked(addVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "add",
        overlay_id: "ov-broll-1",
        overlay: added,
        overlays: [added],
      }),
    );
    vi.mocked(removeVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "remove",
        overlay_id: "ov-broll-1",
        overlay: null,
        overlays: [],
      }),
    );
    vi.mocked(planVideoOverlayLayout).mockResolvedValue(
      overlayLayoutPlanResponse({ aspect: "9:16", width: 1080, height: 1920 }),
    );

    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("region", { name: "Video overlays" }),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByText("No video overlays on this timeline yet."),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Brand template: Studio Brand · Inter/),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("radio", { name: "B-Roll" }));
    const mediaInput = screen.getByLabelText("Media ID");
    await user.clear(mediaInput);
    await user.type(mediaInput, "desk-broll");
    await user.type(screen.getByLabelText("Media asset"), "broll/desk.mp4");

    const endInput = screen.getByLabelText("End (s)");
    await user.clear(endInput);
    await user.type(endInput, "0");
    expect(screen.getByRole("button", { name: "Add overlay" })).toBeDisabled();

    await user.clear(endInput);
    await user.type(endInput, "5");
    await user.click(screen.getByRole("button", { name: "Add overlay" }));

    await waitFor(() => {
      expect(addVideoOverlay).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          kind: "broll",
          ref: "desk-broll",
          mediaPath: "broll/desk.mp4",
        }),
      );
    });
    expect(
      screen.getByText(/desk-broll · 1\.0s–5\.0s · z:1 · broll\/desk\.mp4/),
    ).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Aspect"), "9:16");
    await user.click(screen.getByRole("button", { name: "Preview layout" }));
    await waitFor(() => {
      expect(planVideoOverlayLayout).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          aspect: "9:16",
        }),
      );
    });
    expect(
      screen.getByText(/Layout at 3\.0s \(9:16, 1080x1920\): 1 active layers/),
    ).toBeInTheDocument();

    await expectNoA11yViolations(container);

    await user.click(
      screen.getByRole("button", { name: "Remove overlay ov-broll-1" }),
    );
    await waitFor(() => {
      expect(removeVideoOverlay).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          overlayId: "ov-broll-1",
        }),
      );
    });
    expect(
      screen.getByText("No video overlays on this timeline yet."),
    ).toBeInTheDocument();
  });

  it("shows error with Retry action when initial load fails", async () => {
    setHostProject();
    vi.mocked(fetchVideoOverlays)
      .mockRejectedValueOnce(new Error("Overlays load failed"))
      .mockResolvedValueOnce(overlayListResponse());

    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Overlays load failed",
      );
    });
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(
        screen.getByText(/Brand template: Studio Brand/),
      ).toBeInTheDocument();
    });
  });
});
