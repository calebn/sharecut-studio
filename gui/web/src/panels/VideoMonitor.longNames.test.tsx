import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchVideoCameras,
  fetchVideoManifest,
  fetchVideoOverlays,
} from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  videoCamera,
  videoCameraMedia,
  videoManifest,
} from "../test/videoMonitorFixtures";
import { VideoMonitor } from "./VideoMonitor";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  cancelVideoPrepare: vi.fn(async () => []),
  fetchVideoPrepare: vi.fn(async () => []),
  startVideoPrepare: vi.fn(async () => []),
  fetchVideoCameras: vi.fn(),
  fetchCameraTimelines: async () => ({ cameras: {}, picture: [] }),
  fetchVideoManifest: vi.fn(),
  fetchCaptionCues: async () => [],
  fetchVideoOverlays: vi.fn(),
  fetchVideoStill: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-12-long-names/episode.sharecut";
const LONG_SPACED =
  "Main Host 4K Overhead Sony FX30 Wide Angle Camera (Channel 1)";
const LONG_UNBROKEN = "GuestCamera_Unbroken48CharacterChannelFilename01Label";

function models(): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video: true,
  };
}

describe("VideoMonitor long camera names", () => {
  beforeEach(() => {
    window.localStorage.clear();
    useDawStore.getState().hydrate(
      PROJECT_PATH,
      minimalProject({
        video: programView({
          cameras: [
            programCamera("cam-a", { label: LONG_SPACED }),
            programCamera("cam-b", { label: LONG_UNBROKEN }),
          ],
          shots: [programShot("shot-1", 0, 120, "cam-a")],
        }),
      }),
    );
    useDawStore.setState({
      guestMode: null,
      playheadSec: 4,
      isPlaying: false,
      programSession: emptyProgramSession(PROJECT_PATH),
    });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          label: LONG_SPACED,
          media: [videoCameraMedia({ quick_fp: "fp-a", synced: true })],
        }),
        videoCamera({
          camera_id: "cam-b",
          label: LONG_UNBROKEN,
          media: [videoCameraMedia({ quick_fp: "fp-b", synced: true })],
        }),
      ],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(
      videoManifest({ quick_fp: "fp-a" }),
    );
    vi.mocked(fetchVideoOverlays).mockResolvedValue({
      visible: true,
      overlays: [],
      total_count: 0,
      counts_by_kind: {},
      aspect: "16:9",
      width: 1920,
      height: 1080,
      overlays_digest: "empty",
    });
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it("renders truncatable slot label in Program layout and camera buttons in Single layout with zero axe issues", async () => {
    const { container } = render(
      <ModelsContext.Provider value={models()}>
        <VideoMonitor />
      </ModelsContext.Provider>,
    );

    const monitor = await screen.findByRole("region", {
      name: "Video monitor",
    });
    await waitFor(() => {
      expect(
        monitor.querySelector(".video-monitor-slot-label"),
      ).toHaveTextContent(LONG_SPACED);
    });

    await userEvent.click(
      within(monitor).getByRole("button", { name: "Single" }),
    );
    const slotBtn = monitor.querySelector(
      ".video-monitor-cam-select",
    ) as HTMLElement;
    expect(slotBtn).not.toBeNull();
    expect(slotBtn).toHaveTextContent(LONG_SPACED);
    expect(
      within(monitor).getByRole("button", { name: LONG_UNBROKEN }),
    ).toBeInTheDocument();

    await expectNoA11yViolations(container);
  });
});
