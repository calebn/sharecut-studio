import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { deferred } from "../test/deferred";
import { videoCamera } from "../test/videoMonitorFixtures";
import { ApiError } from "../utils/apiError";
import { useVideoSegmentLanding } from "./useVideoSegmentLanding";

const PROJECT_A = "/episodes/ep-a/episode.sharecut";
const PROJECT_B = "/episodes/ep-b/episode.sharecut";

function makeContinuity(cameraId: string, visible = true) {
  return {
    visible,
    take_id: "take-1",
    camera_id: cameraId,
    spans: [
      {
        segment_index: 0,
        media_id: `${cameraId}-m0`,
        rung_id: "4k30",
        width: 3840,
        height: 2160,
        fps: 30,
        timeline_start_sec: 0,
        timeline_end_sec: 300,
        is_rung_transition: false,
        gap_before_sec: 0,
      },
      {
        segment_index: 1,
        media_id: `${cameraId}-m1`,
        rung_id: "1080p30",
        width: 1920,
        height: 1080,
        fps: 30,
        timeline_start_sec: 300,
        timeline_end_sec: 605,
        is_rung_transition: true,
        gap_before_sec: 5,
      },
    ],
    rung_sequence: ["4k30", "1080p30"],
    rung_transition_count: 1,
    missing_segment_indices: [2],
    has_gaps: true,
    total_playable_duration_sec: 600,
    remux_required: false,
  };
}

