import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  autoReframeCamera,
  fetchCameraTimelines,
  fetchVideoCameras,
  fetchVideoManifest,
  fetchVideoPrepare,
  setCameraReframe,
  startVideoPrepare,
} from "../api";
import { useDawStore } from "../state/dawStore";
import {
  cutTimeline,
  videoCamera,
  videoCameraMedia,
  videoManifest,
  videoPrepareRow,
} from "../test/videoMonitorFixtures";
import { usePhoneVideoControls } from "./usePhoneVideoControls";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  autoReframeCamera: vi.fn(),
  cancelVideoPrepare: async () => [],
  fetchVideoPrepare: vi.fn(async () => []),
  startVideoPrepare: vi.fn(async () => []),
  fetchVideoCameras: vi.fn(),
  fetchCameraTimelines: vi.fn(),
  fetchVideoManifest: vi.fn(),
  setCameraReframe: vi.fn(),
}));

const PROJECT_A = "/episodes/ep-a/episode.sharecut";
const PROJECT_B = "/episodes/ep-b/episode.sharecut";

describe("usePhoneVideoControls", () => {
  beforeEach(() => {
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
          label: "Guest cam",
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
    vi.mocked(fetchCameraTimelines).mockResolvedValue({});
    vi.mocked(fetchVideoManifest).mockImplementation(async (_p, fp) =>
      videoManifest({ quick_fp: fp }),
    );
    vi.mocked(setCameraReframe).mockResolvedValue({
      target_kind: "camera",
      target_id: "cam-a",
      aspect: "9:16",
      cx: 0.5,
      cy: 0.5,
      zoom: 1.25,
      cleared: false,
    });
  });

  afterEach(() => {
    vi.resetAllMocks();
  });

  it("does not fetch when disabled or without a project path", () => {
    const { result: disabled } = renderHook(() =>
      usePhoneVideoControls({ enabled: false, projectPath: PROJECT_A }),
    );
    expect(disabled.current.visible).toBe(false);
    expect(disabled.current.loading).toBe(false);

    const { result: home } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: "" }),
    );
    expect(home.current.visible).toBe(false);
    expect(fetchVideoCameras).not.toHaveBeenCalled();
  });

  it("enforces visible === false sovereignty on audio-only projects", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });

    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );

    await waitFor(() => {
      expect(result.current.loading).toBe(false);
    });
    expect(result.current.visible).toBe(false);
    expect(result.current.cameras).toEqual([]);
  });

  it("enforces 360p mobile tier, clamps sheet height, blanks label fallback, and saves WireReframeAspect only", async () => {
    const { result } = renderHook(() =>
      usePhoneVideoControls({
        enabled: true,
        projectPath: PROJECT_A,
        viewportWidth: 360,
        viewportHeight: 410,
      }),
    );

    await waitFor(() => {
      expect(result.current.visible).toBe(true);
      expect(result.current.activeManifest).not.toBeNull();
    });
    expect(result.current.tierDecision.tier).toBe("proxy_360p");
    expect(result.current.angleSheet.sheet.clamped).toBe(true);
    expect(result.current.angleSheet.sheet.meetsScriptFloor).toBe(true);
    expect(result.current.angleSheet.tiles[0]?.label).toBe("cam-a");
    expect(
      result.current.reframeButtons.some((btn) => btn.label === "4:5"),
    ).toBe(false);

    await act(async () => {
      await result.current.stepReframe({
        type: "set_aspect",
        aspectRatio: "4:5",
      });
    });
    expect(setCameraReframe).not.toHaveBeenCalled();
    expect(result.current.error).toBe(
      "Camera reframe supports 16:9, 9:16, or 1:1 aspects.",
    );

    await act(async () => {
      await result.current.stepReframe({
        type: "set_aspect",
        aspectRatio: "9:16",
      });
    });
    await act(async () => {
      await result.current.stepReframe({ type: "zoom_in" });
    });
    expect(setCameraReframe).toHaveBeenLastCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        cameraId: "cam-a",
        framing: { aspect: "9:16", cx: 0.5, cy: 0.5, zoom: 1.25 },
      }),
    );

    await act(async () => {
      await result.current.stepReframe({ type: "reset" });
    });
    expect(setCameraReframe).toHaveBeenLastCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        cameraId: "cam-a",
        framing: null,
      }),
    );
  });

  it("does not mutate reframeState on failed mutation and keeps per-camera framing isolated", async () => {
    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });

    await act(async () => {
      await result.current.stepReframe({ type: "zoom_in" });
    });
    expect(result.current.reframeState.zoom).toBe(1.25);
    expect(result.current.reframeState.isDirty).toBe(true);

    vi.mocked(setCameraReframe).mockRejectedValueOnce(new Error("Save failed"));
    await act(async () => {
      await result.current.stepReframe({ type: "reset" });
    });
    expect(result.current.error).toBe("Save failed");
    expect(result.current.reframeState.zoom).toBe(1.25);
    expect(result.current.reframeState.isDirty).toBe(true);

    vi.mocked(setCameraReframe).mockResolvedValueOnce({
      target_kind: "camera",
      target_id: "cam-b",
      aspect: "16:9",
      cx: 0.45,
      cy: 0.5,
      zoom: 1,
      cleared: false,
    });
    act(() => {
      result.current.selectCamera("cam-b");
    });
    expect(result.current.reframeState.zoom).toBe(1);
    expect(result.current.lastReframe).toBeNull();

    await act(async () => {
      await result.current.stepReframe({
        type: "nudge_pan",
        direction: "left",
      });
    });
    expect(setCameraReframe).toHaveBeenLastCalledWith(
      expect.objectContaining({
        cameraId: "cam-b",
        framing: { aspect: "16:9", cx: 0.45, cy: 0.5, zoom: 1 },
      }),
    );
    expect(result.current.lastReframe?.target_id).toBe("cam-b");

    act(() => {
      result.current.selectCamera("cam-a");
    });
    expect(result.current.reframeState.zoom).toBe(1.25);
    expect(result.current.lastReframe?.target_id).toBe("cam-a");
  });

  it("handles control chars in labels, non-positive viewports, and prefers synced default camera", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-unsynced",
          label: "Unsynced\u0007",
          media: [videoCameraMedia({ synced: false })],
        }),
        videoCamera({
          camera_id: "cam-synced",
          label: "Guest\ncam",
          media: [videoCameraMedia({ media_id: "m-2", synced: true })],
        }),
      ],
    });

    const { result } = renderHook(() =>
      usePhoneVideoControls({
        enabled: true,
        projectPath: PROJECT_A,
        viewportWidth: 0,
        viewportHeight: -100,
      }),
    );

    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });
    expect(result.current.activeCameraId).toBe("cam-synced");
    expect(result.current.angleSheet.tiles[0]?.label).toBe("Unsynced");
    expect(result.current.angleSheet.tiles[1]?.label).toBe("Guest cam");

    act(() => {
      result.current.selectCamera("cam-unsynced");
    });
    expect(result.current.activeCameraId).toBe("cam-synced");
  });

  it("isolates inflight reframe errors and monitor/detent state across project switches", async () => {
    let rejectReframe!: (err: Error) => void;
    vi.mocked(setCameraReframe).mockImplementation(
      () =>
        new Promise((_, reject) => {
          rejectReframe = reject;
        }),
    );

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        usePhoneVideoControls({ enabled: true, projectPath: path }),
      { initialProps: { path: PROJECT_A } },
    );
    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });

    act(() => {
      result.current.setMonitorSize("full");
      result.current.setSheetDetent("expanded");
    });

    let pendingPromise!: Promise<void>;
    act(() => {
      pendingPromise = result.current.stepReframe({ type: "zoom_in" });
    });
    expect(result.current.busy).toBe(true);

    rerender({ path: PROJECT_B });
    expect(result.current.busy).toBe(false);
    expect(result.current.monitorSize).toBe("mini");
    expect(result.current.sheetDetent).toBe("half");

    await act(async () => {
      rejectReframe(new Error("Stale reframe error"));
      await pendingPromise;
    });
    expect(result.current.error).toBeNull();
  });

  it("skips manifest fetch when off, aborts stale fetches on switch, and derives 360p truthfully", async () => {
    // Manifest with only 540p/1080p_local and no 360p stays capped off higher proxies.
    vi.mocked(fetchVideoManifest).mockResolvedValueOnce(
      videoManifest({
        quick_fp: "fp-cam-a",
        tiers: {
          proxy_540p: [
            {
              index: 0,
              start_sec: 0,
              end_sec: 60,
              sha256: "h540",
              byte_size: 1000,
              asset_key: "proxies/fp-cam-a/proxy_540p/0000.mp4",
            },
          ],
        },
        sprites: [],
        stills: [],
      }),
    );

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        usePhoneVideoControls({ enabled: true, projectPath: path }),
      { initialProps: { path: PROJECT_A } },
    );

    await waitFor(() => {
      expect(result.current.activeManifest).not.toBeNull();
    });
    expect(result.current.tierDecision.tier).toBe("no_camera_slate");

    // Switching monitorSize to "off" clears manifest without fetching.
    act(() => {
      result.current.setMonitorSize("off");
    });
    expect(result.current.activeManifest).toBeNull();
    expect(result.current.tierDecision.tier).toBe("no_camera_slate");

    const callsBeforeOff = vi.mocked(fetchVideoManifest).mock.calls.length;
    act(() => {
      result.current.selectCamera("cam-b");
    });
    expect(vi.mocked(fetchVideoManifest).mock.calls.length).toBe(
      callsBeforeOff,
    );

    // Re-enabling "mini" fetches cam-b manifest cleanly, ignoring stale aborted requests.
    let rejectPending!: (err: Error) => void;
    vi.mocked(fetchVideoManifest).mockImplementationOnce(
      (_p, _fp, signal) =>
        new Promise((_resolve, reject) => {
          rejectPending = reject;
          signal?.addEventListener("abort", () => {
            reject(new DOMException("Aborted", "AbortError"));
          });
        }),
    );
    act(() => {
      result.current.setMonitorSize("mini");
    });
    await waitFor(() => {
      expect(result.current.manifestLoading).toBe(true);
    });

    // Switch project mid-flight: old manifest request aborts silently without error banner.
    vi.mocked(fetchVideoManifest).mockResolvedValueOnce(
      videoManifest({
        quick_fp: "fp-cam-b",
        tiers: {
          proxy_360p: [
            {
              index: 0,
              start_sec: 0,
              end_sec: 60,
              sha256: "h360b",
              byte_size: 500,
              asset_key: "proxies/fp-cam-b/proxy_360p/0000.mp4",
            },
          ],
        },
      }),
    );
    rerender({ path: PROJECT_B });
    await act(async () => {
      rejectPending(new DOMException("Aborted", "AbortError"));
    });
    await waitFor(() => {
      expect(result.current.activeManifest?.quick_fp).toBe("fp-cam-b");
    });
    expect(result.current.tierDecision.tier).toBe("proxy_360p");
    expect(result.current.error).toBeNull();
  });

  it("loads new previews for every angle that has been opened, not only the one on screen", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const rows = (state: "building" | "ready", done: number) =>
      ["fp-cam-a", "fp-cam-b"].map((quick_fp) =>
        videoPrepareRow({ quick_fp, state, done, total: 9 }),
      );
    vi.mocked(startVideoPrepare).mockResolvedValue(rows("building", 3));
    vi.mocked(fetchVideoPrepare).mockResolvedValue(rows("ready", 9));
    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    const fetched = () =>
      vi.mocked(fetchVideoManifest).mock.calls.map(([, fp]) => fp);
    await waitFor(() => expect(result.current.activeManifest).not.toBeNull());
    act(() => result.current.selectCamera("cam-b"));
    await waitFor(() => expect(fetched()).toContain("fp-cam-b"));
    vi.mocked(fetchVideoManifest).mockClear();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(fetched()).toEqual(["fp-cam-a", "fp-cam-b"]);
    vi.useRealTimers();
  });

  it("loads the file that the show reads at the playhead", async () => {
    vi.mocked(fetchCameraTimelines).mockResolvedValue({
      "cam-a": cutTimeline(),
    });
    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    act(() => {
      result.current.setMonitorSize("mini");
      result.current.selectCamera("cam-a");
    });
    await waitFor(() =>
      expect(result.current.activeManifest?.quick_fp).toBe("fp-cam-a"),
    );
    act(() => useDawStore.setState({ playheadSec: 25 }));
    await waitFor(() =>
      expect(result.current.activeManifest?.quick_fp).toBe("fp-cam-a-2"),
    );
    act(() => useDawStore.setState({ playheadSec: 0 }));
  });

  it("fails closed when fetchVideoManifest rejects without breaking camera controls", async () => {
    vi.mocked(fetchVideoManifest).mockRejectedValueOnce(
      new Error("Manifest offline"),
    );

    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );

    await waitFor(() => {
      expect(result.current.visible).toBe(true);
      expect(result.current.manifestLoading).toBe(false);
    });
    expect(result.current.activeManifest).toBeNull();
    expect(result.current.tierDecision.tier).toBe("no_camera_slate");
    expect(result.current.error).toBeNull();
  });

  it("wires auto_frame_face to autoReframeCamera, clamps response floats, and keeps lastAutoReframe/lastReframe mutually exclusive", async () => {
    vi.mocked(autoReframeCamera).mockResolvedValueOnce({
      camera_id: "cam-a",
      aspect: "9:16",
      cx: 0.36,
      cy: 0.42,
      zoom: 1.5,
      source: "yunet",
      pixel_crop: { x: 100, y: 20, width: 608, height: 1080 },
      sampled_frames: 5,
      face_frames: 4,
      face_count_median: 1,
      split_recommended: true,
      outlier_count: 0,
      confidence: 0.91,
      applied: true,
    });

    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));

    await act(async () => {
      await result.current.stepReframe({
        type: "set_aspect",
        aspectRatio: "9:16",
      });
    });
    expect(result.current.lastReframe).not.toBeNull();
    expect(result.current.lastAutoReframe).toBeNull();

    vi.mocked(setCameraReframe).mockClear();
    await act(async () => {
      await result.current.stepReframe({ type: "auto_frame_face" });
    });
    expect(setCameraReframe).not.toHaveBeenCalled();
    expect(autoReframeCamera).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        cameraId: "cam-a",
        aspect: "9:16",
        applyToCamera: true,
      }),
    );
    expect(result.current.reframeState).toEqual({
      aspectRatio: "9:16",
      focalX: 0.36,
      focalY: 0.42,
      zoom: 1.5,
      autoFramed: true,
      isDirty: true,
    });
    expect(result.current.lastAutoReframe?.source).toBe("yunet");
    expect(result.current.lastReframe).toBeNull();

    // Failed auto-reframe does not clobber existing state; manual pan clears lastAutoReframe.
    vi.mocked(autoReframeCamera).mockRejectedValueOnce(
      new Error("Detector offline"),
    );
    await act(async () => {
      await result.current.stepReframe({ type: "auto_frame_face" });
    });
    expect(result.current.error).toBe("Detector offline");
    expect(result.current.lastAutoReframe?.source).toBe("yunet");
    expect(result.current.reframeState.focalX).toBe(0.36);

    await act(async () => {
      await result.current.stepReframe({
        type: "nudge_pan",
        direction: "right",
      });
    });
    expect(result.current.lastAutoReframe).toBeNull();
    expect(result.current.lastReframe).not.toBeNull();
    expect(result.current.reframeState.autoFramed).toBe(false);

    // Out-of-bounds server floats clamp cleanly into valid [0, 1] / [1, 4] bounds.
    vi.mocked(autoReframeCamera).mockResolvedValueOnce({
      camera_id: "cam-a",
      aspect: "4:5",
      cx: 1.7,
      cy: -0.2,
      zoom: 6,
      source: "fallback",
      pixel_crop: { x: 0, y: 0, width: 1080, height: 1080 },
      sampled_frames: 3,
      face_frames: 0,
      face_count_median: 0,
      split_recommended: false,
      outlier_count: 0,
      confidence: 0,
      applied: true,
    });
    await act(async () => {
      await result.current.stepReframe({ type: "auto_frame_face" });
    });
    expect(result.current.reframeState).toEqual({
      aspectRatio: "16:9",
      focalX: 1,
      focalY: 0,
      zoom: 4,
      autoFramed: true,
      isDirty: true,
    });

    await act(async () => {
      await result.current.refresh();
    });
    expect(result.current.lastAutoReframe).toBeNull();
    expect(result.current.lastReframe).toBeNull();
  });

  it("hydrates framing_default per camera on load/refresh and patches snapshot on setCameraReframe/reset/autoReframe", async () => {
    vi.mocked(fetchVideoCameras)
      .mockResolvedValueOnce({
        visible: true,
        cameras: [
          videoCamera({
            camera_id: "cam-a",
            label: "Host",
            framing_default: { aspect: "9:16", cx: 0.35, cy: 0.4, zoom: 1.5 },
            media: [videoCameraMedia({ synced: true })],
          }),
          videoCamera({
            camera_id: "cam-b",
            label: "Guest",
            framing_default: { aspect: "1:1", cx: 0.6, cy: 0.5, zoom: 2 },
            media: [
              videoCameraMedia({
                media_id: "m-b",
                quick_fp: "fp-cam-b",
                synced: true,
              }),
            ],
          }),
        ],
      })
      .mockResolvedValueOnce({
        visible: true,
        cameras: [
          videoCamera({
            camera_id: "cam-a",
            label: "Host",
            framing_default: { aspect: "16:9", cx: 0.25, cy: 0.5, zoom: 2 },
            media: [videoCameraMedia({ synced: true })],
          }),
        ],
      });
    vi.mocked(autoReframeCamera).mockResolvedValueOnce({
      camera_id: "cam-a",
      aspect: "9:16",
      cx: 0.42,
      cy: 0.38,
      zoom: 1.75,
      source: "yunet",
      pixel_crop: { x: 100, y: 20, width: 608, height: 1080 },
      sampled_frames: 5,
      face_frames: 5,
      face_count_median: 1,
      split_recommended: false,
      outlier_count: 0,
      confidence: 0.95,
      applied: true,
    });

    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));

    expect(result.current.reframeState).toEqual({
      aspectRatio: "9:16",
      focalX: 0.35,
      focalY: 0.4,
      zoom: 1.5,
      autoFramed: false,
      isDirty: true,
    });

    act(() => result.current.selectCamera("cam-b"));
    expect(result.current.reframeState).toEqual({
      aspectRatio: "1:1",
      focalX: 0.6,
      focalY: 0.5,
      zoom: 2,
      autoFramed: false,
      isDirty: true,
    });

    // Reset on cam-b patches snapshot camera framing_default to null.
    await act(async () => {
      await result.current.stepReframe({ type: "reset" });
    });
    expect(result.current.cameras[1]?.framing_default).toBeNull();
    expect(result.current.reframeState.isDirty).toBe(false);

    // Back to cam-a, run auto_frame_face -> patches snapshot camera framing_default.
    act(() => result.current.selectCamera("cam-a"));
    await act(async () => {
      await result.current.stepReframe({ type: "auto_frame_face" });
    });
    expect(result.current.cameras[0]?.framing_default).toEqual({
      aspect: "9:16",
      cx: 0.42,
      cy: 0.38,
      zoom: 1.75,
    });

    // refresh() drops local override and hydrates fresh server framing_default.
    await act(async () => {
      await result.current.refresh();
    });
    expect(result.current.reframeState).toEqual({
      aspectRatio: "16:9",
      focalX: 0.25,
      focalY: 0.5,
      zoom: 2,
      autoFramed: false,
      isDirty: true,
    });
  });

  it("initializes reloadEpoch at 0 and increments it on each refresh()", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          media: [videoCameraMedia({ synced: true })],
        }),
      ],
    });
    vi.mocked(fetchVideoManifest).mockResolvedValue(videoManifest());

    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.reloadEpoch).toBe(0);

    await act(async () => {
      await result.current.refresh();
    });
    expect(result.current.reloadEpoch).toBe(1);

    await act(async () => {
      await result.current.refresh();
    });
    expect(result.current.reloadEpoch).toBe(2);
  });
});
