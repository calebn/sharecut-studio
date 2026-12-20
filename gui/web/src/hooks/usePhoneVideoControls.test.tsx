import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchVideoCameras, setCameraReframe } from "../api";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import { usePhoneVideoControls } from "./usePhoneVideoControls";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoCameras: vi.fn(),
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
          media: [videoCameraMedia({ media_id: "m-b", synced: true })],
        }),
      ],
    });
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
});
