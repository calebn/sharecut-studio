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
  cancelVideoPrepare,
  fetchVideoCameras,
  fetchVideoManifest,
  fetchVideoOverlays,
  fetchVideoStill,
  startVideoPrepare,
  type VideoCamerasSnapshot,
  type VideoManifestResponse,
} from "../api";
import { registerDawCommands } from "../commands/register";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { ProgramBar } from "../stage/edit/ProgramBar";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { programCamera, programView } from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  videoCamera,
  videoCameraMedia,
  videoManifest,
  videoPrepareRow,
  videoStill,
} from "../test/videoMonitorFixtures";
import { showEpisode } from "../test/videoReframeFixtures";
import { VideoMonitor } from "./VideoMonitor";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  cancelVideoPrepare: vi.fn(async () => []),
  fetchVideoPrepare: vi.fn(async () => []),
  startVideoPrepare: vi.fn(async () => []),
  fetchVideoCameras: vi.fn(),
  fetchCameraTimelines: async () => ({ cameras: {}, picture: [] }),
  fetchVideoManifest: vi.fn(),
  drawCaptionPicture: async () => new Blob(["png"]),
  fetchCaptionCues: async () => [
    { start_sec: 0, end_sec: 9, lines: ["Hello there"], margin_v: 0 },
  ],
  fetchVideoOverlays: vi.fn(),
  fetchVideoStill: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-12/episode.sharecut";

function deferredPromise<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function setHostProject() {
  useDawStore.getState().hydrate(PROJECT_PATH, minimalProject());
  useDawStore.setState({ guestMode: null, playheadSec: 4.5, isPlaying: false });
}

function renderMonitor(video = true) {
  return render(
    <ModelsContext.Provider value={models(video)}>
      <VideoMonitor />
    </ModelsContext.Provider>,
  );
}

function clearHostProject() {
  useDawStore.setState({
    project: null,
    projectPath: "",
    guestMode: null,
    playheadSec: 0,
    isPlaying: false,
    programSession: null,
  });
}

beforeEach(() => {
  window.localStorage.clear();
  clearHostProject();
  vi.clearAllMocks();
});

afterEach(() => {
  vi.clearAllMocks();
});

