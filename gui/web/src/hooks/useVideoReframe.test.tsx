import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  autoReframeCamera,
  fetchVideoCameras,
  renderVideoCaptions,
  submitDocumentCommand,
  type VideoCamerasSnapshot,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { programCamera } from "../test/programFixtures";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import {
  autoReframeResult,
  moveProgram,
  pictureHost,
  renderedCaptions,
  showEpisode,
  shownProgram,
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
    autoReframeCamera: vi.fn(),
    renderVideoCaptions: vi.fn(),
    submitDocumentCommand: vi.fn(),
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

const PATH = "/episodes/v.sharecut";
const announceStatus = vi.fn();

beforeEach(() => {
  showEpisode(PATH);
  useDawStore.setState({ announceStatus });
  vi.mocked(fetchVideoCameras).mockResolvedValue({
    visible: true,
    cameras: [videoCamera(), videoCamera({ camera_id: "cam-b" })],
  });
  vi.mocked(submitDocumentCommand).mockImplementation(pictureHost);
});

afterEach(() => {
  vi.resetAllMocks();
});

/** The open panel on `PATH`, once its cameras are read. */
async function openPanel() {
  const { result } = renderHook(() =>
    useVideoReframe({
      enabled: true,
      projectPath: PATH,
      shotIds: ["shot-1", "shot-2"],
    }),
  );
  await waitFor(() => expect(result.current.visible).toBe(true));
  return result;
}

const saveFraming = (cam: string, framing: unknown) =>
  moveProgram({
    cameras: shownProgram().cameras.map((row) =>
      row.id === cam ? { ...row, framing_default: framing as null } : row,
    ),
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

  it("saves and clears a camera framing in one command each, with Undo", async () => {
    const result = await openPanel();
    act(() => {
      result.current.nudgeCenter(0.1, -0.1);
      result.current.stepZoom(0.5);
    });
    const box = { aspect: "9:16", cx: 0.6, cy: 0.4, zoom: 1.5 };
    expect(result.current.framing).toEqual({ cx: 0.6, cy: 0.4, zoom: 1.5 });
    expect(
      result.current.cropBox.x + result.current.cropBox.w,
    ).toBeLessThanOrEqual(1);

    await act(() => result.current.saveCameraReframe());
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PATH,
      "SetCameraFraming",
      { camera_id: "cam-a", framing: box },
    );
    expect(announceStatus).toHaveBeenLastCalledWith("Saved camera framing", {
      undo: useDawStore.getState().project?.history.head_id,
    });

    await act(() => result.current.clearCameraReframe());
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PATH,
      "SetCameraFraming",
      { camera_id: "cam-a", clear: true },
    );
    expect(announceStatus).toHaveBeenLastCalledWith(
      "Cleared camera framing",
      expect.objectContaining({ undo: expect.any(String) }),
    );
    expect(result.current.framing).toEqual({ cx: 0.5, cy: 0.5, zoom: 1 });
  });

  it("saves and clears one aspect of a shot and shows what the shot holds", async () => {
    const result = await openPanel();
    act(() => {
      result.current.setSelectedShotId("shot-2");
      result.current.stepZoom(0.5);
    });
    expect(result.current.shotFraming).toBeNull();

    const box = { aspect: "9:16", cx: 0.5, cy: 0.5, zoom: 1.5 };
    await act(() => result.current.saveShotReframe());
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PATH,
      "SetShotFraming",
      { shot_id: "shot-2", framing: box },
    );
    expect(announceStatus).toHaveBeenLastCalledWith(
      "Saved shot framing. The shot is pinned.",
      expect.objectContaining({ undo: expect.any(String) }),
    );
    expect(result.current.shotFraming).toEqual(box);
    act(() => result.current.setAspect("1:1"));
    expect(result.current.shotFraming).toBeNull();

    act(() => result.current.setAspect("9:16"));
    await act(() => result.current.clearShotReframe());
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PATH,
      "SetShotFraming",
      { shot_id: "shot-2", clear: "9:16" },
    );
    expect(result.current.shotFraming).toBeNull();
    act(() => result.current.setSelectedShotId("shot-9"));
    expect(result.current.shotFraming).toBeUndefined();
  });

  it("previews an auto frame, saves an applied one, and lets go of it on Undo", async () => {
    vi.mocked(autoReframeCamera).mockResolvedValue(
      autoReframeResult({ cx: 0.44, cy: 0.38, zoom: 1.5 }),
    );
    const result = await openPanel();

    await act(() => result.current.runAutoReframe(false));
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    expect(result.current.framing).toEqual({ cx: 0.44, cy: 0.38, zoom: 1.5 });
    expect(result.current.autoResult?.face_frames).toBe(22);
    expect(result.current.autoApplied).toBe(false);

    await act(() => result.current.runAutoReframe(true));
    expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
      PATH,
      "SetCameraFraming",
      {
        camera_id: "cam-a",
        framing: { aspect: "9:16", cx: 0.44, cy: 0.38, zoom: 1.5 },
      },
    );
    expect(result.current.autoApplied).toBe(true);

    act(() => {
      saveFraming("cam-a", null);
    });
    expect(result.current.framing).toEqual({ cx: 0.5, cy: 0.5, zoom: 1 });
    expect(result.current.autoResult).toBeNull();
  });

  it("previews 4:5 and never saves it", async () => {
    vi.mocked(autoReframeCamera).mockResolvedValue(
      autoReframeResult({ aspect: "4:5" }),
    );
    const result = await openPanel();
    act(() => result.current.setAspect("4:5"));
    expect(result.current.wireAspectSupported).toBe(false);
    await act(async () => {
      await result.current.saveCameraReframe();
      await result.current.clearShotReframe();
      await result.current.runAutoReframe(true);
    });
    expect(autoReframeCamera).not.toHaveBeenCalled();
    await act(() => result.current.runAutoReframe(false));
    expect(autoReframeCamera).toHaveBeenCalledOnce();
    expect(result.current.autoResult).not.toBeNull();
    expect(submitDocumentCommand).not.toHaveBeenCalled();
  });

  it("shows Undo and another window's framing, and keeps only what was changed here", async () => {
    const result = await openPanel();
    act(() => result.current.nudgeCenter(0.1, 0));

    act(() => {
      saveFraming("cam-a", { aspect: "1:1", cx: 0.2, cy: 0.3, zoom: 2 });
    });
    expect(result.current.aspect).toBe("1:1");
    expect(result.current.framing).toEqual({ cx: 0.6, cy: 0.3, zoom: 2 });

    await act(() => result.current.saveCameraReframe());
    act(() => {
      saveFraming("cam-a", { aspect: "1:1", cx: 0.2, cy: 0.3, zoom: 2 });
    });
    expect(result.current.framing).toEqual({ cx: 0.2, cy: 0.3, zoom: 2 });
    expect(fetchVideoCameras).toHaveBeenCalledOnce();
  });

  it("follows the project again when a nudge is taken back", async () => {
    const result = await openPanel();
    act(() => {
      result.current.nudgeCenter(0.1, 0);
      result.current.nudgeCenter(-0.1, 0);
      result.current.setAspect("1:1");
      result.current.setAspect("9:16");
    });
    act(() => {
      saveFraming("cam-a", { aspect: "16:9", cx: 0.2, cy: 0.3, zoom: 2 });
    });
    expect(result.current.aspect).toBe("16:9");
    expect(result.current.framing).toEqual({ cx: 0.2, cy: 0.3, zoom: 2 });
  });

  it("keeps the toast and Undo when the history head moves before the reply", async () => {
    const reply = deferred<Record<string, unknown>>();
    vi.mocked(submitDocumentCommand).mockReturnValue(reply.promise);
    const result = await openPanel();
    let saving!: Promise<void>;
    act(() => {
      result.current.stepZoom(0.5);
    });
    act(() => {
      saving = result.current.saveCameraReframe();
    });
    let head = "";
    act(() => {
      head = saveFraming("cam-a", {
        aspect: "9:16",
        cx: 0.5,
        cy: 0.5,
        zoom: 1.5,
      });
    });
    expect(result.current.busy).toBe(true);
    await act(async () => {
      reply.resolve({
        command: { payload: { result: { changed: true } } },
        history_head_id: head,
      });
      await saving;
    });
    expect(result.current.busy).toBe(false);
    expect(announceStatus).toHaveBeenCalledExactlyOnceWith(
      "Saved camera framing",
      { undo: head },
    );
  });

  it("queues offline, shows the queued framing until the Program moves, and reads nothing", async () => {
    const result = await openPanel();
    vi.mocked(submitDocumentCommand).mockResolvedValue({ queued: true });
    act(() => result.current.stepZoom(0.5));
    await act(() => result.current.saveCameraReframe());
    expect(announceStatus).toHaveBeenCalledExactlyOnceWith(
      "Framing change queued. Reconnect to send it.",
    );
    expect(result.current.framing.zoom).toBe(1.5);

    act(() => result.current.stepCaptionsMaxLines(1));
    await act(() => result.current.saveCaptionsConfig());
    expect(announceStatus).toHaveBeenLastCalledWith(
      "Caption change queued. Reconnect to send it.",
    );
    expect(result.current.captions.maxLines).toBe(3);
    expect(result.current.error).toBeNull();
    expect(fetchVideoCameras).toHaveBeenCalledOnce();

    act(() => {
      saveFraming("cam-a", { aspect: "9:16", cx: 0.5, cy: 0.5, zoom: 1.5 });
    });
    act(() => {
      saveFraming("cam-a", null);
    });
    expect(result.current.framing.zoom).toBe(1);
    expect(result.current.captions.maxLines).toBe(2);
  });

  it("lets go of a queued crop on Undo, and keeps only what was nudged after it", async () => {
    const result = await openPanel();
    vi.mocked(submitDocumentCommand).mockResolvedValue({ queued: true });
    act(() => result.current.stepZoom(0.5));
    await act(() => result.current.saveCameraReframe());
    act(() => result.current.nudgeCenter(0.1, 0));
    expect(result.current.framing).toEqual({ cx: 0.6, cy: 0.5, zoom: 1.5 });

    act(() => {
      saveFraming("cam-a", null);
    });
    expect(result.current.framing).toEqual({ cx: 0.6, cy: 0.5, zoom: 1 });
  });

  it("is quiet when nothing changed and shows a refusal", async () => {
    const result = await openPanel();
    vi.mocked(submitDocumentCommand).mockResolvedValueOnce({
      command: { payload: { result: { changed: false } } },
    });
    await act(() => result.current.saveShotReframe());
    vi.mocked(submitDocumentCommand).mockRejectedValueOnce(
      new Error("No shot shot-1."),
    );
    await act(() => result.current.saveShotReframe());
    expect(result.current.error).toBe("No shot shot-1.");
    expect(announceStatus).not.toHaveBeenCalled();
  });

  it("sends only the caption settings that changed and follows the project for the rest", async () => {
    showEpisode(PATH, {
      captions: { enabled: false, style_id: "bold_gold", max_lines: 8 },
    });
    vi.mocked(renderVideoCaptions).mockResolvedValue(
      renderedCaptions({ fmt: "srt" }),
    );
    const result = await openPanel();
    expect(result.current.captions).toEqual({
      enabled: false,
      styleId: "bold_gold",
      maxLines: 4,
      fmt: "ass",
      highlightActiveWord: false,
    });
    await act(() => result.current.saveCaptionsConfig());
    expect(submitDocumentCommand).not.toHaveBeenCalled();

    act(() => {
      result.current.stepCaptionsMaxLines(-1);
      result.current.setCaptionsFormat("srt");
      result.current.setHighlightActiveWord(true);
    });
    act(() => {
      moveProgram({
        captions: { enabled: true, style_id: "bold", max_lines: 8 },
      });
    });
    expect(result.current.captions).toEqual({
      enabled: true,
      styleId: "bold",
      maxLines: 3,
      fmt: "srt",
      highlightActiveWord: true,
    });
    await act(() => result.current.saveCaptionsConfig());
    expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
      PATH,
      "SetCaptions",
      { max_lines: 3 },
    );
    expect(announceStatus).toHaveBeenLastCalledWith(
      "Saved caption settings",
      expect.objectContaining({ undo: expect.any(String) }),
    );
    expect(result.current.savedCaptions?.max_lines).toBe(3);

    act(() => {
      result.current.setCaptionsEnabled(false);
      result.current.setCaptionsStyleId("clean");
    });
    await act(() => result.current.saveCaptionsConfig());
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PATH,
      "SetCaptions",
      { enabled: false, style_id: "clean" },
    );
    await act(() => result.current.renderCaptions());
    expect(renderVideoCaptions).toHaveBeenCalledWith(
      expect.objectContaining({ fmt: "srt", highlightActiveWord: true }),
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

    const pendingAuto = deferred<ReturnType<typeof autoReframeResult>>();
    let mutationSignal: AbortSignal | undefined;
    vi.mocked(autoReframeCamera).mockImplementation((opts) => {
      mutationSignal = opts.signal;
      return pendingAuto.promise;
    });

    const { result, rerender } = renderHook(
      ({ path }: { path: string }) =>
        useVideoReframe({ enabled: true, projectPath: path }),
      { initialProps: { path: "/ep-b" } },
    );
    await waitFor(() => expect(result.current.visible).toBe(true));

    act(() => {
      void result.current.runAutoReframe(true);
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
    vi.mocked(submitDocumentCommand).mockRejectedValueOnce(
      new Error("Shot locked"),
    );
    await act(async () => {
      await result.current.saveShotReframe();
    });
    expect(result.current.error).toBe("Shot locked");

    await act(async () => {
      pendingAuto.resolve(autoReframeResult());
      await Promise.resolve();
    });
    // The crop computed for the project that was left is not saved.
    expect(submitDocumentCommand).toHaveBeenCalledOnce();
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

  it("starts each camera from its saved framing and keeps its own unsaved changes", async () => {
    showEpisode(PATH, {
      cameras: [
        programCamera("cam-a", {
          framing_default: { aspect: "16:9", cx: 0.35, cy: 0.4, zoom: 1.75 },
        }),
        programCamera("cam-b"),
      ],
    });
    const result = await openPanel();
    expect(result.current.aspect).toBe("16:9");
    expect(result.current.framing).toEqual({ cx: 0.35, cy: 0.4, zoom: 1.75 });

    act(() => {
      result.current.nudgeCenter(0.05, 0);
      result.current.setSelectedCameraId("cam-b");
    });
    expect(result.current.aspect).toBe("9:16");
    expect(result.current.framing).toEqual({ cx: 0.5, cy: 0.5, zoom: 1 });

    act(() => result.current.setSelectedCameraId("cam-a"));
    expect(result.current.framing).toEqual({ cx: 0.4, cy: 0.4, zoom: 1.75 });
    act(() => result.current.resetFraming());
    expect(result.current.framing).toEqual({ cx: 0.5, cy: 0.5, zoom: 1 });
    expect(submitDocumentCommand).not.toHaveBeenCalled();
  });

  it("tracks loading through refresh() after errors and across an overlapping refresh", async () => {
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
