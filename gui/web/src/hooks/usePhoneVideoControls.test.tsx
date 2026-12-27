import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  autoReframeCamera,
  fetchCameraTimelines,
  fetchVideoCameras,
  fetchVideoManifest,
  fetchVideoPrepare,
  type ShowPictureRow,
  startVideoPrepare,
  submitDocumentCommand,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { programCamera } from "../test/programFixtures";
import {
  cutTimeline,
  showTimelines,
  videoCamera,
  videoCameraMedia,
  videoManifest,
  videoPrepareRow,
} from "../test/videoMonitorFixtures";
import {
  autoReframeResult,
  faceModelMissing,
  moveProgram,
  pictureHost,
  showEpisode,
  shownProgram,
} from "../test/videoReframeFixtures";
import { ApiError } from "../utils/apiError";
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
  submitDocumentCommand: vi.fn(),
}));

const PROJECT_A = "/episodes/ep-a/episode.sharecut";
const PROJECT_B = "/episodes/ep-b/episode.sharecut";

const HOST_ONLY: readonly ShowPictureRow[] = [[0, 60, "cam-a", []]];

const announceStatus = vi.fn();
const sentFraming = () =>
  vi.mocked(submitDocumentCommand).mock.lastCall?.slice(0, 3);

describe("usePhoneVideoControls", () => {
  beforeEach(() => {
    window.localStorage.clear();
    showEpisode(PROJECT_A);
    useDawStore.setState({ announceStatus });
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
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines({}, HOST_ONLY),
    );
    vi.mocked(fetchVideoManifest).mockImplementation(async (_p, fp) =>
      videoManifest({ quick_fp: fp }),
    );
    vi.mocked(submitDocumentCommand).mockImplementation(pictureHost);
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

  it("enforces 360p mobile tier, blanks label fallback, and saves WireReframeAspect only", async () => {
    const { result } = renderHook(() =>
      usePhoneVideoControls({
        enabled: true,
        projectPath: PROJECT_A,
      }),
    );

    await waitFor(() => {
      expect(result.current.visible).toBe(true);
      expect(result.current.activeManifest).not.toBeNull();
    });
    expect(result.current.tierDecision.tier).toBe("proxy_360p");
    expect(result.current.angleTiles[0]?.label).toBe("Camera 1");
    expect(
      result.current.reframeButtons.some((btn) => btn.label === "4:5"),
    ).toBe(false);

    act(() => result.current.setAspect("9:16"));
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    await act(async () => {
      await result.current.stepReframe({ type: "zoom_in" });
    });
    expect(sentFraming()).toEqual([
      PROJECT_A,
      "SetCameraFraming",
      {
        camera_id: "cam-a",
        framing: { aspect: "9:16", cx: 0.5, cy: 0.5, zoom: 1.25 },
      },
    ]);
    expect(announceStatus).toHaveBeenLastCalledWith(
      "Crop at 50% across, 50% down, zoom 1.25x",
      { undo: useDawStore.getState().project?.history.head_id },
    );

    await act(async () => {
      await result.current.stepReframe({ type: "reset" });
    });
    expect(sentFraming()?.[2]).toEqual({
      camera_id: "cam-a",
      clear: "9:16",
    });
    expect(announceStatus).toHaveBeenLastCalledWith(
      "Cleared camera framing",
      expect.objectContaining({ undo: expect.any(String) }),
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

    vi.mocked(submitDocumentCommand).mockRejectedValueOnce(
      new Error("Save failed"),
    );
    await act(async () => {
      await result.current.stepReframe({ type: "reset" });
    });
    expect(result.current.error).toBe("Save failed");
    expect(result.current.reframeState.zoom).toBe(1.25);
    expect(result.current.reframeState.isDirty).toBe(true);

    act(() => {
      result.current.selectCamera("cam-b");
    });
    expect(result.current.reframeState.zoom).toBe(1);

    await act(async () => {
      await result.current.stepReframe({
        type: "nudge_pan",
        direction: "left",
      });
    });
    expect(sentFraming()?.[2]).toEqual({
      camera_id: "cam-b",
      framing: { aspect: "16:9", cx: 0.45, cy: 0.5, zoom: 1 },
    });

    act(() => {
      result.current.selectCamera("cam-a");
    });
    expect(result.current.reframeState.zoom).toBe(1.25);
  });

  it("handles control chars in labels, and prefers synced default camera", async () => {
    showEpisode(PROJECT_A, {
      cameras: [
        programCamera("cam-unsynced", { synced: false }),
        programCamera("cam-synced"),
      ],
      shots: [],
    });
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
      }),
    );

    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });
    expect(result.current.activeCameraId).toBe("cam-synced");
    expect(result.current.angleTiles[0]?.label).toBe("Unsynced");
    expect(result.current.angleTiles[1]?.label).toBe("Guest cam");

    act(() => {
      result.current.selectCamera("cam-unsynced");
    });
    expect(result.current.activeCameraId).toBe("cam-synced");
  });

  it("isolates inflight reframe errors and the preview size across project switches", async () => {
    let rejectReframe!: (err: Error) => void;
    vi.mocked(submitDocumentCommand).mockImplementation(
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
    });

    let pendingPromise!: Promise<void>;
    act(() => {
      pendingPromise = result.current.stepReframe({ type: "zoom_in" });
    });
    expect(result.current.busy).toBe(true);

    rerender({ path: PROJECT_B });
    expect(result.current.busy).toBe(false);
    expect(result.current.monitorSize).toBe("mini");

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
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines({ "cam-a": cutTimeline() }, HOST_ONLY),
    );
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
    // The next one is there before the show gets to it.
    await waitFor(() =>
      expect(result.current.activeEntry?.nextFile?.manifest?.quick_fp).toBe(
        "fp-cam-a-2",
      ),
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

  it("offers a missing face model, and keeps the crop when there is no face", async () => {
    vi.mocked(autoReframeCamera)
      .mockRejectedValueOnce(faceModelMissing())
      .mockResolvedValue(
        autoReframeResult({ source: "fallback", face_frames: 0 }),
      );
    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    await act(() => result.current.stepReframe({ type: "auto_frame_face" }));
    expect(result.current.error).toBeNull();
    expect(result.current.faceModelAsk?.model.id).toBe("video-faces");

    await act(async () => result.current.faceModelAsk?.again());
    expect(result.current.faceModelAsk).toBeNull();
    expect(sentFraming()).toBeUndefined();
    expect(result.current.lastAutoReframe?.source).toBe("fallback");
    expect(announceStatus).toHaveBeenCalledExactlyOnceWith(
      "Found no clear face, so the crop stays as it is.",
      { toast: false },
    );

    await act(() =>
      result.current.stepReframe({ type: "nudge_pan", direction: "right" }),
    );
    expect(result.current.lastAutoReframe).toBeNull();
  });

  it("leaves a crop that changed while the face model came", async () => {
    vi.mocked(autoReframeCamera).mockRejectedValue(faceModelMissing());
    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    await act(() => result.current.stepReframe({ type: "auto_frame_face" }));
    await act(() =>
      result.current.stepReframe({ type: "nudge_pan", direction: "right" }),
    );
    await act(async () => result.current.faceModelAsk?.again());
    expect(result.current.faceModelAsk).toBeNull();
    expect(autoReframeCamera).toHaveBeenCalledOnce();

    // An ask is for the shape on screen.
    await act(() => result.current.stepReframe({ type: "auto_frame_face" }));
    expect(result.current.faceModelAsk).not.toBeNull();
    act(() => result.current.setAspect("1:1"));
    expect(result.current.faceModelAsk).toBeNull();
  });

  it("keeps a crop set elsewhere while an auto-frame ran, and says so", async () => {
    vi.mocked(autoReframeCamera).mockResolvedValueOnce(
      autoReframeResult({ aspect: "16:9", cx: 0.36, cy: 0.42, zoom: 1.5 }),
    );
    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    vi.mocked(submitDocumentCommand).mockRejectedValueOnce(
      new ApiError("The crop was changed.", "crop_changed", 409),
    );
    await act(() => result.current.stepReframe({ type: "auto_frame_face" }));
    // Else the command queue files it under Needs attention.
    expect(vi.mocked(submitDocumentCommand).mock.lastCall?.[3]).toEqual({
      refusalInline: "crop_changed",
    });
    expect(result.current.error).toBeNull();
    expect(result.current.reframeState.focalX).toBe(0.5);
    expect(announceStatus).toHaveBeenCalledExactlyOnceWith(
      "Found a face in 22 of 24 frames. The crop changed meanwhile, so the newer one stays.",
      { toast: false },
    );
  });

  it("saves the auto frame it computed and drops its label once the crop moves on", async () => {
    vi.mocked(autoReframeCamera).mockResolvedValueOnce(
      autoReframeResult({ aspect: "16:9", cx: 0.36, cy: 0.42, zoom: 1.5 }),
    );
    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    const step = (action: Parameters<typeof result.current.stepReframe>[0]) =>
      act(() => result.current.stepReframe(action));

    await step({ type: "auto_frame_face" });
    expect(autoReframeCamera).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        cameraId: "cam-a",
        aspect: "16:9",
      }),
    );
    const box = { aspect: "16:9", cx: 0.36, cy: 0.42, zoom: 1.5 };
    expect(sentFraming()?.[2]).toEqual({
      camera_id: "cam-a",
      framing: box,
      instead_of: { aspect: "16:9", cx: 0.5, cy: 0.5, zoom: 1 },
    });
    expect(result.current.reframeState).toEqual({
      aspectRatio: "16:9",
      focalX: 0.36,
      focalY: 0.42,
      zoom: 1.5,
      whole: false,
      autoFramed: true,
      isDirty: true,
    });
    expect(result.current.lastAutoReframe?.face_frames).toBe(22);
    expect(announceStatus).toHaveBeenCalledExactlyOnceWith(
      "Found a face in 22 of 24 frames. Crop at 36% across, 42% down, zoom 1.5x",
      expect.objectContaining({ undo: expect.any(String) }),
    );

    vi.mocked(autoReframeCamera).mockRejectedValueOnce(
      new Error("Detector offline"),
    );
    await step({ type: "auto_frame_face" });
    expect(result.current.error).toBe("Detector offline");
    expect(result.current.lastAutoReframe).not.toBeNull();

    await step({ type: "nudge_pan", direction: "right" });
    expect(result.current.lastAutoReframe).toBeNull();
    expect(result.current.reframeState.autoFramed).toBe(false);

    // Numbers out of range are brought into range before they are saved.
    vi.mocked(autoReframeCamera).mockResolvedValueOnce(
      autoReframeResult({ aspect: "16:9", cx: 1.7, cy: -0.2, zoom: 6 }),
    );
    await step({ type: "auto_frame_face" });
    expect(sentFraming()?.[2]).toEqual({
      camera_id: "cam-a",
      framing: { aspect: "16:9", cx: 1, cy: 0, zoom: 4 },
      instead_of: { aspect: "16:9", cx: 0.41, cy: 0.42, zoom: 1.5 },
    });
    expect(result.current.reframeState.autoFramed).toBe(true);
    await act(() => result.current.refresh());
    expect(result.current.lastAutoReframe).toBeNull();
  });

  it("frames the shape on screen, and leaves the crop of another shape alone", async () => {
    const upright = { aspect: "9:16", cx: 0.4, cy: 0.5, zoom: 2 } as const;
    showEpisode(PROJECT_A, {
      cameras: [programCamera("cam-a", { framing: [upright] })],
    });
    vi.mocked(autoReframeCamera).mockImplementation(async ({ aspect }) =>
      autoReframeResult({ aspect, cx: 0.3, cy: 0.5, zoom: 1.5 }),
    );
    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.activeCameraId).toBe("cam-a"));
    const step = (action: Parameters<typeof result.current.stepReframe>[0]) =>
      act(() => result.current.stepReframe(action));
    const saved = () => shownProgram().cameras[0]?.framing;

    // The wide show looks where the upright crop does, without its zoom.
    expect(result.current.reframeState).toMatchObject({
      aspectRatio: "16:9",
      focalX: 0.4,
      zoom: 1,
    });
    const reset = () => result.current.reframeButtons.at(-1);
    expect(reset()).toMatchObject({ id: "reset", disabled: true });
    await step({ type: "zoom_in" });
    expect(saved()).toEqual([
      upright,
      { aspect: "16:9", cx: 0.4, cy: 0.5, zoom: 1.25 },
    ]);
    expect(reset()).toMatchObject({ disabled: false });
    await step({ type: "auto_frame_face" });
    expect(vi.mocked(autoReframeCamera).mock.lastCall?.[0].aspect).toBe("16:9");
    expect(saved()?.[1]).toEqual({
      aspect: "16:9",
      cx: 0.3,
      cy: 0.5,
      zoom: 1.5,
    });
    await step({ type: "reset" });
    expect(saved()).toEqual([upright]);

    act(() => result.current.setAspect("9:16"));
    expect(result.current.reframeState).toMatchObject({
      aspectRatio: "9:16",
      zoom: 2,
    });
    expect(result.current.showFrame?.framePlan.aspectRatio).toBe("9:16");
  });

  it("keeps the newer list of previews when an older answer comes last", async () => {
    let answerFirst!: (manifest: ReturnType<typeof videoManifest>) => void;
    vi.mocked(fetchVideoManifest).mockReturnValueOnce(
      new Promise((resolve) => {
        answerFirst = resolve;
      }),
    );
    vi.mocked(fetchVideoManifest).mockResolvedValue(
      videoManifest({ dropped: 2 }),
    );
    vi.mocked(startVideoPrepare).mockResolvedValue([videoPrepareRow()]);
    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    const shown = () => result.current.activeManifest?.dropped;
    await waitFor(() => expect(shown()).toBe(2));
    await act(async () => answerFirst(videoManifest({ dropped: 0 })));
    expect(shown()).toBe(2);
  });

  it("shows each camera's saved framing and follows Undo and other windows", async () => {
    const [camA, camB] = shownProgram().cameras;
    if (!camA || !camB) throw new Error("Two cameras expected.");
    const square = { aspect: "1:1", cx: 0.6, cy: 0.5, zoom: 2 } as const;
    const frame = (framing: typeof camA.framing) =>
      moveProgram({
        cameras: [
          { ...camA, framing },
          { ...camB, framing: [square] },
        ],
      });
    frame([{ aspect: "16:9", cx: 0.35, cy: 0.4, zoom: 1.5 }]);
    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.reframeState).toMatchObject({
      focalX: 0.35,
      zoom: 1.5,
    });
    act(() => {
      frame([{ aspect: "16:9", cx: 0.25, cy: 0.5, zoom: 2 }]);
    });
    expect(result.current.reframeState).toMatchObject({
      focalX: 0.25,
      zoom: 2,
    });
    act(() => {
      frame([]);
    });
    expect(result.current.reframeState).toMatchObject({ focalX: 0.5, zoom: 1 });
    expect(result.current.reframeButtons.at(-1)).toMatchObject({
      id: "reset",
      disabled: true,
    });
    act(() => {
      result.current.selectCamera("cam-b");
      result.current.setAspect("1:1");
    });
    expect(result.current.reframeState.zoom).toBe(2);
    expect(fetchVideoCameras).toHaveBeenCalledOnce();
  });

  it("builds each offline tap on the one before and lets go when the Program moves", async () => {
    vi.mocked(submitDocumentCommand).mockResolvedValue({ queued: true });
    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    await act(() => result.current.stepReframe({ type: "zoom_in" }));
    await act(() => result.current.stepReframe({ type: "zoom_in" }));
    expect(sentFraming()?.[2]).toMatchObject({ framing: { zoom: 1.5 } });
    expect(result.current.reframeState.zoom).toBe(1.5);
    expect(announceStatus).toHaveBeenLastCalledWith(
      "Framing change queued. Reconnect to send it.",
    );
    expect(result.current.error).toBeNull();
    expect(fetchVideoCameras).toHaveBeenCalledOnce();
    act(() => {
      moveProgram({ summary: "Moved" });
    });
    expect(result.current.reframeState.zoom).toBe(1);
  });

  it("keeps the toast and Undo when the history head moves before the reply", async () => {
    let answer!: (reply: Record<string, unknown>) => void;
    vi.mocked(submitDocumentCommand).mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const { result } = renderHook(() =>
      usePhoneVideoControls({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    let saving!: Promise<void>;
    act(() => {
      saving = result.current.stepReframe({ type: "zoom_in" });
    });
    let head = "";
    act(() => {
      head = moveProgram({});
    });
    await act(async () => {
      answer({
        command: { payload: { result: { changed: true } } },
        history_head_id: head,
      });
      await saving;
    });
    expect(announceStatus).toHaveBeenCalledExactlyOnceWith(
      "Crop at 50% across, 50% down, zoom 1.25x",
      { undo: head },
    );
    expect(result.current.busy).toBe(false);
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
