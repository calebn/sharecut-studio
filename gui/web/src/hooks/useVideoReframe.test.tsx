import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  autoReframeCamera,
  configureVideoCaptions,
  fetchVideoCameras,
  fetchVideoCaptionsConfig,
  renderVideoCaptions,
  setCameraReframe,
  setShotReframe,
  type VideoCamerasSnapshot,
} from "../api";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import {
  autoReframeResult,
  captionsConfig,
  reframeUpdate,
  renderedCaptions,
} from "../test/videoReframeFixtures";
import {
  clampNormalizedFrameBox,
  framingToNormalizedBox,
  useVideoReframe,
} from "./useVideoReframe";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    fetchVideoCameras: vi.fn(),
    fetchVideoCaptionsConfig: vi.fn(),
    setCameraReframe: vi.fn(),
    setShotReframe: vi.fn(),
    autoReframeCamera: vi.fn(),
    configureVideoCaptions: vi.fn(),
    renderVideoCaptions: vi.fn(),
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

afterEach(() => {
  vi.clearAllMocks();
});

describe("useVideoReframe", () => {
  it("issues zero requests when disabled or projectPath is empty", () => {
    const { result } = renderHook(() =>
      useVideoReframe({ enabled: false, projectPath: "/episodes/ep.sharecut" }),
    );
    expect(result.current.visible).toBe(false);
    expect(fetchVideoCameras).not.toHaveBeenCalled();

    const { result: blank } = renderHook(() =>
      useVideoReframe({ enabled: true, projectPath: "   " }),
    );
    expect(blank.current.visible).toBe(false);
    expect(fetchVideoCameras).not.toHaveBeenCalled();
  });

  it("stays hidden when cameras response returns visible=false (audio-only)", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });

    const { result } = renderHook(() =>
      useVideoReframe({
        enabled: true,
        projectPath: "/episodes/audio.sharecut",
      }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.visible).toBe(false);
    expect(result.current.cameras).toEqual([]);
    expect(fetchVideoCaptionsConfig).not.toHaveBeenCalled();
  });

  it("clamps FrameBox strictly within [0, 1] and computes zoom/center from normalized box", () => {
    expect(clampNormalizedFrameBox({ x: 0.9, y: 0.9, w: 0.5, h: 0.5 })).toEqual(
      {
        x: 0.5,
        y: 0.5,
        w: 0.5,
        h: 0.5,
      },
    );
    expect(clampNormalizedFrameBox({ x: -1, y: -1, w: 0, h: 0 })).toEqual({
      x: 0,
      y: 0,
      w: 0.25,
      h: 0.25,
    });
  });

  it("saves camera/shot reframe, runs auto-reframe dry-run vs apply, and updates framing", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera()],
    });
    vi.mocked(setCameraReframe).mockResolvedValue(reframeUpdate());
    vi.mocked(setShotReframe).mockResolvedValue(
      reframeUpdate({ target_kind: "shot", target_id: "shot-2" }),
    );
    vi.mocked(autoReframeCamera).mockResolvedValue(
      autoReframeResult({ cx: 0.44, cy: 0.38, zoom: 1.5, applied: false }),
    );

    const { result } = renderHook(() =>
      useVideoReframe({
        enabled: true,
        projectPath: "/episodes/v.sharecut",
        shotIds: ["shot-1", "shot-2"],
      }),
    );

    await waitFor(() => expect(result.current.visible).toBe(true));

    act(() => {
      result.current.nudgeCenter(0.1, -0.1);
      result.current.stepZoom(0.5);
    });
    expect(result.current.framing).toEqual({ cx: 0.6, cy: 0.4, zoom: 1.5 });
    expect(
      result.current.cropBox.x + result.current.cropBox.w,
    ).toBeLessThanOrEqual(1);

    await act(async () => {
      await result.current.saveCameraReframe();
    });
    expect(setCameraReframe).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: "/episodes/v.sharecut",
        cameraId: "cam-a",
        framing: { aspect: "9:16", cx: 0.6, cy: 0.4, zoom: 1.5 },
      }),
    );

    act(() => result.current.setSelectedShotId("shot-2"));
    await act(async () => {
      await result.current.saveShotReframe();
    });
    expect(setShotReframe).toHaveBeenCalledWith(
      expect.objectContaining({
        shotId: "shot-2",
        aspect: "9:16",
      }),
    );

    await act(async () => {
      await result.current.runAutoReframe(false);
    });
    expect(result.current.autoResult?.applied).toBe(false);
    expect(result.current.framing).toEqual({ cx: 0.44, cy: 0.38, zoom: 1.5 });

    act(() => result.current.setAspect("4:5"));
    expect(result.current.wireAspectSupported).toBe(false);
    await act(async () => {
      await result.current.saveCameraReframe();
      await result.current.clearShotReframe();
      await result.current.runAutoReframe(true);
    });
    expect(setCameraReframe).toHaveBeenCalledTimes(1);
    expect(setShotReframe).toHaveBeenCalledTimes(1);
    expect(autoReframeCamera).toHaveBeenCalledTimes(1);

    await act(async () => {
      await result.current.runAutoReframe(false);
    });
    expect(autoReframeCamera).toHaveBeenCalledTimes(2);
  });

  it("configures and renders captions with line clamping", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera()],
    });
    vi.mocked(configureVideoCaptions).mockResolvedValue(
      captionsConfig({ style_id: "bold", max_lines: 3 }),
    );
    vi.mocked(renderVideoCaptions).mockResolvedValue(
      renderedCaptions({ fmt: "srt", highlight_active_word: true }),
    );

    const { result } = renderHook(() =>
      useVideoReframe({ enabled: true, projectPath: "/episodes/cap.sharecut" }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));

    act(() => {
      result.current.setCaptionsStyleId("bold");
      result.current.stepCaptionsMaxLines(1);
      result.current.stepCaptionsMaxLines(10);
      result.current.stepCaptionsMaxLines(-1);
      result.current.setCaptionsFormat("srt");
      result.current.setHighlightActiveWord(true);
    });
    expect(result.current.captions.maxLines).toBe(3);

    await act(async () => {
      await result.current.saveCaptionsConfig();
      await result.current.renderCaptions();
    });
    expect(configureVideoCaptions).toHaveBeenCalledWith(
      expect.objectContaining({
        enabled: true,
        styleId: "bold",
        maxLines: 3,
      }),
    );
    expect(result.current.renderedCaptions?.fmt).toBe("srt");
  });

  it("isolates loads, errors, and in-flight mutation aborts across projectPath switches", async () => {
    const loadA = deferred<VideoCamerasSnapshot>();
    const camA = videoCamera({ camera_id: "cam-a" });
    const camB = videoCamera({ camera_id: "cam-b", label: "Guest" });
    vi.mocked(fetchVideoCameras).mockImplementation((path) =>
      path === "/ep-a"
        ? loadA.promise
        : Promise.resolve({ visible: true, cameras: [camB] }),
    );

    const pendingSave = deferred<ReturnType<typeof reframeUpdate>>();
    let mutationSignal: AbortSignal | undefined;
    vi.mocked(setCameraReframe).mockImplementation((opts) => {
      mutationSignal = opts.signal;
      return pendingSave.promise;
    });

    const { result, rerender } = renderHook(
      ({ path }: { path: string }) =>
        useVideoReframe({ enabled: true, projectPath: path }),
      { initialProps: { path: "/ep-b" } },
    );
    await waitFor(() => expect(result.current.visible).toBe(true));

    act(() => {
      void result.current.saveCameraReframe();
    });
    expect(result.current.busy).toBe(true);

    rerender({ path: "/ep-a" });
    expect(mutationSignal?.aborted).toBe(true);
    expect(result.current.busy).toBe(false);

    await act(async () => {
      loadA.resolve({ visible: true, cameras: [camA] });
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.visible).toBe(true));

    // Record a real error on Project A before Project B's aborted promise settles.
    vi.mocked(setShotReframe).mockRejectedValueOnce(new Error("Shot locked"));
    await act(async () => {
      await result.current.saveShotReframe();
    });
    expect(result.current.error).toBe("Shot locked");

    await act(async () => {
      pendingSave.reject(new DOMException("Aborted", "AbortError"));
      await Promise.resolve();
    });
    expect(result.current.cameras[0]!.camera_id).toBe("cam-a");
    expect(result.current.error).toBe("Shot locked");
  });

  it("honors initialCameraId and initialShotId asynchronously without clobbering manual picks", async () => {
    const deferredLoad = deferred<VideoCamerasSnapshot>();
    const camA = videoCamera({ camera_id: "cam-a", label: "Host" });
    const camB = videoCamera({ camera_id: "cam-b", label: "Guest" });
    vi.mocked(fetchVideoCameras).mockReturnValue(deferredLoad.promise);

    const onSelectCamera = vi.fn();
    const onSelectShot = vi.fn();

    const { result, rerender } = renderHook(
      ({
        path,
        shotIds,
        initialCameraId,
        initialShotId,
      }: {
        readonly path: string;
        readonly shotIds?: readonly string[];
        readonly initialCameraId?: string | null;
        readonly initialShotId?: string | null;
      }) =>
        useVideoReframe({
          enabled: true,
          projectPath: path,
          shotIds,
          initialCameraId,
          initialShotId,
          onSelectCamera,
          onSelectShot,
        }),
      {
        initialProps: {
          path: "/ep-focus-1",
          shotIds: ["shot-1", "shot-2"] as readonly string[],
          initialCameraId: "cam-b" as string | null,
          initialShotId: "shot-2" as string | null,
        },
      },
    );

    expect(result.current.selectedCameraId).toBeNull();
    expect(result.current.selectedShotId).toBe("shot-2");

    await act(async () => {
      deferredLoad.resolve({ visible: true, cameras: [camA, camB] });
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.selectedCameraId).toBe("cam-b");

    // Manual pick must stay sticky even across unrelated rerenders.
    act(() => {
      result.current.setSelectedCameraId("cam-a");
      result.current.setSelectedShotId("shot-custom");
    });
    expect(onSelectCamera).toHaveBeenCalledWith("cam-a");
    expect(onSelectShot).toHaveBeenCalledWith("shot-custom");
    expect(result.current.selectedCameraId).toBe("cam-a");
    expect(result.current.selectedShotId).toBe("shot-custom");

    rerender({
      path: "/ep-focus-1",
      shotIds: ["shot-1", "shot-2"],
      initialCameraId: "cam-b",
      initialShotId: "shot-2",
    });
    expect(result.current.selectedCameraId).toBe("cam-a");
    expect(result.current.selectedShotId).toBe("shot-custom");

    // Absent initial values fall back cleanly on episode switch.
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camA, camB],
    });
    rerender({
      path: "/ep-focus-2",
      shotIds: ["shot-10", "shot-11"],
      initialCameraId: "missing-cam",
      initialShotId: "missing-shot",
    });
    await waitFor(() => expect(result.current.selectedCameraId).toBe("cam-a"));
    expect(result.current.selectedShotId).toBe("shot-10");
  });

  it("handles controlled parent echo on clear/custom Shot ID and external jump back to earlier ID", async () => {
    const camA = videoCamera({ camera_id: "cam-a", label: "Host" });
    const camB = videoCamera({ camera_id: "cam-b", label: "Guest" });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camA, camB],
    });

    const { result, rerender } = renderHook(
      ({
        initialCameraId,
        initialShotId,
      }: {
        readonly initialCameraId: string | null;
        readonly initialShotId: string | null;
      }) =>
        useVideoReframe({
          enabled: true,
          projectPath: "/ep-controlled",
          shotIds: ["shot-1", "shot-2"],
          initialCameraId,
          initialShotId,
          onSelectCamera: (nextCam) => {
            rerender({
              initialCameraId: nextCam,
              initialShotId,
            });
          },
          onSelectShot: (nextShot) => {
            rerender({
              initialCameraId,
              initialShotId: nextShot.trim() || null,
            });
          },
        }),
      {
        initialProps: {
          initialCameraId: "cam-b" as string | null,
          initialShotId: "shot-2" as string | null,
        },
      },
    );

    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.selectedCameraId).toBe("cam-b");
    expect(result.current.selectedShotId).toBe("shot-2");

    // Clearing Shot ID must remain empty even as controlled parent echoes null.
    act(() => {
      result.current.setSelectedShotId("");
    });
    expect(result.current.selectedShotId).toBe("");

    // Typing a custom prefix not in shotIds must not snap back to shotIds[0].
    act(() => {
      result.current.setSelectedShotId("c");
    });
    expect(result.current.selectedShotId).toBe("c");
    act(() => {
      result.current.setSelectedShotId("custom-9");
    });
    expect(result.current.selectedShotId).toBe("custom-9");

    // Switching camera manually echoes cam-a without reverting.
    act(() => {
      result.current.setSelectedCameraId("cam-a");
    });
    expect(result.current.selectedCameraId).toBe("cam-a");

    // External jump back to the original IDs must succeed (no stale forInitial lock).
    rerender({ initialCameraId: "cam-b", initialShotId: "shot-2" });
    expect(result.current.selectedCameraId).toBe("cam-b");
    expect(result.current.selectedShotId).toBe("shot-2");
  });

  it("derives portrait sourceAspect from rotated media and keeps setNormalizedCropBox aspect-aware", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-phone",
          media: [
            videoCameraMedia({
              width: 1920,
              height: 1080,
              rotation: 90,
              display_width: 1080,
              display_height: 1920,
            }),
          ],
        }),
      ],
    });

    const { result } = renderHook(() =>
      useVideoReframe({
        enabled: true,
        projectPath: "/episodes/phone.sharecut",
      }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.sourceAspect).toBeCloseTo(9 / 16, 6);

    act(() => {
      result.current.setAspect("16:9");
    });
    const box16x9 = framingToNormalizedBox(
      { cx: 0.45, cy: 0.6, zoom: 2 },
      { targetAspect: "16:9", sourceAspect: 9 / 16 },
    );
    act(() => {
      result.current.setNormalizedCropBox(box16x9);
    });
    expect(result.current.framing).toEqual({ cx: 0.45, cy: 0.6, zoom: 2 });
  });

  it("hydrates per-camera framing_default, preserves unsaved drafts until commit, and patches snapshot on save/clear/apply", async () => {
    const camA = videoCamera({
      camera_id: "cam-a",
      label: "Host",
      framing_default: { aspect: "16:9", cx: 0.35, cy: 0.4, zoom: 1.75 },
    });
    const camB = videoCamera({
      camera_id: "cam-b",
      label: "Guest",
      framing_default: { aspect: "1:1", cx: 0.62, cy: 0.48, zoom: 1.25 },
    });
    const camC = videoCamera({ camera_id: "cam-c", label: "Wide" });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camA, camB, camC],
    });
    vi.mocked(setCameraReframe).mockResolvedValue(reframeUpdate());
    vi.mocked(autoReframeCamera)
      .mockResolvedValueOnce(
        autoReframeResult({
          aspect: "1:1",
          cx: 0.42,
          cy: 0.38,
          zoom: 1.6,
          applied: false,
        }),
      )
      .mockResolvedValueOnce(
        autoReframeResult({
          aspect: "9:16",
          cx: 0.48,
          cy: 0.41,
          zoom: 1.5,
          applied: true,
        }),
      );

    const { result } = renderHook(() =>
      useVideoReframe({ enabled: true, projectPath: "/episodes/hyd.sharecut" }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));

    expect(result.current.aspect).toBe("16:9");
    expect(result.current.framing).toEqual({ cx: 0.35, cy: 0.4, zoom: 1.75 });

    // Local edits start from saved framing_default and stay scoped to cam-a across switches.
    act(() => {
      result.current.nudgeCenter(0.05, 0);
      result.current.setSelectedCameraId("cam-b");
    });
    expect(result.current.aspect).toBe("1:1");
    expect(result.current.framing).toEqual({ cx: 0.62, cy: 0.48, zoom: 1.25 });

    act(() => result.current.setSelectedCameraId("cam-c"));
    expect(result.current.aspect).toBe("9:16");
    expect(result.current.framing).toEqual({ cx: 0.5, cy: 0.5, zoom: 1 });

    // Back to cam-a still has unsaved nudge (0.40) until saved; saving patches snapshot.cameras.
    act(() => result.current.setSelectedCameraId("cam-a"));
    expect(result.current.framing).toEqual({ cx: 0.4, cy: 0.4, zoom: 1.75 });
    await act(async () => {
      await result.current.saveCameraReframe();
    });
    expect(result.current.cameras[0]?.framing_default).toEqual({
      aspect: "16:9",
      cx: 0.4,
      cy: 0.4,
      zoom: 1.75,
    });

    // Dry-run auto-reframe previews without mutating snapshot.cameras; apply=true patches snapshot.
    await act(async () => {
      await result.current.runAutoReframe(false);
    });
    expect(result.current.framing).toEqual({ cx: 0.42, cy: 0.38, zoom: 1.6 });
    expect(result.current.cameras[0]?.framing_default?.cx).toBe(0.4);

    act(() => result.current.setAspect("9:16"));
    await act(async () => {
      await result.current.runAutoReframe(true);
    });
    expect(result.current.cameras[0]?.framing_default).toEqual({
      aspect: "9:16",
      cx: 0.48,
      cy: 0.41,
      zoom: 1.5,
    });

    // resetFraming stages DEFAULT_FRAMING before clearing; clearCameraReframe sets framing_default=null.
    act(() => result.current.resetFraming());
    expect(result.current.framing).toEqual({ cx: 0.5, cy: 0.5, zoom: 1 });
    expect(result.current.cameras[0]?.framing_default?.zoom).toBe(1.5);

    await act(async () => {
      await result.current.clearCameraReframe();
    });
    expect(result.current.cameras[0]?.framing_default).toBeNull();
    expect(result.current.aspect).toBe("9:16");
    expect(result.current.framing).toEqual({ cx: 0.5, cy: 0.5, zoom: 1 });
  });

  it("hydrates persisted captions config, preserves hydrated fields on edit/save, fails closed, and isolates projects", async () => {
    const camA = videoCamera({ camera_id: "cam-a" });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camA],
    });
    vi.mocked(fetchVideoCaptionsConfig)
      .mockResolvedValueOnce(
        captionsConfig({
          enabled: false,
          style_id: "bold_gold",
          max_lines: 1,
        }),
      )
      .mockRejectedValueOnce(new Error("Captions store unreadable"));
    vi.mocked(configureVideoCaptions).mockResolvedValue(
      captionsConfig({
        enabled: false,
        style_id: "bold_gold",
        max_lines: 3,
      }),
    );

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoReframe({ enabled: true, projectPath: path }),
      { initialProps: { path: "/episodes/cap-a.sharecut" } },
    );

    await waitFor(() =>
      expect(result.current.savedCaptions).toEqual({
        enabled: false,
        style_id: "bold_gold",
        max_lines: 1,
      }),
    );
    expect(result.current.visible).toBe(true);
    expect(fetchVideoCaptionsConfig).toHaveBeenCalledWith(
      "/episodes/cap-a.sharecut",
      expect.any(AbortSignal),
    );
    expect(result.current.captions).toEqual({
      enabled: false,
      styleId: "bold_gold",
      maxLines: 1,
      fmt: "ass",
      highlightActiveWord: false,
    });

    // Editing maxLines or local-only render fields preserves hydrated enabled/styleId.
    act(() => {
      result.current.stepCaptionsMaxLines(2);
      result.current.setCaptionsFormat("srt");
      result.current.setHighlightActiveWord(true);
    });
    expect(result.current.captions).toEqual({
      enabled: false,
      styleId: "bold_gold",
      maxLines: 3,
      fmt: "srt",
      highlightActiveWord: true,
    });

    await act(async () => {
      await result.current.saveCaptionsConfig();
    });
    expect(configureVideoCaptions).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: "/episodes/cap-a.sharecut",
        enabled: false,
        styleId: "bold_gold",
        maxLines: 3,
      }),
    );
    expect(result.current.savedCaptions?.max_lines).toBe(3);
    expect(result.current.captions.fmt).toBe("srt");
    expect(result.current.captions.highlightActiveWord).toBe(true);

    // Non-abort captions failure on another project fails closed without blocking camera reframing.
    rerender({ path: "/episodes/cap-fail.sharecut" });
    await waitFor(() => expect(result.current.visible).toBe(true));
    await waitFor(() =>
      expect(fetchVideoCaptionsConfig).toHaveBeenCalledTimes(2),
    );
    expect(result.current.error).toBeNull();
    expect(result.current.savedCaptions).toBeNull();
    expect(result.current.captions).toEqual({
      enabled: true,
      styleId: "default",
      maxLines: 2,
      fmt: "ass",
      highlightActiveWord: false,
    });
  });

  it("exposes visible cameras before captions hydration settles and ignores stale hydration after a save", async () => {
    const camA = videoCamera({ camera_id: "cam-a" });
    const pendingCaptions = deferred<ReturnType<typeof captionsConfig>>();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camA],
    });
    vi.mocked(fetchVideoCaptionsConfig).mockReturnValue(
      pendingCaptions.promise,
    );
    vi.mocked(configureVideoCaptions).mockResolvedValue(
      captionsConfig({
        enabled: false,
        style_id: "minimal_dark",
        max_lines: 1,
      }),
    );

    const { result } = renderHook(() =>
      useVideoReframe({
        enabled: true,
        projectPath: "/episodes/cap-race.sharecut",
      }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.loading).toBe(false);
    expect(result.current.savedCaptions).toBeNull();

    act(() => {
      result.current.setCaptionsEnabled(false);
      result.current.setCaptionsStyleId("minimal_dark");
      result.current.stepCaptionsMaxLines(-1);
    });
    await act(async () => {
      await result.current.saveCaptionsConfig();
    });
    expect(result.current.savedCaptions).toEqual({
      enabled: false,
      style_id: "minimal_dark",
      max_lines: 1,
    });

    await act(async () => {
      pendingCaptions.resolve(
        captionsConfig({
          enabled: true,
          style_id: "stale_server",
          max_lines: 3,
        }),
      );
      await pendingCaptions.promise;
    });

    expect(result.current.savedCaptions).toEqual({
      enabled: false,
      style_id: "minimal_dark",
      max_lines: 1,
    });
    expect(result.current.captions).toMatchObject({
      enabled: false,
      styleId: "minimal_dark",
      maxLines: 1,
    });
  });

  it("tracks loading through refresh() after errors and across overlapping refresh during captions fetch", async () => {
    type CamResp = {
      visible: boolean;
      cameras: ReturnType<typeof videoCamera>[];
    };
    const refreshLoad = deferred<CamResp>();
    const overlap = deferred<CamResp>();
    vi.mocked(fetchVideoCameras)
      .mockRejectedValueOnce(new Error("Cameras down"))
      .mockReturnValueOnce(refreshLoad.promise)
      .mockReturnValueOnce(overlap.promise);
    vi.mocked(fetchVideoCaptionsConfig)
      .mockImplementationOnce(
        (_p, sig) =>
          new Promise((_r, rej) =>
            sig?.addEventListener("abort", () =>
              rej(new DOMException("Aborted", "AbortError")),
            ),
          ),
      )
      .mockResolvedValueOnce(captionsConfig());

    const { result } = renderHook(() =>
      useVideoReframe({
        enabled: true,
        projectPath: "/episodes/refresh.sharecut",
      }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.error).toBe("Cameras down");

    let first!: Promise<void>;
    act(() => {
      first = result.current.refresh();
    });
    expect(result.current.loading).toBe(true);
    await act(async () => {
      refreshLoad.resolve({
        visible: true,
        cameras: [videoCamera({ camera_id: "cam-a" })],
      });
      await Promise.resolve();
    });
    expect(result.current.visible).toBe(true);

    let second!: Promise<void>;
    act(() => {
      second = result.current.refresh();
    });
    await act(async () => {
      await first;
    });
    expect(result.current.loading).toBe(true);

    await act(async () => {
      overlap.resolve({
        visible: true,
        cameras: [
          videoCamera({ camera_id: "cam-a" }),
          videoCamera({ camera_id: "cam-b" }),
        ],
      });
      await second;
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.error).toBeNull();
    expect(result.current.cameras).toHaveLength(2);
  });
});
