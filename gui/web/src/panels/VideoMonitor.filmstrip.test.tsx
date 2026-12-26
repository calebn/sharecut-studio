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
  fetchVideoCameras,
  fetchVideoManifest,
  type VideoManifestResponse,
} from "../api";
import { seekTransport } from "../commands/seek";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import * as sessionAuth from "../sessionAuth";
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
  cancelVideoPrepare: async () => [],
  fetchVideoPrepare: async () => [],
  startVideoPrepare: async () => [],
  fetchVideoCameras: vi.fn(),
  fetchCameraTimelines: async () => ({ cameras: {}, picture: [] }),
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
    expect(
      within(guestStrip).getByText("No pictures yet."),
    ).toBeInTheDocument();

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

  it("resolves authenticated sprite URLs, fails closed on unsafe keys or missing quickFp, and tracks live DAW playheadSec", async () => {
    setHostProject(8);
    const tokenSpy = vi
      .spyOn(sessionAuth, "withSessionTokenQuery")
      .mockImplementation((url) => `${url}?token=lan-tok`);

    const camA = videoCamera({ camera_id: "cam-a", label: "Host" });
    const camBadFp = videoCamera({
      camera_id: "cam-nofp",
      label: "NoFP",
      media: [videoCameraMedia({ media_id: "media-bad", quick_fp: "../bad" })],
    });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camA, camBadFp],
    });

    const manifestWithBadKey = videoManifest({
      quick_fp: "fp-cam-a",
      duration_sec: 250,
      sprites: [
        {
          sheet_index: 0,
          sha256: "s0",
          byte_size: 40_000,
          asset_key: "sprites/fp-cam-a/0000.jpg",
        },
        {
          sheet_index: 1,
          sha256: "s1",
          byte_size: 40_000,
          asset_key: "../etc/passwd",
        },
      ],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(manifestWithBadKey);

    const user = userEvent.setup();
    const { container } = renderMonitor(true);

    const strip = await screen.findByRole("region", {
      name: "Host filmstrip",
    });
    const tiles = strip.querySelectorAll<HTMLElement>(".video-filmstrip-tile");
    expect(tiles.length).toBeGreaterThan(10);
    const validTile = tiles[0];
    const invalidSheetTile = Array.from(tiles).find(
      (t) => t.dataset.sheetIndex === "1",
    );
    expect(validTile?.dataset.hasImage).toBe("true");
    expect(
      validTile?.style.getPropertyValue("--filmstrip-sheet-url"),
    ).toContain(
      "/api/video/assets/fp-cam-a/sprites/fp-cam-a/0000.jpg?token=lan-tok",
    );
    expect(invalidSheetTile?.dataset.hasImage).toBe("false");
    expect(
      invalidSheetTile?.style.getPropertyValue("--filmstrip-sheet-url"),
    ).toBe("none");

    // Scrub filmstrip first, then verify external DAW playheadSec updates still sync slider, marker, and readout.
    const slider = within(strip).getByRole("slider", {
      name: "Scrub Host filmstrip",
    });
    const trackEl = strip.querySelector<HTMLElement>(".video-filmstrip-track");
    fireEvent.change(slider, { target: { value: "20" } });
    expect(slider).toHaveValue("20");

    act(() => {
      useDawStore.setState({ playheadSec: 34.6 });
    });
    expect(slider).toHaveValue("34.6");
    expect(trackEl?.style.getPropertyValue("--filmstrip-playhead-left")).toBe(
      "13.8400%",
    );
    expect(slider).toHaveAttribute("aria-valuetext", "00:34.600 of 04:10.000");
    expect(within(strip).getByText(/00:34\.600/)).toBeInTheDocument();

    // Missing/unsafe quickFp fails closed cleanly to data-has-image="false" & none.
    const angleGroup = screen.getByRole("group", { name: "Camera angle" });
    await user.click(within(angleGroup).getByRole("button", { name: "NoFP" }));
    const noFpStrip = await screen.findByRole("region", {
      name: "NoFP filmstrip",
    });
    const noFpTiles = noFpStrip.querySelectorAll<HTMLElement>(
      ".video-filmstrip-tile",
    );
    expect(noFpTiles[0]?.dataset.hasImage).toBe("false");
    expect(noFpTiles[0]?.style.getPropertyValue("--filmstrip-sheet-url")).toBe(
      "none",
    );

    await expectNoA11yViolations(container);
    tokenSpy.mockRestore();
  });
});
