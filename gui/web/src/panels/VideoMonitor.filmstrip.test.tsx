import {
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchVideoCameras,
  fetchVideoManifest,
  type VideoManifestResponse,
} from "../api";
import { seekTransport } from "../commands/seek";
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
import { VideoMonitor } from "./VideoMonitor";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoCameras: vi.fn(),
  fetchVideoManifest: vi.fn(),
}));

vi.mock("../commands/seek", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../commands/seek")>()),
  seekTransport: vi.fn().mockResolvedValue({ status: "ok" }),
}));

const PROJECT_PATH = "/episodes/ep-12/episode.sharecut";

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function setHostProject(playheadSec = 4.5) {
  useDawStore.getState().hydrate(PROJECT_PATH, minimalProject());
  useDawStore.setState({ guestMode: null, playheadSec, isPlaying: false });
}

function clearHostProject() {
  useDawStore.setState({
    project: null,
    projectPath: "",
    guestMode: null,
    playheadSec: 0,
    isPlaying: false,
  });
}

function renderMonitor(video = true) {
  return render(
    <ModelsContext.Provider value={models(video)}>
      <VideoMonitor />
    </ModelsContext.Provider>,
  );
}

beforeEach(() => {
  window.localStorage.clear();
  clearHostProject();
  vi.clearAllMocks();
});

afterEach(() => {
  vi.clearAllMocks();
});

describe("VideoMonitor filmstrip integration", () => {
  it("stays gated off when PODCAST_VIDEO is false or in guest mode", () => {
    setHostProject();
    const disabled = renderMonitor(false);
    expect(disabled.container).toBeEmptyDOMElement();
    expect(fetchVideoCameras).not.toHaveBeenCalled();

    useDawStore.setState({ guestMode: "view" });
    const guest = renderMonitor(true);
    expect(guest.container).toBeEmptyDOMElement();
    expect(fetchVideoCameras).not.toHaveBeenCalled();
  });

  it("wires active camera sprites into VideoFilmstripBar, switches camera manifests, and seeks via seekTransport", async () => {
    setHostProject(6);
    const camA = videoCamera({ camera_id: "cam-a", label: "Host" });
    const camB = videoCamera({
      camera_id: "cam-b",
      label: "Guest",
      media: [videoCameraMedia({ media_id: "media-b", quick_fp: "fp-cam-b" })],
    });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camA, camB],
    });

    const manifestMap: Record<string, VideoManifestResponse> = {
      "fp-cam-a": videoManifest({
        quick_fp: "fp-cam-a",
        duration_sec: 120,
      }),
      "fp-cam-b": videoManifest({
        quick_fp: "fp-cam-b",
        duration_sec: 60,
        sprites: [],
      }),
    };
    vi.mocked(fetchVideoManifest).mockImplementation(
      async (_p, fp) => manifestMap[fp] ?? videoManifest({ quick_fp: fp }),
    );

    const user = userEvent.setup();
    const { container } = renderMonitor(true);

    const strip = await screen.findByRole("region", {
      name: "Host filmstrip",
    });
    const slider = within(strip).getByRole("slider", {
      name: "Scrub Host filmstrip",
    });
    expect(slider).toHaveAttribute("max", "120");
    expect(slider).toHaveValue("6");

    fireEvent.change(slider, { target: { value: "7" } });
    await waitFor(() =>
      expect(seekTransport).toHaveBeenLastCalledWith(7, null),
    );

    const angleGroup = screen.getByRole("group", { name: "Camera angle" });
    await user.click(within(angleGroup).getByRole("button", { name: "Guest" }));

    const guestStrip = await screen.findByRole("region", {
      name: "Guest filmstrip",
    });
    const guestSlider = within(guestStrip).getByRole("slider", {
      name: "Scrub Guest filmstrip",
    });
    expect(guestSlider).toHaveAttribute("max", "60");
    expect(within(guestStrip).getByText("Sprites pending")).toBeInTheDocument();

    fireEvent.change(guestSlider, { target: { value: "60" } });
    await waitFor(() =>
      expect(seekTransport).toHaveBeenLastCalledWith(60, null),
    );

    // Switching back to Host remounts fresh bar seeded with current playhead
    useDawStore.setState({ playheadSec: 6 });
    await user.click(within(angleGroup).getByRole("button", { name: "Host" }));
    const returnedStrip = await screen.findByRole("region", {
      name: "Host filmstrip",
    });
    expect(
      within(returnedStrip).getByRole("slider", {
        name: "Scrub Host filmstrip",
      }),
    ).toHaveValue("6");

    await expectNoA11yViolations(container);
  });
});
