import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchVideoCameras, fetchVideoManifest } from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  videoCamera,
  videoCameraMedia,
  videoManifest,
} from "../test/videoMonitorFixtures";
import {
  buildMonitorOverlaysFromList,
  buildMonitorOverlaysFromResponse,
} from "../video/monitorOverlays";
import { overlayPreviewSeekSec } from "../video/videoOverlaysDraft";
import { VideoMonitor } from "./VideoMonitor";
import { VideoMonitorOverlayLayers } from "./VideoMonitorOverlayLayers";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  cancelVideoPrepare: async () => [],
  drawOverlayPicture: async () => new Blob(["png"]),
  fetchVideoPrepare: async () => [],
  startVideoPrepare: async () => [],
  fetchVideoCameras: vi.fn(),
  fetchCameraTimelines: async () => ({ cameras: {}, picture: [] }),
  fetchVideoManifest: vi.fn(),
  fetchVideoStill: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-ov/episode.sharecut";

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function projectWithOverlays() {
  return {
    ...minimalProject(),
    tracks: [
      { id: "trk-host", label: "Host", role: "host", speaker: "Alex Rivera" },
    ],
    program: {
      overlays: [
        {
          id: "ov-lt-1",
          kind: "lower_third",
          start: 1,
          end: 5,
          ref: "trk-host",
          subtitle: "Co-host",
          z: 0,
          fadeInSec: 0,
          fadeOutSec: 0,
        },
        {
          id: "ov-broll-1",
          kind: "broll",
          start: 7,
          end: 12,
          ref: "src-broll-city",
          z: 1,
        },
      ],
    },
    sources: [
      {
        id: "src-broll-city",
        path: "/Users/host/private/media/downtown-clip.mp4",
        video: { width: 1920, height: 1080, rotation: 0 },
      },
    ],
  };
}

beforeEach(() => {
  window.localStorage.clear();
  vi.clearAllMocks();
});

afterEach(() => {
  useDawStore.setState({
    project: null,
    projectPath: "",
    guestMode: null,
    playheadSec: 0,
    isPlaying: false,
  });
  vi.clearAllMocks();
});

describe("VideoMonitorOverlayLayers", () => {
  beforeEach(() => {
    URL.createObjectURL = () => "blob:overlay";
    URL.revokeObjectURL = () => undefined;
  });

  it("positions active overlays with percentage CSS vars and hides outside windows", () => {
    const bundle = buildMonitorOverlaysFromList(
      [
        {
          id: "ov-lt",
          kind: "lower_third",
          start: 1,
          end: 4,
          ref: "trk-1",
          subtitle: "Guest",
          z: 0,
          fadeInSec: 0,
          fadeOutSec: 0,
        },
        {
          id: "ov-still",
          kind: "still",
          start: 3,
          end: 6,
          ref: "src-still",
          z: 1,
          media_path: "/private/host/slides/revenue.png",
        },
      ],
      [{ id: "trk-1", speaker: "Samira" }],
    );

    const { rerender, container } = render(
      <VideoMonitorOverlayLayers
        bundle={bundle}
        playheadSec={3.5}
        aspectRatio="16:9"
      />,
    );

    expect(screen.getByText("Samira")).toBeInTheDocument();
    expect(screen.getByText("Guest")).toBeInTheDocument();
    expect(screen.getByText("Still")).toBeInTheDocument();
    expect(screen.getByText("revenue.png")).toBeInTheDocument();
    expect(container.textContent).not.toContain("/private/host/");

    const ltNode = container.querySelector('[data-overlay-id="ov-lt"]');
    expect(ltNode).not.toBeNull();
    expect(ltNode?.getAttribute("style")).toContain("--ov-left:");
    expect(ltNode?.getAttribute("style")).toContain("--ov-opacity: 1.0000");

    rerender(
      <VideoMonitorOverlayLayers
        bundle={bundle}
        playheadSec={10}
        aspectRatio="16:9"
      />,
    );
    expect(container.querySelector(".video-monitor-overlays")).toBeNull();
  });

  it("wires live Overlays toggle and playhead window updates inside VideoMonitor without blocking camera clicks", async () => {
    const user = userEvent.setup();
    useDawStore
      .getState()
      .hydrate(PROJECT_PATH, projectWithOverlays() as never);
    useDawStore.setState({ guestMode: null, playheadSec: 2, isPlaying: false });

    const camA = videoCamera({ camera_id: "cam-a", label: "Wide Cam" });
    const camB = videoCamera({
      camera_id: "cam-b",
      label: "Close Cam",
      media: [videoCameraMedia({ quick_fp: "fp-cam-b" })],
    });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camA, camB],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(videoManifest());

    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoMonitor />
      </ModelsContext.Provider>,
    );

    const viewport = await screen.findByRole("region", {
      name: "Compositor viewport",
    });
    const title = () => screen.queryByRole("img", { name: "Alex Rivera" });
    await waitFor(() => expect(title()).toBeInTheDocument());
    expect(viewport.textContent).not.toContain("/Users/host/");

    const toggle = screen.getByRole("button", { name: "Overlays" });
    expect(toggle).toHaveAttribute("aria-pressed", "true");

    // Underlying camera selection remains clickable while overlay layer covers stage
    const camBSlotButtons = screen.getAllByRole("button", {
      name: "Close Cam",
    });
    await user.click(camBSlotButtons[camBSlotButtons.length - 1]!);
    expect(camBSlotButtons[camBSlotButtons.length - 1]).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    // Toggle overlays off and back on cleanly
    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    expect(title()).toBeNull();

    await user.click(toggle);
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(title()).toBeInTheDocument());

    // Advancing playhead switches from lower_third to b-roll and disappears outside windows
    act(() => {
      useDawStore.setState({ playheadSec: 8 });
    });
    expect(title()).toBeNull();
    await screen.findByRole("img", { name: "downtown-clip.mp4" });
    expect(viewport.textContent).not.toContain("/Users/host/");

    await expectNoA11yViolations(container);

    act(() => {
      useDawStore.setState({ playheadSec: 15 });
    });
    expect(viewport.querySelector(".video-monitor-overlays")).toBeNull();
  });

  it("renders lower-third at --ov-opacity 0.0000 at start_sec and 1.0000 when sought via overlayPreviewSeekSec", () => {
    const bundle = buildMonitorOverlaysFromResponse(
      [
        {
          id: "ov-fade-lt",
          kind: "lower_third",
          start_sec: 1.0,
          end_sec: 5.0,
          duration_sec: 4.0,
          ref: "trk-host",
          z: 0,
        },
      ],
      { tracks: [{ id: "trk-host", speaker: "Alex Rivera" }] },
    );
    const { container, rerender } = render(
      <VideoMonitorOverlayLayers
        bundle={bundle}
        playheadSec={1.0}
        aspectRatio="16:9"
      />,
    );
    const atStartLayer = container.querySelector(
      '[data-overlay-id="ov-fade-lt"]',
    );
    expect(atStartLayer).not.toBeNull();
    expect(atStartLayer?.getAttribute("style")).toContain(
      "--ov-opacity: 0.0000",
    );

    rerender(
      <VideoMonitorOverlayLayers
        bundle={bundle}
        playheadSec={overlayPreviewSeekSec(1.0, 5.0)}
        aspectRatio="16:9"
      />,
    );
    const atSeekLayer = container.querySelector(
      '[data-overlay-id="ov-fade-lt"]',
    );
    expect(atSeekLayer).not.toBeNull();
    expect(atSeekLayer?.getAttribute("style")).toContain(
      "--ov-opacity: 1.0000",
    );
  });
});
