import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  buildVideoProxies,
  fetchVideoCameras,
  fetchVideoManifest,
  fetchVideoStill,
  type VideoCamerasSnapshot,
  type VideoManifestResponse,
  type VideoProxyBuildResponse,
} from "../api";
import {
  videoCamera,
  videoCameraMedia,
  videoManifest,
  videoProxyBuild,
  videoStill,
} from "../test/videoMonitorFixtures";
import { useVideoMonitor } from "./useVideoMonitor";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    buildVideoProxies: vi.fn(),
    fetchVideoCameras: vi.fn(),
    fetchVideoManifest: vi.fn(),
    fetchVideoStill: vi.fn(),
  };
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(() => {
  vi.clearAllMocks();
});

describe("useVideoMonitor", () => {
  it("issues zero network calls when disabled or missing projectPath", () => {
    const { result } = renderHook(() =>
      useVideoMonitor({
        enabled: false,
        projectPath: "/episodes/ep1.sharecut",
      }),
    );
    expect(result.current.visible).toBe(false);
    expect(result.current.cameras).toEqual([]);
    expect(fetchVideoCameras).not.toHaveBeenCalled();

    const { result: blank } = renderHook(() =>
      useVideoMonitor({ enabled: true, projectPath: "   " }),
    );
    expect(blank.current.visible).toBe(false);
    expect(fetchVideoCameras).not.toHaveBeenCalled();
  });

  it("stays silent on manifests when cameras response is visible=false (audio-only)", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });

    const { result } = renderHook(() =>
      useVideoMonitor({
        enabled: true,
        projectPath: "/episodes/audio.sharecut",
      }),
    );

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.visible).toBe(false);
    expect(result.current.cameras).toEqual([]);
    expect(fetchVideoManifest).not.toHaveBeenCalled();
  });

  it("loads cameras + manifests and picks full_res_still while paused and proxy_540p while playing", async () => {
    const cam = videoCamera();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [cam],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(videoManifest());

    const { result, rerender } = renderHook(
      ({ mode }: { mode: "paused" | "playing" | "scrubbing" }) =>
        useVideoMonitor({
          enabled: true,
          projectPath: "/episodes/video.sharecut",
          mode,
          playheadSec: 12.5,
        }),
      { initialProps: { mode: "paused" } },
    );

    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.cameras).toHaveLength(1);
    expect(result.current.cameras[0]!.tierDecision.tier).toBe("full_res_still");

    rerender({ mode: "playing" });
    expect(result.current.cameras[0]!.tierDecision.tier).toBe("proxy_540p");

    rerender({ mode: "scrubbing" });
    expect(result.current.cameras[0]!.tierDecision.tier).toBe("sprite_scrub");
  });

  it("never picks 1080p local proxy when isTunnelOrShare is true", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera()],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(
      videoManifest({
        tiers: {
          "1080p_local": [
            {
              index: 0,
              start_sec: 0,
              end_sec: 60,
              sha256: "hd",
              byte_size: 1000,
              asset_key: "proxies/fp-cam-a/1080p/0000.mp4",
            },
          ],
          "540p": [
            {
              index: 0,
              start_sec: 0,
              end_sec: 60,
              sha256: "mid",
              byte_size: 500,
              asset_key: "proxies/fp-cam-a/540p/0000.mp4",
            },
          ],
          "360p": [
            {
              index: 0,
              start_sec: 0,
              end_sec: 60,
              sha256: "low",
              byte_size: 250,
              asset_key: "proxies/fp-cam-a/360p/0000.mp4",
            },
          ],
        },
      }),
    );

    const { result } = renderHook(() =>
      useVideoMonitor({
        enabled: true,
        projectPath: "/episodes/video.sharecut",
        mode: "playing",
        hostLocal1080pOptIn: true,
        isTunnelOrShare: true,
      }),
    );

    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.cameras[0]!.tierDecision.tier).toBe("proxy_360p");
    expect(result.current.cameras[0]!.tierDecision.localOnlyAllowed).toBe(
      false,
    );
  });

  it("isolates state and errors across projectPath switches and drops stale loads", async () => {
    const loadA = deferred<VideoCamerasSnapshot>();
    const loadB = deferred<VideoCamerasSnapshot>();
    const camB = videoCamera({
      camera_id: "cam-b",
      label: "Guest camera",
      media: [videoCameraMedia({ quick_fp: "fp-b" })],
    });

    vi.mocked(fetchVideoCameras).mockImplementation((projectPath) =>
      projectPath === "/ep-a" ? loadA.promise : loadB.promise,
    );
    vi.mocked(fetchVideoManifest).mockResolvedValue(
      videoManifest({ quick_fp: "fp-b" }),
    );

    const { result, rerender } = renderHook(
      ({ path }: { path: string }) =>
        useVideoMonitor({ enabled: true, projectPath: path }),
      { initialProps: { path: "/ep-a" } },
    );

    rerender({ path: "/ep-b" });

    await act(async () => {
      loadB.resolve({ visible: true, cameras: [camB] });
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.cameras[0]!.camera.camera_id).toBe("cam-b");

    await act(async () => {
      loadA.reject(new Error("stale failure"));
      await Promise.resolve();
    });
    expect(result.current.error).toBeNull();
    expect(result.current.cameras[0]!.camera.camera_id).toBe("cam-b");
  });

  it("clamps lip-sync offset to [-150, +150] ms, updates targetVideoSec, and resets cleanly", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera()],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(videoManifest());

    const { result } = renderHook(() =>
      useVideoMonitor({
        enabled: true,
        projectPath: "/episodes/sync.sharecut",
        playheadSec: 10,
      }),
    );

    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.lipOffsetMs).toBe(0);
    expect(result.current.targetVideoSec).toBe(10);

    act(() => result.current.nudgeLipOffset(200));
    expect(result.current.lipOffsetMs).toBe(150);
    expect(result.current.targetVideoSec).toBe(10.15);

    act(() => result.current.nudgeLipOffset(-500));
    expect(result.current.lipOffsetMs).toBe(-150);
    expect(result.current.targetVideoSec).toBe(9.85);

    act(() => result.current.resetLipOffset());
    expect(result.current.lipOffsetMs).toBe(0);
  });

  it("computes multi-camera frame plans and captures stills on demand", async () => {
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
    const captured = videoStill({ quick_fp: "fp-cam-a", pts_ms: 5000 });
    vi.mocked(fetchVideoStill).mockResolvedValue(captured);

    const { result } = renderHook(() =>
      useVideoMonitor({
        enabled: true,
        projectPath: "/episodes/multi.sharecut",
        playheadSec: 5,
      }),
    );

    await waitFor(() => expect(result.current.visible).toBe(true));

    act(() => {
      result.current.setAspectRatio("9:16");
      result.current.setLayout("split_2up");
    });

    expect(result.current.aspectRatio).toBe("9:16");
    expect(result.current.layout).toBe("split_2up");
    expect(result.current.framePlan.slots).toHaveLength(2);
    expect(result.current.framePlan.canvasHeight).toBeGreaterThan(
      result.current.framePlan.canvasWidth,
    );

    await act(async () => {
      await result.current.captureStill();
    });
    expect(fetchVideoStill).toHaveBeenCalledWith(
      "/episodes/multi.sharecut",
      "fp-cam-a",
      5,
      expect.any(AbortSignal),
    );
    expect(result.current.cameras[0]!.still).toEqual(captured);
  });

  it("aborts in-flight still capture and resets busy across projectPath switches", async () => {
    const camA = videoCamera({ camera_id: "cam-a", label: "Host" });
    const camB = videoCamera({
      camera_id: "cam-b",
      label: "Guest",
      media: [videoCameraMedia({ media_id: "media-b", quick_fp: "fp-cam-b" })],
    });
    vi.mocked(fetchVideoCameras).mockImplementation(async (p) => ({
      visible: true,
      cameras: [p === "/ep-a" ? camA : camB],
    }));
    vi.mocked(fetchVideoManifest).mockImplementation(async (_p, fp) =>
      videoManifest({ quick_fp: fp }),
    );
    const pendingStill = deferred<ReturnType<typeof videoStill>>();
    let capturedSignal: AbortSignal | undefined;
    vi.mocked(fetchVideoStill).mockImplementation((_p, _fp, _sec, signal) => {
      capturedSignal = signal;
      return pendingStill.promise;
    });

    const { result, rerender } = renderHook(
      ({ path }: { path: string }) =>
        useVideoMonitor({
          enabled: true,
          projectPath: path,
          getPlayheadSec: () => 8.25,
        }),
      { initialProps: { path: "/ep-a" } },
    );

    await waitFor(() => expect(result.current.visible).toBe(true));
    act(() => {
      void result.current.captureStill();
    });
    expect(result.current.busy).toBe(true);
    expect(fetchVideoStill).toHaveBeenCalledWith(
      "/ep-a",
      "fp-cam-a",
      8.25,
      expect.any(AbortSignal),
    );

    rerender({ path: "/ep-b" });
    expect(capturedSignal?.aborted).toBe(true);
    expect(result.current.busy).toBe(false);

    await act(async () => {
      pendingStill.reject(new DOMException("Aborted", "AbortError"));
      await Promise.resolve();
    });
    expect(result.current.error).toBeNull();
  });

  it("ignores non-finite lip-sync deltas and keeps error scoped on load failure", async () => {
    vi.mocked(fetchVideoCameras).mockRejectedValue(new Error("Host busy"));
    const { result, rerender } = renderHook(
      ({ path }: { path: string }) =>
        useVideoMonitor({ enabled: true, projectPath: path }),
      { initialProps: { path: "/ep-err" } },
    );

    await waitFor(() => expect(result.current.error).toBe("Host busy"));
    act(() => result.current.nudgeLipOffset(Number.NaN));
    expect(result.current.lipOffsetMs).toBe(0);

    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });
    rerender({ path: "/ep-clean" });
    expect(result.current.error).toBeNull();
    await waitFor(() => expect(result.current.loading).toBe(false));
  });

  it("builds proxies at playhead, prevents overlap, and refreshes camera manifest", async () => {
    const emptyManifest = videoManifest({
      quick_fp: "fp-cam-a",
      tiers: {},
      sprites: [],
    });
    const builtManifest = videoManifest({
      quick_fp: "fp-cam-a",
      manifest_version: "v2",
    });
    const pendingBuild = deferred<VideoProxyBuildResponse>();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a" })],
    });
    vi.mocked(fetchVideoManifest)
      .mockResolvedValueOnce(emptyManifest)
      .mockResolvedValueOnce(builtManifest);
    vi.mocked(buildVideoProxies).mockReturnValue(pendingBuild.promise);

    const { result } = renderHook(() =>
      useVideoMonitor({
        enabled: true,
        projectPath: "/ep-proxy",
        playheadSec: 9.5,
        mode: "playing",
      }),
    );

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.cameras[0]?.tierDecision.reason).toBe(
      "waiting_for_proxy",
    );

    let firstCall!: Promise<VideoProxyBuildResponse | null>;
    let overlappingCall!: Promise<VideoProxyBuildResponse | null>;
    act(() => {
      firstCall = result.current.buildProxies();
      overlappingCall = result.current.buildProxies();
    });

    expect(result.current.buildingProxies).toBe(true);
    expect(buildVideoProxies).toHaveBeenCalledTimes(1);
    expect(buildVideoProxies).toHaveBeenCalledWith(
      "/ep-proxy",
      "fp-cam-a",
      { playheadSec: 9.5, include1080p: false },
      expect.any(AbortSignal),
    );
    await expect(overlappingCall).resolves.toBeNull();

    const buildResponse = videoProxyBuild();
    await act(async () => {
      pendingBuild.resolve(buildResponse);
      await firstCall;
    });

    expect(result.current.buildingProxies).toBe(false);
    expect(result.current.lastProxyBuild).toEqual(buildResponse);
    expect(result.current.proxyBuildError).toBeNull();
    expect(result.current.cameras[0]?.manifest?.manifest_version).toBe("v2");
    expect(result.current.cameras[0]?.tierDecision.tier).toBe("proxy_540p");
  });

  it("aborts and resets proxy build state on camera or project switch", async () => {
    const camA = videoCamera({ camera_id: "cam-a" });
    const camB = videoCamera({
      camera_id: "cam-b",
      media: [videoCameraMedia({ quick_fp: "fp-cam-b" })],
    });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camA, camB],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(videoManifest());

    const pendingBuild = deferred<VideoProxyBuildResponse>();
    let capturedSignal: AbortSignal | undefined;
    vi.mocked(buildVideoProxies).mockImplementation(
      (_path, _fp, _opts, signal) => {
        capturedSignal = signal;
        return pendingBuild.promise;
      },
    );

    const { result, rerender } = renderHook(
      ({ path }: { path: string }) =>
        useVideoMonitor({ enabled: true, projectPath: path }),
      { initialProps: { path: "/ep-one" } },
    );

    await waitFor(() => expect(result.current.loading).toBe(false));

    act(() => {
      void result.current.buildProxies();
    });
    expect(result.current.buildingProxies).toBe(true);

    act(() => {
      result.current.setSelectedCameraId("cam-b");
    });
    expect(capturedSignal?.aborted).toBe(true);
    expect(result.current.buildingProxies).toBe(false);
    expect(result.current.lastProxyBuild).toBeNull();

    // Stale completion after switching cameras does not revive old build state.
    await act(async () => {
      pendingBuild.resolve(videoProxyBuild());
      await Promise.resolve();
    });
    expect(result.current.lastProxyBuild).toBeNull();

    // Surfaces errors cleanly and clears them on projectPath switch.
    vi.mocked(buildVideoProxies).mockRejectedValueOnce(
      new Error("FFmpeg busy"),
    );
    await act(async () => {
      await result.current.buildProxies();
    });
    expect(result.current.proxyBuildError).toBe("FFmpeg busy");
    expect(result.current.error).toBeNull();

    rerender({ path: "/ep-two" });
    expect(result.current.proxyBuildError).toBeNull();
    await waitFor(() => expect(result.current.loading).toBe(false));
  });

  it("keeps buildingProxies true through manifest refresh and surfaces refresh failures", async () => {
    const builtManifest = deferred<VideoManifestResponse>();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a" })],
    });
    vi.mocked(fetchVideoManifest)
      .mockResolvedValueOnce(
        videoManifest({ quick_fp: "fp-cam-a", tiers: {}, sprites: [] }),
      )
      .mockReturnValueOnce(builtManifest.promise);
    vi.mocked(buildVideoProxies).mockResolvedValueOnce(videoProxyBuild());

    const { result } = renderHook(() =>
      useVideoMonitor({ enabled: true, projectPath: "/ep-refresh" }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));

    let call!: Promise<VideoProxyBuildResponse | null>;
    act(() => {
      call = result.current.buildProxies();
    });
    await waitFor(() => expect(buildVideoProxies).toHaveBeenCalledTimes(1));
    expect(result.current.buildingProxies).toBe(true);
    expect(result.current.lastProxyBuild).toBeNull();

    await act(async () => {
      builtManifest.reject(new Error("Manifest locked"));
      await call;
    });

    expect(result.current.buildingProxies).toBe(false);
    expect(result.current.lastProxyBuild).toEqual(videoProxyBuild());
    expect(result.current.proxyBuildError).toBe("Manifest locked");
  });

  it("distinguishes controlled parent echoes from external initialCameraId jumps per project", async () => {
    const camA = videoCamera({ camera_id: "cam-a", label: "Host" });
    const camB = videoCamera({
      camera_id: "cam-b",
      label: "Guest",
      media: [videoCameraMedia({ quick_fp: "fp-cam-b" })],
    });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camA, camB],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(videoManifest());

    const parentFocusSpy = vi.fn();
    const { result, rerender } = renderHook(
      ({
        path,
        initialCameraId,
      }: {
        readonly path: string;
        readonly initialCameraId: string | null;
      }) =>
        useVideoMonitor({
          enabled: true,
          projectPath: path,
          initialCameraId,
          onSelectCamera: parentFocusSpy,
        }),
      {
        initialProps: {
          path: "/ep-focus",
          initialCameraId: "cam-b" as string | null,
        },
      },
    );

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.selectedCameraId).toBe("cam-b");

    // Manual pick emits parent callback, and parent echoing "cam-a" does not reset manual state.
    act(() => {
      result.current.setSelectedCameraId("cam-a");
    });
    expect(parentFocusSpy).toHaveBeenCalledWith("cam-a");
    expect(result.current.selectedCameraId).toBe("cam-a");

    rerender({ path: "/ep-focus", initialCameraId: "cam-a" });
    expect(result.current.selectedCameraId).toBe("cam-a");

    // Genuine external jump (e.g. from Cameras or Program) overrides prior manual pick.
    rerender({ path: "/ep-focus", initialCameraId: "cam-b" });
    expect(result.current.selectedCameraId).toBe("cam-b");

    // Refresh increments reloadEpoch for downstream live overlay hydration.
    const epochBefore = result.current.reloadEpoch;
    await act(async () => {
      await result.current.refresh();
    });
    expect(result.current.reloadEpoch).toBe(epochBefore + 1);
  });

  it("feeds clamped framing_default and display/rotation dimensions into framePlan sourceUv", async () => {
    const landscapeCam = videoCamera({
      camera_id: "cam-a",
      label: "Host",
      framing_default: { aspect: "16:9", cx: 0.25, cy: 0.75, zoom: 2 },
    });
    const uprightCam = videoCamera({
      camera_id: "cam-b",
      label: "Phone",
      framing_default: { aspect: "9:16", cx: 0.5, cy: 0.2, zoom: 1.5 },
      media: [
        videoCameraMedia({
          media_id: "media-b",
          quick_fp: "fp-cam-b",
          width: 1920,
          height: 1080,
          rotation: 90,
        }),
      ],
    });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [landscapeCam, uprightCam],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(videoManifest());

    const { result } = renderHook(() =>
      useVideoMonitor({ enabled: true, projectPath: "/ep-framing" }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));

    expect(result.current.framePlan.slots[0]?.sourceUv).toEqual({
      u0: 0,
      u1: 0.5,
      v0: 0.5,
      v1: 1,
    });

    // Switching to upright rotated phone camera derives upright 1080x1920 (9:16) inside 16:9 stage.
    act(() => {
      result.current.setSelectedCameraId("cam-b");
    });
    const phoneUv = result.current.framePlan.slots[0]?.sourceUv;
    expect(phoneUv?.u0).toBeCloseTo((1 - 1 / 1.5) / 2, 6);
    expect(phoneUv?.u1).toBeCloseTo((1 + 1 / 1.5) / 2, 6);
    const expectedVSpan = 9 / 16 / (16 / 9) / 1.5;
    expect(phoneUv?.v0).toBeCloseTo(0.2 - expectedVSpan / 2, 6);
    expect(phoneUv?.v1).toBeCloseTo(0.2 + expectedVSpan / 2, 6);
  });

  it("tracks loading through refresh after errors and loads, fences superseded requests, and clears when buildProxies supersedes refresh", async () => {
    const firstRetry = deferred<VideoCamerasSnapshot>();
    const secondRefresh = deferred<VideoCamerasSnapshot>();
    const thirdRefresh = deferred<VideoCamerasSnapshot>();
    const camA = videoCamera({ camera_id: "cam-a", label: "Host" });
    const camB = videoCamera({ camera_id: "cam-b", label: "Guest" });

    vi.mocked(fetchVideoCameras)
      .mockRejectedValueOnce(new Error("Cameras offline"))
      .mockReturnValueOnce(firstRetry.promise)
      .mockReturnValueOnce(secondRefresh.promise)
      .mockReturnValueOnce(thirdRefresh.promise);
    vi.mocked(fetchVideoManifest).mockResolvedValue(videoManifest());

    const { result } = renderHook(() =>
      useVideoMonitor({ enabled: true, projectPath: "/ep-fenced" }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.error).toBe("Cameras offline");
    expect(result.current.visible).toBe(false);

    // Refresh after an error sets loading=true immediately and clears on settle.
    let retryCall!: Promise<void>;
    act(() => {
      retryCall = result.current.refresh();
    });
    expect(result.current.loading).toBe(true);
    await act(async () => {
      firstRetry.resolve({ visible: true, cameras: [camA] });
      await retryCall;
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.visible).toBe(true);
    expect(result.current.error).toBeNull();

    // Overlapping refreshes fence loadingPath so an aborted earlier request cannot clear newer loading.
    let staleRefresh!: Promise<void>;
    let latestRefresh!: Promise<void>;
    act(() => {
      staleRefresh = result.current.refresh();
    });
    expect(result.current.loading).toBe(true);
    act(() => {
      latestRefresh = result.current.refresh();
    });
    await act(async () => {
      secondRefresh.resolve({ visible: true, cameras: [] });
      await staleRefresh;
    });
    expect(result.current.loading).toBe(true);
    expect(result.current.cameras).toHaveLength(1);

    await act(async () => {
      thirdRefresh.resolve({ visible: true, cameras: [camA, camB] });
      await latestRefresh;
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.cameras).toHaveLength(2);

    // buildProxies superseding an in-flight refresh aborts and clears loading cleanly.
    const supersededRefresh = deferred<VideoCamerasSnapshot>();
    const proxyBuild = deferred<VideoProxyBuildResponse>();
    vi.mocked(fetchVideoCameras).mockReturnValueOnce(supersededRefresh.promise);
    vi.mocked(buildVideoProxies).mockReturnValueOnce(proxyBuild.promise);

    let bgRefresh!: Promise<void>;
    act(() => {
      bgRefresh = result.current.refresh();
    });
    expect(result.current.loading).toBe(true);

    let proxyCall!: Promise<VideoProxyBuildResponse | null>;
    act(() => {
      proxyCall = result.current.buildProxies();
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.buildingProxies).toBe(true);

    await act(async () => {
      supersededRefresh.resolve({ visible: true, cameras: [camA] });
      await bgRefresh;
      proxyBuild.resolve(videoProxyBuild());
      await proxyCall;
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.buildingProxies).toBe(false);
    expect(result.current.cameras).toHaveLength(2);
  });
});