describe("VideoMonitor", () => {
  it("renders nothing and makes zero network requests when video is disabled, on Home, or for review guests", () => {
    setHostProject();
    const off = renderMonitor(false);
    expect(off.container).toBeEmptyDOMElement();
    expect(fetchVideoCameras).not.toHaveBeenCalled();

    useDawStore.setState({ guestMode: "view" });
    const guest = renderMonitor(true);
    expect(guest.container).toBeEmptyDOMElement();
    expect(fetchVideoCameras).not.toHaveBeenCalled();

    clearHostProject();
    const home = renderMonitor(true);
    expect(home.container).toBeEmptyDOMElement();
    expect(fetchVideoCameras).not.toHaveBeenCalled();
  });

  it("renders nothing on audio-only episodes when cameras API returns visible=false", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });

    const { container } = renderMonitor(true);
    await waitFor(() => expect(fetchVideoCameras).toHaveBeenCalledTimes(1));
    expect(fetchVideoManifest).not.toHaveBeenCalled();
    expect(fetchVideoOverlays).not.toHaveBeenCalled();
    expect(container).toBeEmptyDOMElement();
  });

  it("offers a grid for all six cameras and draws every tile", async () => {
    setHostProject();
    const cameras = [1, 2, 3, 4, 5, 6].map((n) =>
      videoCamera({
        camera_id: `cam-${String(n)}`,
        label: `Seat ${String(n)}`,
        media: [
          videoCameraMedia({
            media_id: `media-${String(n)}`,
            quick_fp: `fp-cam-${String(n)}`,
          }),
        ],
      }),
    );
    vi.mocked(fetchVideoCameras).mockResolvedValue({ visible: true, cameras });
    vi.mocked(fetchVideoManifest).mockImplementation(async (_p, fp) =>
      videoManifest({ quick_fp: fp }),
    );
    renderMonitor(true);
    const layouts = await screen.findByRole("group", {
      name: "Monitor layout",
    });
    expect(within(layouts).queryByRole("button", { name: "7-up" })).toBeNull();
    await userEvent.click(
      within(layouts).getByRole("button", { name: "6-up" }),
    );
    const viewport = screen.getByRole("region", {
      name: "Picture",
    });
    expect(viewport).toHaveAttribute("data-layout", "grid_6up");
    for (const { label } of cameras) {
      expect(within(viewport).getByText(label)).toBeInTheDocument();
    }
    expect(
      await within(viewport).findAllByText("Preview quality"),
    ).toHaveLength(6);
  });

  it("renders compositor viewport, aspect/layout selectors, tier pills, lip sync, and passes axe", async () => {
    setHostProject();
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
      "fp-cam-a": videoManifest({ quick_fp: "fp-cam-a" }),
      "fp-cam-b": videoManifest({ quick_fp: "fp-cam-b" }),
    };
    vi.mocked(fetchVideoManifest).mockImplementation(
      async (_p, fp) => manifestMap[fp] ?? videoManifest({ quick_fp: fp }),
    );
    vi.mocked(fetchVideoStill).mockImplementation(async (_path, fp) =>
      videoStill({ asset_key: `stills/${fp}/4500.jpg`, pts_ms: 4500 }),
    );

    const user = userEvent.setup();
    const { container } = renderMonitor(true);

    const monitor = await screen.findByRole("region", {
      name: "Video monitor",
    });
    const viewport = within(monitor).getByRole("region", {
      name: "Picture",
    });
    expect(within(viewport).getByText("Host")).toBeInTheDocument();
    expect(
      await within(viewport).findByText("Preview quality"),
    ).toBeInTheDocument();

    const angleGroup = within(monitor).getByRole("group", {
      name: "Camera angle",
    });
    const guestAngleBtn = within(angleGroup).getByRole("button", {
      name: "Guest",
    });
    await user.click(guestAngleBtn);
    expect(within(viewport).getByText("Guest")).toBeInTheDocument();
    await user.click(within(angleGroup).getByRole("button", { name: "Host" }));

    const aspectGroup = within(monitor).getByRole("group", {
      name: "Monitor aspect ratio",
    });
    await user.click(within(aspectGroup).getByRole("button", { name: "9:16" }));
    expect(viewport).toHaveAttribute("data-aspect", "9:16");

    const layoutGroup = within(monitor).getByRole("group", {
      name: "Monitor layout",
    });
    await user.click(
      within(layoutGroup).getByRole("button", { name: "Split" }),
    );
    expect(viewport).toHaveAttribute("data-layout", "split_2up");
    expect(within(viewport).getByText("Guest")).toBeInTheDocument();

    const syncGroup = within(monitor).getByRole("group", {
      name: "Lip sync",
    });
    await user.click(within(syncGroup).getByRole("button", { name: "+50 ms" }));
    await user.click(within(syncGroup).getByRole("button", { name: "-10 ms" }));
    expect(within(syncGroup).getByRole("status")).toHaveTextContent("+40 ms");

    await user.click(within(syncGroup).getByRole("button", { name: "Reset" }));
    expect(within(syncGroup).getByRole("status")).toHaveTextContent("0 ms");

    await user.click(
      within(monitor).getByRole("button", { name: "Capture frame" }),
    );
    await waitFor(() =>
      expect(fetchVideoStill).toHaveBeenCalledWith(
        PROJECT_PATH,
        "fp-cam-a",
        4.5,
        { signal: expect.any(AbortSignal) },
      ),
    );
    // Names and what is on screen, and nothing of how it is made.
    await waitFor(() =>
      expect(viewport.textContent).toBe("HostFull qualityGuestFull quality"),
    );

    await expectNoA11yViolations(container);
  });

  it("plays the show from the monitor while the Program row, which leads with Play, is hidden", async () => {
    useDawStore
      .getState()
      .hydrate(PROJECT_PATH, minimalProject({ tracks: [sampleTrack()] }));
    useDawStore.setState({ guestMode: null });
    registerDawCommands();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Host" })],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(videoManifest());
    useDawStore.setState({ programSession: emptyProgramSession(PROJECT_PATH) });
    render(
      <ModelsContext.Provider value={models(true)}>
        <ProgramBar withPlay />
        <VideoMonitor />
      </ModelsContext.Provider>,
    );
    const plays = () => screen.queryAllByRole("button", { name: "Play" });
    await screen.findByRole("region", { name: "Video monitor" });
    expect(plays()).toHaveLength(1);
    await userEvent.click(plays()[0]!);
    expect(useDawStore.getState().isPlaying).toBe(true);
    expect(plays()).toEqual([]);
    await userEvent.click(screen.getByRole("button", { name: "Pause" }));
    expect(useDawStore.getState().isPlaying).toBe(false);

    act(() => {
      const project = useDawStore.getState().project!;
      const video = programView({
        cameras: [programCamera("cam-a"), programCamera("cam-b")],
      });
      useDawStore.setState({ project: { ...project, video } });
    });
    const row = screen.getByRole("region", { name: /in Video studio$/ });
    expect(plays()).toEqual([
      within(row).getByRole("button", { name: "Play" }),
    ]);
  });

  it("says what a captured frame is for, once per press", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "" })],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(videoManifest());
    vi.mocked(fetchVideoStill).mockResolvedValue(videoStill());
    const said: string[] = [];
    const stop = useDawStore.subscribe((s, before) => {
      if (s.feedbackToast?.id !== before.feedbackToast?.id && s.feedbackToast) {
        said.push(s.feedbackToast.message);
      }
    });
    renderMonitor(true);
    // A camera without a name is never called by its id.
    expect(await screen.findByText("Camera 1")).toBeInTheDocument();
    const capture = await screen.findByRole("button", {
      name: "Capture frame",
    });
    await userEvent.click(capture);
    await waitFor(() =>
      expect(said).toEqual(["Saved this frame for review links."]),
    );
    vi.mocked(fetchVideoStill).mockRejectedValue(new Error("No frame here."));
    await userEvent.click(capture);
    expect(await screen.findByText("No frame here.")).toBeInTheDocument();
    expect(said).toHaveLength(1);
    stop();
  });

  it("shows an accessible inline error when loading project cameras fails", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockRejectedValue(
      new Error("Cameras temporarily unavailable"),
    );

    renderMonitor(true);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Cameras temporarily unavailable");
  });

  it("renders live <video> in playing mode, falls back cleanly on media error, and passes axe", async () => {
    vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(
      () => undefined,
    );
    setHostProject();
    useDawStore.setState({ playheadSec: 8, isPlaying: true });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Host" })],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(
      videoManifest({
        quick_fp: "fp-cam-a",
        tiers: {
          proxy_540p: [
            {
              index: 0,
              start_sec: 0,
              end_sec: 60,
              sha256: "hc540",
              byte_size: 512_000,
              asset_key: "proxies/fp-cam-a/proxy_540p/0000.mp4",
            },
          ],
        },
      }),
    );

    const { container } = renderMonitor(true);
    const viewport = await screen.findByRole("region", {
      name: "Picture",
    });
    await waitFor(() => expect(viewport.querySelector("video")).not.toBeNull());
    const video = viewport.querySelector("video");
    expect(video).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/proxies/fp-cam-a/proxy_540p/0000.mp4",
    );

    await expectNoA11yViolations(container);

    // Media failure hides broken video surface while preserving slot controls & metadata.
    fireEvent.error(video as HTMLVideoElement);
    expect(viewport.querySelector("video")).toBeNull();
    expect(within(viewport).getByText("Host")).toBeInTheDocument();
    vi.restoreAllMocks();
  });

  it("shows preparation progress, cancels it, and offers to prepare again", async () => {
    const user = userEvent.setup();
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Host" })],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(
      videoManifest({ quick_fp: "fp-cam-a" }),
    );
    const building = videoPrepareRow({ state: "building", total: 12 });
    vi.mocked(startVideoPrepare).mockResolvedValue([building]);
    vi.mocked(cancelVideoPrepare).mockResolvedValue([
      { ...building, state: "cancelled" },
    ]);

    const { container } = renderMonitor(true);
    const bar = await screen.findByRole("progressbar", {
      name: "Preparing video",
    });
    expect(bar).toHaveAttribute("aria-valuenow", "25");
    expect(bar).toHaveAttribute("aria-valuetext", "3 of 12 previews ready");
    expect(screen.getByRole("button", { name: "Capture frame" })).toBeEnabled();
    await expectNoA11yViolations(container);

    await user.click(
      screen.getByRole("button", { name: "Cancel preparing video" }),
    );
    await user.click(
      await screen.findByRole("button", { name: "Prepare video" }),
    );
    expect(startVideoPrepare).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      expect.objectContaining({ retry: true }),
      expect.any(AbortSignal),
    );
    expect(await screen.findByRole("progressbar")).toBeInTheDocument();
  });

  it("hydrates live host overlays from GET /api/video/overlays and supports Reframe jump", async () => {
    const user = userEvent.setup();
    useDawStore.getState().hydrate(
      PROJECT_PATH,
      minimalProject({
        tracks: [
          sampleTrack({
            id: "trk-guest",
            label: "Guest Mic",
            speaker: "Jordan",
          }),
        ],
      }),
    );
    useDawStore.setState({ guestMode: null, playheadSec: 2, isPlaying: false });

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
    vi.mocked(fetchVideoManifest).mockResolvedValue(videoManifest());
    vi.mocked(fetchVideoOverlays).mockResolvedValue({
      visible: true,
      overlays: [
        {
          id: "ov-live-lt",
          kind: "lower_third",
          start_sec: 1,
          end_sec: 5,
          duration_sec: 4,
          ref: "trk-guest",
          z: 0,
        },
      ],
    });

    const onOpenReframe = vi.fn();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoMonitor initialCameraId="cam-b" onOpenReframe={onOpenReframe} />
      </ModelsContext.Provider>,
    );

    const viewport = await screen.findByRole("region", {
      name: "Picture",
    });
    await waitFor(() => {
      expect(viewport).toHaveTextContent("Jordan");
    });

    await user.click(screen.getByRole("button", { name: "Reframe" }));
    expect(onOpenReframe).toHaveBeenCalledWith("cam-b", undefined);

    // Filmstrip inside VideoMonitor resolves authenticated sprite URLs and tracks live playheadSec.
    const strip = screen.getByRole("region", { name: "Guest Cam filmstrip" });
    const tile = strip.querySelector<HTMLElement>(".video-filmstrip-tile");
    expect(tile?.dataset.hasImage).toBe("true");
    expect(tile?.style.getPropertyValue("--filmstrip-sheet-url")).toContain(
      "/api/video/assets/fp-cam-b/sprites/fp-cam-a/0000.jpg",
    );
    const slider = within(strip).getByRole("slider", {
      name: "Scrub Guest Cam filmstrip",
    });
    expect(slider).toHaveValue("2");
    act(() => {
      useDawStore.setState({ playheadSec: 4.4 });
    });
    expect(slider).toHaveValue("4.4");

    await expectNoA11yViolations(container);
  });

  it("applies the camera's saved framing to compositor slot media and omits it when unset", async () => {
    showEpisode(PROJECT_PATH, {
      cameras: [
        programCamera("cam-a", {
          framing: [{ aspect: "16:9", cx: 0.32, cy: 0.68, zoom: 1.6 }],
        }),
        programCamera("cam-b"),
      ],
    });
    const camA = videoCamera({
      camera_id: "cam-a",
      label: "Host",
    });
    const camB = videoCamera({
      camera_id: "cam-b",
      label: "Guest",
      media: [videoCameraMedia({ media_id: "media-b", quick_fp: "fp-cam-b" })],
    });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camA, camB],
    });
    vi.mocked(fetchVideoManifest).mockImplementation(async (_p, fp) =>
      videoManifest({
        quick_fp: fp,
        stills: [
          {
            pts_ms: 4000,
            sha256: `still-${fp}`,
            byte_size: 12_000,
            asset_key: `stills/${fp}/4000.jpg`,
          },
        ],
      }),
    );

    const user = userEvent.setup();
    const { container } = renderMonitor(true);
    const monitor = await screen.findByRole("region", {
      name: "Video monitor",
    });
    const viewport = within(monitor).getByRole("region", {
      name: "Picture",
    });
    await user.click(
      within(
        within(monitor).getByRole("group", { name: "Monitor layout" }),
      ).getByRole("button", { name: "Split" }),
    );

    await waitFor(() => {
      const media = viewport.querySelectorAll<HTMLImageElement>(
        ".video-monitor-media",
      );
      expect(media).toHaveLength(2);
    });

    const slots = viewport.querySelectorAll<HTMLElement>(".video-monitor-slot");
    const hostMedia = slots[0]?.querySelector<HTMLImageElement>(
      ".video-monitor-media",
    );
    const guestMedia = slots[1]?.querySelector<HTMLImageElement>(
      ".video-monitor-media",
    );
    expect(hostMedia).toHaveAttribute("data-framed", "true");
    expect(
      Number.parseFloat(
        hostMedia?.style.getPropertyValue("--slot-media-left") ?? "",
      ),
    ).toBeCloseTo(-53.6962, 2);
    expect(hostMedia?.style.getPropertyValue("--slot-media-top")).toBe(
      "-58.8000%",
    );
    expect(
      Number.parseFloat(
        hostMedia?.style.getPropertyValue("--slot-media-width") ?? "",
      ),
    ).toBeCloseTo(324.0506, 2);
    expect(hostMedia?.style.getPropertyValue("--slot-media-height")).toBe(
      "160.0000%",
    );

    expect(guestMedia).not.toHaveAttribute("data-framed");
    expect(guestMedia).not.toHaveAttribute("style");

    await expectNoA11yViolations(container);
  });

  it("shows status checking message without flashing emptyFallback, recovers via Retry after load error, and disables Refresh while refreshing", async () => {
    setHostProject();
    const initialLoad = deferredPromise<VideoCamerasSnapshot>();
    const retryLoad = deferredPromise<VideoCamerasSnapshot>();
    const refreshLoad = deferredPromise<VideoCamerasSnapshot>();

    vi.mocked(fetchVideoCameras)
      .mockReturnValueOnce(initialLoad.promise)
      .mockReturnValueOnce(retryLoad.promise)
      .mockReturnValueOnce(refreshLoad.promise);
    vi.mocked(fetchVideoManifest).mockResolvedValue(videoManifest());

    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoMonitor emptyFallback={<p>No cameras connected</p>} />
      </ModelsContext.Provider>,
    );

    const loadingStatus = screen.getByRole("status");
    expect(loadingStatus).toHaveTextContent("Checking cameras…");
    expect(screen.queryByText("No cameras connected")).toBeNull();
    expect(
      screen.getByRole("region", { name: "Video monitor" }),
    ).toHaveAttribute("aria-busy", "true");

    await act(async () => {
      initialLoad.reject(new Error("Camera endpoint down"));
    });

    expect(await screen.findByText("Camera endpoint down")).toBeInTheDocument();
    const retryButton = screen.getByRole("button", { name: "Retry" });
    await expectNoA11yViolations(container);

    await user.click(retryButton);
    const busyRetry = screen.getByRole("button", { name: "Retry" });
    expect(busyRetry).toBeDisabled();
    expectTip(busyRetry, "Refreshing cameras.");
    expect(busyRetry).toHaveAttribute("aria-busy", "true");
    expect(
      screen.getByRole("region", { name: "Video monitor" }),
    ).toHaveAttribute("aria-busy", "true");

    await act(async () => {
      retryLoad.resolve({
        visible: true,
        cameras: [videoCamera({ camera_id: "cam-a", label: "Host Cam" })],
      });
    });

    const monitor = await screen.findByRole("region", {
      name: "Video monitor",
    });
    expect(monitor).not.toHaveAttribute("aria-busy");
    expect(within(monitor).getByText("Host Cam")).toBeInTheDocument();

    const refreshBtn = within(monitor).getByRole("button", { name: "Refresh" });
    await user.click(refreshBtn);
    const busyRefresh = within(monitor).getByRole("button", {
      name: "Refresh",
    });
    expect(busyRefresh).toBeDisabled();
    expectTip(busyRefresh, "Refreshing cameras.");
    expect(busyRefresh).toHaveAttribute("aria-busy", "true");
    expect(monitor).toHaveAttribute("aria-busy", "true");

    await act(async () => {
      refreshLoad.resolve({
        visible: true,
        cameras: [
          videoCamera({ camera_id: "cam-a", label: "Host Cam" }),
          videoCamera({ camera_id: "cam-b", label: "Guest Cam" }),
        ],
      });
    });

    await waitFor(() => {
      expect(within(monitor).getByText("Guest Cam")).toBeInTheDocument();
    });
    expect(monitor).not.toHaveAttribute("aria-busy");
    expect(
      within(monitor).getByRole("button", { name: "Refresh" }),
    ).not.toBeDisabled();
    await expectNoA11yViolations(container);
  });

  it("recovers an errored VideoMonitorSlotMedia on the same URL when Refresh completes", async () => {
    setHostProject();
    const stillManifest = videoManifest({
      quick_fp: "fp-cam-a",
      tiers: {},
      sprites: [],
      stills: [
        {
          pts_ms: 4000,
          sha256: "still-fp-cam-a",
          byte_size: 12_000,
          asset_key: "stills/fp-cam-a/4000.jpg",
        },
      ],
    });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Host Cam" })],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(stillManifest);
    vi.mocked(fetchVideoStill).mockResolvedValue(
      videoStill({
        quick_fp: "fp-cam-a",
        pts_ms: 4000,
        asset_key: "stills/fp-cam-a/4000.jpg",
      }),
    );
    vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(
      () => undefined,
    );

    const user = userEvent.setup();
    const { container } = renderMonitor(true);
    const monitor = await screen.findByRole("region", {
      name: "Video monitor",
    });

    await waitFor(() => {
      expect(
        monitor.querySelector<HTMLImageElement>("img.video-monitor-media"),
      ).not.toBeNull();
    });
    const imgInitial = monitor.querySelector<HTMLImageElement>(
      "img.video-monitor-media",
    ) as HTMLImageElement;
    expect(imgInitial).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/stills/fp-cam-a/4000.jpg",
    );

    // Transient error hides the slot image.
    fireEvent.error(imgInitial);
    expect(monitor.querySelector("img.video-monitor-media")).toBeNull();

    // Clicking Refresh advances reloadEpoch and recovers the exact same still URL.
    await user.click(within(monitor).getByRole("button", { name: "Refresh" }));
    await waitFor(() => {
      expect(
        monitor.querySelector<HTMLImageElement>("img.video-monitor-media"),
      ).not.toBeNull();
    });
    const imgAfterRefresh = monitor.querySelector<HTMLImageElement>(
      "img.video-monitor-media",
    ) as HTMLImageElement;
    expect(imgAfterRefresh).not.toBe(imgInitial);
    expect(imgAfterRefresh).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/stills/fp-cam-a/4000.jpg",
    );

    await expectNoA11yViolations(container);
  });

  it("shows the show's captions and hides them with the overlays", async () => {
    URL.createObjectURL = () => "blob:caption";
    URL.revokeObjectURL = () => undefined;
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera()],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(videoManifest());
    vi.mocked(fetchVideoOverlays).mockResolvedValue({
      visible: true,
      overlays: [],
    });
    showEpisode(PROJECT_PATH, {
      captions: { enabled: true, style_id: null, max_lines: 2 },
    });
    const user = userEvent.setup();
    renderMonitor(true);
    await screen.findByRole("img", { name: "Hello there" });
    await user.click(screen.getByRole("button", { name: "Overlays" }));
    expect(screen.queryByRole("img", { name: "Hello there" })).toBeNull();
  });
});
