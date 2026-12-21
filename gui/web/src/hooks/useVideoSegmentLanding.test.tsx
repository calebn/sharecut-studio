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

  it("loads cameras and continuity, supports camera switching, transport preview, and reclaim check", async () => {
    const camA = videoCamera({ camera_id: "cam-a", label: "   " });
    const camB = videoCamera({ camera_id: "cam-b", label: "Guest B" });
    vi.spyOn(api, "fetchVideoCameras").mockResolvedValue({
      visible: true,
      cameras: [camA, camB],
    });
    const contSpy = vi
      .spyOn(api, "fetchCameraSegmentContinuity")
      .mockImplementation(async ({ cameraId }) => makeContinuity(cameraId));
    const transportSpy = vi
      .spyOn(api, "selectSegmentLandingTransport")
      .mockResolvedValue({
        transport: "hold_on_device",
        allowed_to_send: false,
        hold_bytes_on_device: true,
        notice_code: "relay_pair_refused",
        guest_message: "Direct connection required.",
        host_notice: "Relay ICE pair refused; holding segment on device.",
        local_candidate_type: "relay",
        remote_candidate_type: "srflx",
      });
    const reclaimSpy = vi
      .spyOn(api, "evaluateCameraSegmentReclaim")
      .mockResolvedValue({
        take_id: "take-1",
        camera_id: "cam-b",
        segment_index: 0,
        reclaimable: false,
        reclaimable_bytes: 0,
        blocking_reasons: ["missing_file_ack", "sha256_unverified"],
        host_landed: true,
        sha256_verified: false,
        sync_row_recorded: true,
        landed_media_id: "cam-b-m0",
      });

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

    act(() => {
      result.current.updateTransportDraft({ relayPairDetected: true });
    });
    await act(async () => {
      await result.current.checkTransport();
    });
    expect(transportSpy).toHaveBeenCalledTimes(1);
    expect(result.current.transportResult?.notice_code).toBe(
      "relay_pair_refused",
    );

    await act(async () => {
      await result.current.checkReclaim();
    });
    expect(reclaimSpy).toHaveBeenCalledWith(
      expect.objectContaining({
        cameraId: "cam-b",
        takeId: "take-1",
        segmentIndex: 0,
      }),
    );
    expect(result.current.reclaimResult?.blocking_reasons).toEqual([
      "missing_file_ack",
      "sha256_unverified",
    ]);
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

  it("isolates state across project switches and swallows aborted in-flight mutations", async () => {
    vi.spyOn(api, "fetchVideoCameras").mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a" })],
    });
    vi.spyOn(api, "fetchCameraSegmentContinuity").mockImplementation(
      async ({ cameraId }) => makeContinuity(cameraId),
    );
    let rejectStale: (err: Error) => void = () => {};
    vi.spyOn(api, "selectSegmentLandingTransport").mockImplementation(
      () =>
        new Promise((_, reject) => {
          rejectStale = reject;
        }),
    );

    const { result, rerender } = renderHook(
      (props: { readonly path: string }) =>
        useVideoSegmentLanding({ enabled: true, projectPath: props.path }),
      { initialProps: { path: PROJECT_A } },
    );
    await waitFor(() => expect(result.current.visible).toBe(true));

    let pendingAction: Promise<void> | undefined;
    act(() => {
      pendingAction = result.current.checkTransport();
    });
    expect(result.current.busy).toBe(true);

    rerender({ path: PROJECT_B });
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.error).toBeNull();
    expect(result.current.busy).toBe(false);

    const abortErr = new Error("Aborted");
    abortErr.name = "AbortError";
    rejectStale(abortErr);
    await act(async () => {
      await pendingAction;
    });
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
    expect(result.current.reclaimDraft.takeId).toBe("take-1");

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
