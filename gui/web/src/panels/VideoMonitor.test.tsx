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
  buildVideoProxies,
  fetchVideoCameras,
  fetchVideoManifest,
  fetchVideoOverlays,
  fetchVideoStill,
  type VideoCamerasSnapshot,
  type VideoManifestResponse,
  type VideoProxyBuildResponse,
} from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  videoCamera,
  videoCameraMedia,
  videoManifest,
  videoProxyBuild,
  videoStill,
} from "../test/videoMonitorFixtures";
import { VideoMonitor } from "./VideoMonitor";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  buildVideoProxies: vi.fn(),
  fetchVideoCameras: vi.fn(),
  fetchVideoManifest: vi.fn(),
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

  it("renders compositor viewport, aspect/layout selectors, tier pills, lip-sync calibration, and passes axe", async () => {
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
    vi.mocked(fetchVideoStill).mockResolvedValue(videoStill());

    const user = userEvent.setup();
    const { container } = renderMonitor(true);

    const monitor = await screen.findByRole("region", {
      name: "Video monitor",
    });
    const viewport = within(monitor).getByRole("region", {
      name: "Compositor viewport",
    });
    expect(within(viewport).getByText("Host")).toBeInTheDocument();
    expect(within(viewport).getByText("Still frame")).toBeInTheDocument();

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
      name: "Lip-sync calibration",
    });
    await user.click(within(syncGroup).getByRole("button", { name: "+10 ms" }));
    await user.click(within(syncGroup).getByRole("button", { name: "+5 ms" }));
    expect(within(syncGroup).getByRole("status")).toHaveTextContent("+15 ms");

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
        expect.any(AbortSignal),
      ),
    );
    expect(
      within(viewport).getByText("stills/fp-cam-a/12500.jpg (12500 ms)"),
    ).toBeInTheDocument();

    await expectNoA11yViolations(container);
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
      name: "Compositor viewport",
    });
    const video = viewport.querySelector("video");
    expect(video).not.toBeNull();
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

  it("builds proxies from monitor footer, refreshes playback manifest, and handles errors", async () => {
    const user = userEvent.setup();
    setHostProject();
    useDawStore.setState({ playheadSec: 8, isPlaying: true });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Host" })],
    });
    vi.mocked(fetchVideoManifest)
      .mockResolvedValueOnce(
        videoManifest({ quick_fp: "fp-cam-a", tiers: {}, sprites: [] }),
      )
      .mockResolvedValueOnce(videoManifest({ quick_fp: "fp-cam-a" }));

    let resolveBuild!: (value: VideoProxyBuildResponse) => void;
    vi.mocked(buildVideoProxies).mockReturnValue(
      new Promise<VideoProxyBuildResponse>((resolve) => {
        resolveBuild = resolve;
      }),
    );

    const { container } = renderMonitor(true);
    const buildButton = await screen.findByRole("button", {
      name: "Build proxies",
    });
    const viewport = screen.getByRole("region", {
      name: "Compositor viewport",
    });
    expect(viewport.querySelector("video")).toBeNull();

    await user.click(buildButton);
    const busyButton = screen.getByRole("button", {
      name: "Building proxies…",
    });
    expect(busyButton).toBeDisabled();
    expect(busyButton).toHaveAttribute("aria-busy", "true");
    const captureButton = screen.getByRole("button", {
      name: "Capture frame",
    });
    expect(captureButton).toBeDisabled();
    expect(captureButton).toHaveAttribute("title", "Building video proxies…");

    resolveBuild(videoProxyBuild());

    const status = await screen.findByText(
      "Proxies ready: 2 built, 1 cached (2 segments, 1 sprite).",
    );
    expect(status).toHaveAttribute("role", "status");
    expect(status.textContent).not.toContain("/episodes/");
    expect(status.textContent).not.toContain("proxies/");

    await waitFor(() => {
      expect(viewport.querySelector("video")).not.toBeNull();
    });
    await expectNoA11yViolations(container);

    // Subsequent build error surfaces InlineError without dropping camera controls.
    vi.mocked(buildVideoProxies).mockRejectedValueOnce(new Error("Disk full"));
    await user.click(screen.getByRole("button", { name: "Build proxies" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Disk full");
    expect(screen.getByText("Host")).toBeInTheDocument();
  });

  it("disables Build proxies when the active camera has no video media", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-empty", media: [] })],
    });

    renderMonitor(true);
    const buildButton = await screen.findByRole("button", {
      name: "Build proxies",
    });
    expect(buildButton).toBeDisabled();
    expect(buildButton).toHaveAttribute(
      "title",
      "Select a camera with video media first.",
    );
  });

  it("summarizes failed and cancelled cloud-redirected proxy builds honestly", async () => {
    const user = userEvent.setup();
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Host" })],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(
      videoManifest({ quick_fp: "fp-cam-a" }),
    );
    vi.mocked(buildVideoProxies)
      .mockResolvedValueOnce(
        videoProxyBuild({
          outcomes: [],
          built: 0,
          cached: 0,
          failed: 2,
          cancelled: false,
          redirected_for_cloud_sync: false,
        }),
      )
      .mockResolvedValueOnce(
        videoProxyBuild({
          built: 1,
          cached: 0,
          failed: 0,
          cancelled: true,
          redirected_for_cloud_sync: true,
        }),
      );

    renderMonitor(true);
    await user.click(
      await screen.findByRole("button", { name: "Build proxies" }),
    );
    expect(
      await screen.findByText("Couldn't build proxies (2 items failed)."),
    ).toHaveAttribute("role", "status");

    await user.click(screen.getByRole("button", { name: "Build proxies" }));
    expect(
      await screen.findByText(
        "Proxy build cancelled: 1 built, 0 cached (2 segments, 1 sprite). Stored in local cache away from cloud sync.",
      ),
    ).toHaveAttribute("role", "status");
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
      name: "Compositor viewport",
    });
    await waitFor(() => {
      expect(viewport).toHaveTextContent("Jordan");
    });

    await user.click(screen.getByRole("button", { name: "Reframe" }));
    expect(onOpenReframe).toHaveBeenCalledWith("cam-b");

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

  it("applies persisted camera framing_default to compositor slot media and omits it when unset", async () => {
    setHostProject();
    const camA = videoCamera({
      camera_id: "cam-a",
      label: "Host",
      framing_default: { aspect: "16:9", cx: 0.32, cy: 0.68, zoom: 1.6 },
    });
    const camB = videoCamera({
      camera_id: "cam-b",
      label: "Guest",
      framing_default: null,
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
      name: "Compositor viewport",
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
    expect(busyRetry).toHaveAttribute("title", "Refreshing cameras.");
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
    expect(busyRefresh).toHaveAttribute("title", "Refreshing cameras.");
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

  it("recovers an errored VideoMonitorSlotMedia on the same URL when Refresh or Build proxies completes", async () => {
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
    vi.mocked(buildVideoProxies).mockResolvedValue(videoProxyBuild());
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

    // Fail again, then click Build proxies -> reloadEpoch advances again and recovers the slot.
    fireEvent.error(imgAfterRefresh);
    expect(monitor.querySelector("img.video-monitor-media")).toBeNull();
    await user.click(
      within(monitor).getByRole("button", { name: "Build proxies" }),
    );
    await waitFor(() => {
      expect(
        monitor.querySelector<HTMLImageElement>("img.video-monitor-media"),
      ).not.toBeNull();
    });
    const imgAfterProxyBuild = monitor.querySelector<HTMLImageElement>(
      "img.video-monitor-media",
    ) as HTMLImageElement;
    expect(imgAfterProxyBuild).not.toBe(imgAfterRefresh);
    expect(imgAfterProxyBuild).toHaveAttribute(
      "src",
      "/api/video/assets/fp-cam-a/stills/fp-cam-a/4000.jpg",
    );
    await expectNoA11yViolations(container);
  });
});
