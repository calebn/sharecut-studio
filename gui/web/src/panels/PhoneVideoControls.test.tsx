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
  autoReframeCamera,
  fetchVideoCameras,
  fetchVideoManifest,
  submitDocumentCommand,
} from "../api";
import { registerDawCommands } from "../commands/register";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
} from "../test/fixtures";
import { programCamera, programView } from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  videoCamera,
  videoCameraMedia,
  videoManifest,
} from "../test/videoMonitorFixtures";
import { pictureHost } from "../test/videoReframeFixtures";
import { PhoneVideoControls } from "./PhoneVideoControls";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  autoReframeCamera: vi.fn(),
  cancelVideoPrepare: async () => [],
  fetchVideoPrepare: async () => [],
  startVideoPrepare: async () => [],
  fetchVideoCameras: vi.fn(),
  fetchCameraTimelines: async () => ({
    cameras: {},
    picture: [[0, 60, "cam-a", []]],
  }),
  fetchVideoManifest: vi.fn(),
  submitDocumentCommand: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-12-mobile/episode.sharecut";

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function setHostProject(
  cameras = ["cam-a", "cam-b", "cam-rot"].map((id) => programCamera(id)),
) {
  useDawStore.getState().hydrate(
    PROJECT_PATH,
    minimalProject({
      tracks: [sampleTrack({ id: "track-1", label: "Host" })],
      video: programView({ cameras }),
    }),
  );
  useDawStore.setState({ guestMode: null, isPlaying: false, playheadSec: 4 });
}

function clearHostProject() {
  useDawStore.setState({
    project: null,
    projectPath: "",
    guestMode: null,
    isPlaying: false,
    playheadSec: 0,
    programSession: null,
  });
}