describe("useVideoSegmentLanding", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("issues zero requests when disabled or projectPath is blank, and enforces visible === false", async () => {
    const camSpy = vi.spyOn(api, "fetchVideoCameras");
    const contSpy = vi.spyOn(api, "fetchCameraSegmentContinuity");

    const { result: off } = renderHook(() =>
      useVideoSegmentLanding({ enabled: false, projectPath: PROJECT_A }),
    );
    expect(off.current.visible).toBe(false);
    expect(off.current.loading).toBe(false);
    expect(camSpy).not.toHaveBeenCalled();

    camSpy.mockResolvedValueOnce({ visible: false, cameras: [] });
    const { result: audioOnly } = renderHook(() =>
      useVideoSegmentLanding({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(audioOnly.current.loading).toBe(false));
    expect(audioOnly.current.visible).toBe(false);
    expect(contSpy).not.toHaveBeenCalled();
  });

  it("loads cameras and continuity and supports camera switching", async () => {
    const camA = videoCamera({ camera_id: "cam-a", label: "   " });
    const camB = videoCamera({ camera_id: "cam-b", label: "Guest B" });
    vi.spyOn(api, "fetchVideoCameras").mockResolvedValue({
      visible: true,
      cameras: [camA, camB],
    });
    const contSpy = vi
      .spyOn(api, "fetchCameraSegmentContinuity")
      .mockImplementation(async ({ cameraId }) => makeContinuity(cameraId));

    const { result } = renderHook(() =>
      useVideoSegmentLanding({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.selectedCameraId).toBe("cam-a");
    expect(result.current.continuity?.has_gaps).toBe(true);
    expect(result.current.continuity?.missing_segment_indices).toEqual([2]);

    act(() => {
      result.current.selectCamera("cam-b");
    });
    await waitFor(() => expect(result.current.selectedCameraId).toBe("cam-b"));
    expect(contSpy).toHaveBeenLastCalledWith(
      expect.objectContaining({ cameraId: "cam-b" }),
    );
  });

  it("syncs initialCameraId and onSelectCamera without clobbering manual selection on parent echo", async () => {
    const camA = videoCamera({ camera_id: "cam-a", label: "Cam A" });
    const camB = videoCamera({ camera_id: "cam-b", label: "Cam B" });
    vi.spyOn(api, "fetchVideoCameras").mockResolvedValue({
      visible: true,
      cameras: [camA, camB],
    });
    vi.spyOn(api, "fetchCameraSegmentContinuity").mockImplementation(
      async ({ cameraId }) => makeContinuity(cameraId),
    );
    const onSelectCamera = vi.fn();

    const { result, rerender } = renderHook(
      (props: {
        readonly path: string;
        readonly initialCameraId: string | null;
      }) =>
        useVideoSegmentLanding({
          enabled: true,
          projectPath: props.path,
          initialCameraId: props.initialCameraId,
          onSelectCamera,
        }),
      { initialProps: { path: PROJECT_A, initialCameraId: "cam-b" } },
    );
    await waitFor(() => expect(result.current.selectedCameraId).toBe("cam-b"));

    act(() => {
      result.current.selectCamera("cam-a");
    });
    expect(onSelectCamera).toHaveBeenCalledWith("cam-a");
    await waitFor(() => expect(result.current.selectedCameraId).toBe("cam-a"));

    // Parent echoing the user's own selection does not reset or stall manual choice.
    rerender({ path: PROJECT_A, initialCameraId: "cam-a" });
    expect(result.current.selectedCameraId).toBe("cam-a");

    // External parent update switches selection cleanly.
    rerender({ path: PROJECT_A, initialCameraId: "cam-b" });
    await waitFor(() => expect(result.current.selectedCameraId).toBe("cam-b"));

    // Switching projects resets to the new project's initialCameraId.
    rerender({ path: PROJECT_B, initialCameraId: "cam-a" });
    await waitFor(() => expect(result.current.selectedCameraId).toBe("cam-a"));
  });

  it("isolates state across project switches and drops a stale project's late continuity", async () => {
    vi.spyOn(api, "fetchVideoCameras").mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a" })],
    });
    const projectAPending =
      deferred<Awaited<ReturnType<typeof api.fetchCameraSegmentContinuity>>>();
    let projectASignal: AbortSignal | undefined;
    vi.spyOn(api, "fetchCameraSegmentContinuity").mockImplementation(
      ({ projectPath, cameraId, signal }) => {
        if (projectPath === PROJECT_A) {
          projectASignal = signal;
          return projectAPending.promise;
        }
        return Promise.resolve({
          ...makeContinuity(cameraId),
          take_id: "take-b",
        });
      },
    );

    const { result, rerender } = renderHook(
      (props: { readonly path: string }) =>
        useVideoSegmentLanding({ enabled: true, projectPath: props.path }),
      { initialProps: { path: PROJECT_A } },
    );
    await waitFor(() => expect(projectASignal).toBeDefined());

    rerender({ path: PROJECT_B });
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(projectASignal?.aborted).toBe(true);
    expect(result.current.continuity?.take_id).toBe("take-b");

    await act(async () => {
      projectAPending.resolve(makeContinuity("cam-a"));
      await Promise.resolve();
    });
    expect(result.current.continuity?.take_id).toBe("take-b");
    expect(result.current.error).toBeNull();
  });

  it("treats 0-segment HTTP 400 invalid_arguments cleanly and isolates camera-switch continuity failures", async () => {
    vi.spyOn(api, "fetchVideoCameras").mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({ camera_id: "cam-a", label: "Cam A" }),
        videoCamera({ camera_id: "cam-b", label: "Cam B" }),
      ],
    });
    const contSpy = vi
      .spyOn(api, "fetchCameraSegmentContinuity")
      .mockRejectedValueOnce(
        new ApiError(
          "Camera 'cam-a' has no landed segments.",
          "invalid_arguments",
          400,
        ),
      )
      .mockRejectedValueOnce(
        new ApiError(
          "Camera has segments from multiple takes; pass take_id explicitly.",
          "invalid_arguments",
          400,
        ),
      );

    const { result } = renderHook(() =>
      useVideoSegmentLanding({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.selectedCameraId).toBe("cam-a");
    expect(result.current.error).toBeNull();
    expect(result.current.continuity?.spans).toEqual([]);

    act(() => {
      result.current.selectCamera("cam-a");
    });
    expect(contSpy).toHaveBeenCalledTimes(1);

    act(() => {
      result.current.selectCamera("cam-b");
    });
    await waitFor(() => expect(result.current.selectedCameraId).toBe("cam-b"));
    expect(result.current.continuity).toBeNull();
    expect(result.current.error).toMatch(/multiple takes/i);
  });

  it("cancels an in-flight camera switch when selecting back to the previous settled camera", async () => {
    const camA = videoCamera({ camera_id: "cam-a", label: "Cam A" });
    const camB = videoCamera({ camera_id: "cam-b", label: "Cam B" });
    vi.spyOn(api, "fetchVideoCameras").mockResolvedValue({
      visible: true,
      cameras: [camA, camB],
    });
    const camBPending =
      deferred<Awaited<ReturnType<typeof api.fetchCameraSegmentContinuity>>>();
    let camBSignal: AbortSignal | undefined;
    const contSpy = vi
      .spyOn(api, "fetchCameraSegmentContinuity")
      .mockImplementation(({ cameraId, signal }) => {
        if (cameraId === "cam-b") {
          camBSignal = signal;
          return camBPending.promise;
        }
        return Promise.resolve(makeContinuity(cameraId));
      });

    const { result } = renderHook(() =>
      useVideoSegmentLanding({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.selectedCameraId).toBe("cam-a"));

    // Start switching to cam-b (still pending), then immediately click back to cam-a
    act(() => {
      result.current.selectCamera("cam-b");
    });
    await waitFor(() => expect(camBSignal).toBeDefined());
    expect(camBSignal?.aborted).toBe(false);

    act(() => {
      result.current.selectCamera("cam-a");
    });
    await waitFor(() => expect(camBSignal?.aborted).toBe(true));

    await act(async () => {
      camBPending.resolve(makeContinuity("cam-b"));
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.selectedCameraId).toBe("cam-a");
    expect(result.current.continuity?.camera_id).toBe("cam-a");
    expect(contSpy).toHaveBeenLastCalledWith(
      expect.objectContaining({ cameraId: "cam-a" }),
    );
  });
});