describe("PhoneVideoControls", () => {
  beforeEach(() => {
    window.localStorage.clear();
    clearHostProject();
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(
      () => undefined,
    );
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
          media: [
            videoCameraMedia({
              media_id: "m-b",
              quick_fp: "fp-cam-b",
              synced: true,
            }),
          ],
        }),
      ],
    });
    vi.mocked(fetchVideoManifest).mockImplementation(async (_p, fp) =>
      videoManifest({
        quick_fp: fp,
        tiers: {
          proxy_360p: [
            {
              index: 0,
              start_sec: 0,
              end_sec: 60,
              byte_size: 256_000,
              asset_key: `proxies/${fp}/360p/0000.mp4`,
            },
          ],
        },
      }),
    );
    vi.mocked(submitDocumentCommand).mockImplementation(pictureHost);
  });

  afterEach(() => {
    clearHostProject();
    vi.restoreAllMocks();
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

  it("switches monitor size, picks an angle, saves compact reframe, and passes axe", async () => {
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

    expect(await screen.findByText("Preview quality")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Camera 1 camera/ }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Aspect 4:5" }),
    ).not.toBeInTheDocument();

    await user.click(screen.getByRole("radio", { name: "Full" }));
    expect(
      screen.getByRole("region", { name: "Phone video preview" }),
    ).toHaveAttribute("data-size", "full");

    // One Program camera is nothing to switch, so a tile only picks the picture.
    expect(screen.queryByRole("group", { name: "Switch camera" })).toBeNull();
    expect(screen.queryByRole("button", { name: /^(Wide|Grid)/ })).toBeNull();
    await user.click(
      screen.getByRole("button", { name: "Guest angle camera" }),
    );
    await user.click(screen.getByRole("button", { name: "Aspect 9:16" }));
    await user.click(screen.getByRole("button", { name: "Zoom in" }));
    await user.click(screen.getByRole("button", { name: "Left" }));

    await waitFor(() => {
      expect(submitDocumentCommand).toHaveBeenLastCalledWith(
        PROJECT_PATH,
        "SetCameraFraming",
        {
          camera_id: "cam-b",
          framing: { aspect: "9:16", cx: 0.45, cy: 0.5, zoom: 1.25 },
        },
      );
    });
    expect(
      screen.getByText(
        "Guest angle · 9:16 · Crop at 45% across, 50% down, zoom 1.25x",
      ),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Show all of it" }));
    await waitFor(() =>
      expect(submitDocumentCommand).toHaveBeenLastCalledWith(
        PROJECT_PATH,
        "SetCameraFraming",
        {
          camera_id: "cam-b",
          framing: {
            aspect: "9:16",
            cx: 0.45,
            cy: 0.5,
            zoom: 1.25,
            whole: true,
          },
        },
      ),
    );
    expect(
      screen.getByText("Guest angle · 9:16 · All of the picture shows"),
    ).toBeInTheDocument();
    for (const name of ["Zoom in", "Left", "Auto-frame"]) {
      expectTip(
        screen.getByRole("button", { name }),
        "All of the picture shows. Turn off Show all of it to crop.",
      );
    }

    // For headphones that play late, where the phone does not tell by how much.
    const lipSync = screen.getByRole("group", { name: "Lip sync" });
    await userEvent.click(
      within(lipSync).getByRole("button", { name: "-50 ms" }),
    );
    expect(within(lipSync).getByRole("status")).toHaveTextContent("-50 ms");
    await expectNoA11yViolations(container);
  });

  it("plays the show where no Program row does", async () => {
    setHostProject();
    registerDawCommands();
    render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );
    await userEvent.click(await screen.findByRole("button", { name: "Play" }));
    expect(useDawStore.getState().isPlaying).toBe(true);
    act(() =>
      useDawStore.setState({
        programSession: emptyProgramSession(PROJECT_PATH),
      }),
    );
    // With two synced cameras the Program row has the button.
    expect(screen.queryByRole("button", { name: "Pause" })).toBeNull();
  });

  it("says where to sync a camera, and that it waits only while a sync runs", async () => {
    setHostProject([programCamera("cam-a", { synced: false })]);
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          label: "Ben",
          media: [videoCameraMedia({ synced: false })],
        }),
      ],
    });
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );
    const said = "Not in sync yet. Sync it in Workspace, Cameras.";
    const tile = await screen.findByRole("button", {
      name: "Ben camera, not in sync",
    });
    expect(tile).toHaveAccessibleDescription(said);
    expect(screen.getByText(`Ben: ${said}`)).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Zoom in" }),
    ).toHaveAccessibleDescription(said);
    await expectNoA11yViolations(container);

    act(() =>
      useDawStore.setState({
        videoJob: pipelineJobSnapshot({
          kind: "video_sync",
          project_path: PROJECT_PATH,
        }),
      }),
    );
    expect(tile).toHaveAccessibleName("Ben camera, not in sync");
    expect(tile).toHaveAccessibleDescription("Finding where the cameras fit.");
    act(() => useDawStore.setState({ videoJob: null }));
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
      expect(screen.getByText("Preview quality")).toBeInTheDocument();
    });
  });

  it("renders live 360p <video> preview, unmounts DOM & subscriptions when Off, and renders paused stills", async () => {
    setHostProject();
    const user = userEvent.setup();
    const subscribeSpy = vi.spyOn(useDawStore, "subscribe");
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );

    const preview = await screen.findByRole("region", {
      name: "Phone video preview",
    });
    expect(preview).toHaveAttribute("data-size", "mini");
    await waitFor(() => {
      expect(preview.querySelector("video")).toHaveAttribute(
        "src",
        "/api/video/assets/fp-cam-a/proxies/fp-cam-a/360p/0000.mp4",
      );
    });
    expect(preview.querySelector("video")).toHaveAttribute(
      "data-media-kind",
      "video",
    );

    // Switching monitor size to "Off" unmounts preview DOM and stops manifest calls.
    screen.getByRole("radio", { name: "Mini" }).focus();
    await user.keyboard("{ArrowLeft}");
    expect(screen.getByRole("radio", { name: "Off" })).toHaveFocus();
    expect(preview).toBeInTheDocument();
    await user.keyboard("{Enter}");
    expect(
      screen.queryByRole("region", { name: "Phone video preview" }),
    ).not.toBeInTheDocument();
    const callsWhenOff = vi.mocked(fetchVideoManifest).mock.calls.length;
    await user.click(
      screen.getByRole("button", { name: "Guest angle camera" }),
    );
    expect(vi.mocked(fetchVideoManifest).mock.calls.length).toBe(callsWhenOff);

    // Re-enable Mini with paused stills manifest -> renders <img> still cleanly.
    subscribeSpy.mockClear();
    vi.mocked(fetchVideoManifest).mockResolvedValueOnce(
      videoManifest({
        quick_fp: "fp-cam-b",
        stills: [
          {
            pts_ms: 4000,
            byte_size: 40_000,
            asset_key: "stills/fp-cam-b/4000.jpg",
          },
        ],
      }),
    );
    await user.click(screen.getByRole("radio", { name: "Mini" }));
    const nextPreview = await screen.findByRole("region", {
      name: "Phone video preview",
    });
    await waitFor(() => {
      expect(nextPreview.querySelector("img")).toHaveAttribute(
        "src",
        "/api/video/assets/fp-cam-b/stills/fp-cam-b/4000.jpg",
      );
    });
    expect(nextPreview.querySelector("img")).toHaveAttribute(
      "data-media-kind",
      "still",
    );
    expect(within(nextPreview).getByText("Guest angle")).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });

  it("shows Preview unavailable fallback when manifest fails while keeping controls usable", async () => {
    setHostProject();
    vi.mocked(fetchVideoManifest).mockRejectedValueOnce(
      new Error("Manifest fetch failed"),
    );

    render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );

    const preview = await screen.findByRole("region", {
      name: "Phone video preview",
    });
    await waitFor(() => {
      expect(
        within(preview).getByText("Preview unavailable"),
      ).toBeInTheDocument();
    });
    expect(preview.querySelector("video")).toBeNull();
    expect(preview.querySelector("img")).toBeNull();
  });

  it("renders live crop-box geometry across aspects/rotation and shows autoReframeCamera face/fallback + split status", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          label: "Host cam",
          media: [
            videoCameraMedia({
              width: 1920,
              height: 1080,
              synced: true,
            }),
          ],
        }),
        videoCamera({
          camera_id: "cam-rot",
          label: "Phone cam",
          media: [
            videoCameraMedia({
              media_id: "m-rot",
              quick_fp: "fp-cam-rot",
              width: 1920,
              height: 1080,
              rotation: 90,
              synced: true,
            }),
          ],
        }),
      ],
    });
    vi.mocked(autoReframeCamera)
      .mockResolvedValueOnce({
        camera_id: "cam-a",
        aspect: "9:16",
        cx: 0.4,
        cy: 0.45,
        zoom: 1.25,
        source: "yunet",
        pixel_crop: { x: 200, y: 100, width: 608, height: 1080 },
        sampled_frames: 5,
        face_frames: 4,
        face_count_median: 2,
        split_recommended: true,
        outlier_count: 0,
        confidence: 0.88,
      })
      .mockResolvedValueOnce({
        camera_id: "cam-rot",
        aspect: "16:9",
        cx: 0.5,
        cy: 0.5,
        zoom: 1,
        source: "fallback",
        pixel_crop: { x: 0, y: 656, width: 1080, height: 608 },
        sampled_frames: 4,
        face_frames: 0,
        face_count_median: 0,
        split_recommended: false,
        outlier_count: 0,
        confidence: 0,
      });

    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );

    const preview = await screen.findByRole("region", {
      name: "Phone video preview",
    });
    await user.click(screen.getByRole("button", { name: "Host cam camera" }));
    const stage = preview.querySelector(
      ".phone-video-preview-stage",
    ) as HTMLElement | null;
    expect(stage).not.toBeNull();
    expect(stage?.style.getPropertyValue("--phone-source-aspect")).toBe(
      String(1920 / 1080),
    );
    const cropBox = stage?.querySelector(
      ".phone-video-crop-box",
    ) as HTMLElement | null;
    expect(cropBox).not.toBeNull();
    expect(cropBox?.style.getPropertyValue("--phone-crop-width")).toBe(
      "100.00%",
    );
    expect(cropBox?.style.getPropertyValue("--phone-crop-height")).toBe(
      "100.00%",
    );

    await user.click(screen.getByRole("button", { name: "Aspect 9:16" }));
    expect(preview).toHaveAttribute("data-aspect", "9:16");
    expect(cropBox?.style.getPropertyValue("--phone-crop-width")).toBe(
      "31.60%",
    );
    expect(cropBox?.style.getPropertyValue("--phone-crop-height")).toBe(
      "100.00%",
    );

    await user.click(screen.getByRole("button", { name: "Auto-frame" }));
    await waitFor(() => {
      expect(autoReframeCamera).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          cameraId: "cam-a",
          aspect: "9:16",
        }),
      );
    });
    expect(
      screen.getByText(/Found a face in 4 of 5 frames. Split view suggested./),
    ).toBeInTheDocument();
    expect(cropBox).toHaveAttribute("data-auto-framed", "true");
    expect(cropBox?.style.getPropertyValue("--phone-crop-left")).toBe("27.30%");
    expect(cropBox?.style.getPropertyValue("--phone-crop-top")).toBe("5.00%");
    expect(cropBox?.style.getPropertyValue("--phone-crop-width")).toBe(
      "25.30%",
    );
    expect(cropBox?.style.getPropertyValue("--phone-crop-height")).toBe(
      "80.00%",
    );

    await user.click(screen.getByRole("button", { name: "Right" }));
    expect(screen.queryByText(/Split view suggested/)).not.toBeInTheDocument();
    expect(cropBox).not.toHaveAttribute("data-auto-framed");

    // Rotated 90deg vertical camera (effective 9:16 source) cropped to 16:9 updates height ratio.
    await user.click(screen.getByRole("button", { name: "Phone cam camera" }));
    expect(preview).toHaveAttribute("data-aspect", "9:16");
    await user.click(screen.getByRole("button", { name: "Aspect 16:9" }));
    await user.click(screen.getByRole("button", { name: "Auto-frame" }));
    await waitFor(() => {
      expect(
        screen.getByText(/Found no clear face, so the crop stays as it is\./),
      ).toBeInTheDocument();
    });
    expect(stage?.style.getPropertyValue("--phone-source-aspect")).toBe(
      String(1080 / 1920),
    );
    expect(cropBox?.style.getPropertyValue("--phone-crop-width")).toBe(
      "100.00%",
    );
    expect(cropBox?.style.getPropertyValue("--phone-crop-height")).toBe(
      "31.60%",
    );

    await expectNoA11yViolations(container);
  });

  it("initializes crop-box preview directly from the camera's saved framing", async () => {
    setHostProject([
      programCamera("cam-saved", {
        framing: [{ aspect: "9:16", cx: 0.4, cy: 0.45, zoom: 1.25 }],
      }),
    ]);
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-saved",
          label: "Saved cam",
          media: [
            videoCameraMedia({
              width: 1920,
              height: 1080,
              synced: true,
            }),
          ],
        }),
      ],
    });

    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );

    const preview = await screen.findByRole("region", {
      name: "Phone video preview",
    });
    await userEvent.click(screen.getByRole("button", { name: "Aspect 9:16" }));
    expect(preview).toHaveAttribute("data-aspect", "9:16");
    const cropBox = preview.querySelector(
      ".phone-video-crop-box",
    ) as HTMLElement | null;
    expect(cropBox?.style.getPropertyValue("--phone-crop-left")).toBe("27.30%");
    expect(cropBox?.style.getPropertyValue("--phone-crop-top")).toBe("5.00%");
    expect(cropBox?.style.getPropertyValue("--phone-crop-width")).toBe(
      "25.30%",
    );
    expect(cropBox?.style.getPropertyValue("--phone-crop-height")).toBe(
      "80.00%",
    );
    expect(
      screen.getByText(/ · 9:16 · Crop at 40% across, 45% down, zoom 1\.25x$/),
    ).toBeInTheDocument();

    await expectNoA11yViolations(container);
  });

  it("announces Checking cameras with role=status and recovers errored preview media on Refresh cameras", async () => {
    setHostProject();
    let resolveInitial!: (value: {
      visible: boolean;
      cameras: ReturnType<typeof videoCamera>[];
    }) => void;
    const initialLoad = new Promise<{
      visible: boolean;
      cameras: ReturnType<typeof videoCamera>[];
    }>((res) => {
      resolveInitial = res;
    });
    vi.mocked(fetchVideoCameras)
      .mockReturnValueOnce(initialLoad)
      .mockResolvedValue({
        visible: true,
        cameras: [
          videoCamera({
            camera_id: "cam-a",
            label: "Host Cam",
            media: [videoCameraMedia({ synced: true })],
          }),
        ],
      });

    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls emptyFallback={<p>No phone cameras</p>} />
      </ModelsContext.Provider>,
    );

    const checking = screen.getByRole("status");
    expect(checking).toHaveTextContent("Checking cameras…");

    resolveInitial({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          label: "Host Cam",
          media: [videoCameraMedia({ synced: true })],
        }),
      ],
    });

    const preview = await screen.findByRole("region", {
      name: "Phone video preview",
    });
    await waitFor(() => {
      expect(preview.querySelector(".video-monitor-media")).not.toBeNull();
    });
    const mediaBefore = preview.querySelector(
      ".video-monitor-media",
    ) as HTMLElement;
    const expectedSrc = mediaBefore.getAttribute("src");
    fireEvent.error(mediaBefore);
    expect(preview.querySelector(".video-monitor-media")).toBeNull();

    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Refresh cameras" }));
    await waitFor(() => {
      expect(preview.querySelector(".video-monitor-media")).not.toBeNull();
    });
    const mediaAfter = preview.querySelector(
      ".video-monitor-media",
    ) as HTMLElement;
    expect(mediaAfter).not.toBe(mediaBefore);
    expect(mediaAfter.getAttribute("src")).toBe(expectedSrc);

    await expectNoA11yViolations(container);
  });

  it("names what the preview has on screen, with a still from elsewhere saved", async () => {
    setHostProject();
    const fetchManifest = vi.mocked(fetchVideoManifest);
    const plain = fetchManifest.getMockImplementation();
    fetchManifest.mockImplementation(async (path, fp, signal) => ({
      ...(await plain!(path, fp, signal)),
      stills: [
        {
          pts_ms: 9000,
          byte_size: 1,
          asset_key: `stills/${fp}/9000.jpg`,
        },
      ],
    }));
    render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );
    await userEvent.click(await screen.findByRole("radio", { name: "Mini" }));
    const preview = await screen.findByRole("region", {
      name: "Phone video preview",
    });
    await waitFor(() => expect(preview.querySelector("video")).not.toBeNull());
    expect(screen.getByText("Preview quality")).toBeInTheDocument();

    act(() => useDawStore.setState({ playheadSec: 9 }));
    expect(preview.querySelector("img")).not.toBeNull();
    expect(screen.getByText("Full quality")).toBeInTheDocument();
  });

  it("renders long and unbroken camera labels cleanly across angle tiles, preview pill, and status", async () => {
    const longSpaced =
      "Main Host 4K Overhead Sony FX30 Wide Angle Camera (Channel 1)";
    const longUnbroken =
      "GuestCamera_Unbroken48CharacterChannelFilename01Label";
    setHostProject([
      programCamera("cam-a", { label: longSpaced }),
      programCamera("cam-b", { label: longUnbroken }),
    ]);
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          label: longSpaced,
          media: [videoCameraMedia({ quick_fp: "fp-a", synced: true })],
        }),
        videoCamera({
          camera_id: "cam-b",
          label: longUnbroken,
          media: [videoCameraMedia({ quick_fp: "fp-b", synced: true })],
        }),
      ],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(
      videoManifest({ quick_fp: "fp-a" }),
    );

    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <PhoneVideoControls />
      </ModelsContext.Provider>,
    );

    const tileA = await screen.findByRole("button", { name: /Main Host 4K/ });
    const tileB = screen.getByRole("button", {
      name: /GuestCamera_Unbroken48Character/,
    });
    expect(tileA).toHaveTextContent(longSpaced);
    expect(tileB).toHaveTextContent(longUnbroken);

    await userEvent.click(await screen.findByRole("radio", { name: "Mini" }));
    const preview = await screen.findByRole("region", {
      name: "Phone video preview",
    });
    expect(within(preview).getByText(longSpaced)).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });
});
