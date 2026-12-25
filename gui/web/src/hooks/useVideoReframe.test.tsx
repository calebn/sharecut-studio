import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  autoReframeCamera,
  fetchCameraTimelines,
  fetchVideoCameras,
  renderVideoCaptions,
  submitDocumentCommand,
  undoHistory,
  type VideoCamerasSnapshot,
} from "../api";
import { clearRegisteredCommands, execute } from "../commands/execute";
import { registerHistoryCommands } from "../commands/history";
import { seekTransport } from "../commands/seek";
import { useDawStore } from "../state/dawStore";
import { trackEditSave } from "../state/documentSendOrder";
import { programCamera, programShot } from "../test/programFixtures";
import {
  cutTimeline,
  showTimelines,
  videoCamera,
  videoCameraMedia,
} from "../test/videoMonitorFixtures";
import {
  autoReframeResult,
  FACE_MODEL,
  faceModelMissing,
  moveProgram,
  pictureHost,
  renderedCaptions,
  showEpisode,
  shownProgram,
} from "../test/videoReframeFixtures";
import {
  clampNormalizedFrameBox,
  framingToNormalizedBox,
} from "../video/videoReframeMath";
import { useVideoReframe } from "./useVideoReframe";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    fetchVideoCameras: vi.fn(),
    fetchCameraTimelines: vi.fn(async () => ({ cameras: {}, picture: [] })),
    autoReframeCamera: vi.fn(),
    renderVideoCaptions: vi.fn(),
    submitDocumentCommand: vi.fn(),
    undoHistory: vi.fn(),
  };
});

vi.mock("../commands/seek", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../commands/seek")>()),
  seekTransport: vi.fn(async (sec: number) => {
    useDawStore.setState({ playheadSec: sec });
    return { status: "ok" };
  }),
}));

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
  useDawStore.setState({ announceStatus, playheadSec: 0 });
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
    }),
  );
  await waitFor(() => expect(result.current.visible).toBe(true));
  return result;
}

const saveFraming = (cam: string, framing: unknown) =>
  moveProgram({
    cameras: shownProgram().cameras.map((row) =>
      row.id === cam
        ? { ...row, framing: framing ? [framing as never] : [] }
        : row,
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
      { camera_id: "cam-a", clear: "9:16" },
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
      result.current.setSelectedCameraId("cam-b");
      result.current.setSelectedShotId("shot-2");
    });
    act(() => result.current.stepZoom(0.5));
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
    act(() => useDawStore.setState({ playheadSec: 0 }));
    act(() => result.current.setSelectedShotId("shot-9"));
    expect(result.current.selectedShotId).toBeNull();
    expect(result.current.shotFraming).toBeUndefined();
  });

  it("previews an auto frame, saves an applied one, and lets go of it on Undo", async () => {
    vi.mocked(autoReframeCamera).mockResolvedValue(
      autoReframeResult({ cx: 0.44, cy: 0.38, zoom: 1.5 }),
    );
    const result = await openPanel();

    await act(() => result.current.runAutoReframe(false));
    expect(vi.mocked(autoReframeCamera).mock.lastCall?.[0].shotId).toBe(
      result.current.playheadShot?.id,
    );
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    expect(result.current.framing).toEqual({ cx: 0.44, cy: 0.38, zoom: 1.5 });
    expect(result.current.autoResult?.face_frames).toBe(22);
    expect(result.current.autoApplied).toBe(false);

    await act(() => result.current.runAutoReframe(true));
    expect(vi.mocked(autoReframeCamera).mock.lastCall?.[0].shotId).toBeNull();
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

  it.each([
    [0, "Couldn't read this camera's video, so the crop stays as it is."],
    [5, "Found no clear face, so the crop stays as it is."],
  ])(
    "keeps the crop when %i sampled frames show no face",
    async (sampled_frames, said) => {
      vi.mocked(autoReframeCamera).mockResolvedValue(
        autoReframeResult({
          source: "fallback",
          cx: 0.5,
          cy: 0.5,
          zoom: 1,
          sampled_frames,
          face_frames: 0,
        }),
      );
      const result = await openPanel();
      act(() => {
        saveFraming("cam-a", { aspect: "9:16", cx: 0.3, cy: 0.4, zoom: 1.2 });
      });
      const before = result.current.framing;
      await act(() => result.current.runAutoReframe(true));
      expect(submitDocumentCommand).not.toHaveBeenCalled();
      expect(result.current.framing).toEqual(before);
      expect(result.current.autoResult?.source).toBe("fallback");
      expect(result.current.autoApplied).toBe(false);
      expect(announceStatus).toHaveBeenLastCalledWith(said, {
        toast: false,
        tone: sampled_frames > 0 ? undefined : "error",
      });
      act(() => result.current.nudgeCenter(0.1, 0));
      expect(result.current.autoResult).toBeNull();
    },
  );

  it("offers a missing face model once, and frames when it runs again", async () => {
    vi.mocked(autoReframeCamera)
      .mockRejectedValueOnce(faceModelMissing())
      .mockRejectedValueOnce(faceModelMissing())
      .mockResolvedValue(autoReframeResult());
    const result = await openPanel();
    await act(() => result.current.runAutoReframe(true));
    expect(result.current.error).toBeNull();
    expect(result.current.faceModelAsk?.model).toEqual(FACE_MODEL);

    await act(async () => result.current.faceModelAsk?.again());
    expect(result.current.faceModelAsk).toBeNull();
    expect(result.current.error).toBe("model needed");

    await act(() => result.current.runAutoReframe(true));
    expect(result.current.autoApplied).toBe(true);
  });

  it.each(["saved", "nudged"])(
    "leaves a crop that was %s while the face model came",
    async (how) => {
      vi.mocked(autoReframeCamera).mockRejectedValue(faceModelMissing());
      const result = await openPanel();
      await act(() => result.current.runAutoReframe(true));
      act(() => {
        if (how === "nudged") result.current.nudgeCenter(0.1, 0);
        else
          saveFraming("cam-a", { aspect: "9:16", cx: 0.3, cy: 0.4, zoom: 1.2 });
      });
      await act(async () => result.current.faceModelAsk?.again());
      expect(result.current.faceModelAsk).toBeNull();
      expect(autoReframeCamera).toHaveBeenCalledOnce();
    },
  );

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
    showEpisode(PATH, { shots: [] });
    const result = await openPanel();
    act(() => result.current.nudgeCenter(0.1, 0));

    act(() => {
      saveFraming("cam-a", { aspect: "9:16", cx: 0.2, cy: 0.3, zoom: 2 });
    });
    expect(result.current.framing).toEqual({ cx: 0.6, cy: 0.3, zoom: 2 });

    await act(() => result.current.saveCameraReframe());
    act(() => {
      saveFraming("cam-a", { aspect: "9:16", cx: 0.2, cy: 0.3, zoom: 2 });
    });
    expect(result.current.framing).toEqual({ cx: 0.2, cy: 0.3, zoom: 2 });
    expect(fetchVideoCameras).toHaveBeenCalledOnce();
  });

  it("follows the project again when a nudge is taken back", async () => {
    const result = await openPanel();
    act(() => {
      result.current.nudgeCenter(0.1, 0);
      result.current.nudgeCenter(-0.1, 0);
    });
    act(() => {
      saveFraming("cam-a", { aspect: "9:16", cx: 0.2, cy: 0.3, zoom: 2 });
    });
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
      styleId: "default",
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

  it("follows a camera and shot focused from elsewhere, and keeps manual picks through re-renders and echoes", async () => {
    const load = deferred<VideoCamerasSnapshot>();
    vi.mocked(fetchVideoCameras).mockReturnValue(load.promise);
    showEpisode(PATH, {
      shots: [
        programShot("shot-1", 0, 5, "cam-a"),
        programShot("shot-2", 5, 10, "cam-b"),
        programShot("shot-3", 10, 15, "cam-b"),
      ],
    });
    type Focus = {
      readonly camera: string | null;
      readonly shot: string | null;
    };
    const { result, rerender } = renderHook(
      ({ camera, shot }: Focus) =>
        useVideoReframe({
          enabled: true,
          projectPath: PATH,
          initialCameraId: camera,
          initialShotId: shot,
          onSelectCamera: (next) => rerender({ camera: next, shot }),
          onSelectShot: (next) => rerender({ camera, shot: next }),
        }),
      { initialProps: { camera: "cam-b", shot: "shot-2" } as Focus },
    );
    expect(result.current.selectedCameraId).toBeNull();
    expect(result.current.selectedShotId).toBeNull();
    await act(async () => {
      load.resolve({
        visible: true,
        cameras: [videoCamera(), videoCamera({ camera_id: "cam-b" })],
      });
      await Promise.resolve();
    });
    expect(result.current.selectedCameraId).toBe("cam-b");
    expect(result.current.selectedShotId).toBe("shot-2");
    expect(result.current.shots.map((shot) => shot.id)).toEqual([
      "shot-2",
      "shot-3",
    ]);

    act(() => result.current.setSelectedShotId("shot-3"));
    expect(result.current.selectedShotId).toBe("shot-3");
    act(() => result.current.setSelectedShotId(null));
    expect(result.current.selectedShotId).toBeNull();
    rerender({ camera: "cam-b", shot: null });
    expect(result.current.selectedShotId).toBeNull();

    rerender({ camera: "cam-b", shot: "shot-2" });
    expect(result.current.selectedShotId).toBe("shot-2");
    act(() => result.current.setSelectedCameraId("cam-a"));
    expect(result.current.selectedCameraId).toBe("cam-a");
    expect(result.current.selectedShotId).toBeNull();
  });

  it("goes to a picked shot unless the playhead is in it, and stays when the show moves on", async () => {
    showEpisode(PATH, {
      shots: [
        programShot("shot-1", 0, 5, "cam-a"),
        programShot("shot-2", 5, 10, "cam-b"),
        programShot("shot-3", 10, 15, "cam-a"),
      ],
    });
    const result = await openPanel();
    act(() => useDawStore.setState({ playheadSec: 2 }));
    act(() => result.current.setSelectedShotId("shot-1"));
    expect(seekTransport).not.toHaveBeenCalled();
    act(() => result.current.setSelectedShotId("shot-3"));
    expect(seekTransport).toHaveBeenCalledExactlyOnceWith(10, null);

    act(() => useDawStore.setState({ playheadSec: 16 }));
    act(() => result.current.setSelectedShotId(null));
    expect(seekTransport).toHaveBeenCalledOnce();
  });

  it("takes the picture size from the file at the playhead when it is known", async () => {
    const tall = { width: 1080, height: 1920 };
    vi.mocked(fetchCameraTimelines).mockResolvedValue(
      showTimelines({ "cam-a": cutTimeline() }),
    );
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          media: [
            videoCameraMedia(),
            videoCameraMedia({ quick_fp: "fp-cam-a-2", ...tall }),
          ],
        }),
      ],
    });
    const result = await openPanel();
    expect(result.current.sharpness?.crop.height).toBe(1080);
    await waitFor(() => expect(result.current.previewTimeline).not.toBeNull());
    act(() => useDawStore.setState({ playheadSec: 25 }));
    expect(result.current.shownFile).toBe("fp-cam-a-2");
    expect(result.current.sourceAspect).toBeCloseTo(9 / 16, 6);
    expect(result.current.sharpness?.crop).toEqual(tall);
  });

  describe("a shot's own crop", () => {
    const own = { aspect: "9:16", cx: 0.3, cy: 0.5, zoom: 2 } as const;
    const twoShots = (framing: (typeof own)[] = []) => [
      programShot("shot-1", 0, 5, "cam-a", { framing }),
      programShot("shot-3", 5, 10, "cam-a"),
      programShot("shot-2", 10, 15, "cam-b"),
    ];
    const at = (playheadSec: number) =>
      act(() => useDawStore.setState({ playheadSec }));

    it("shows at its shot, the camera's crop elsewhere, and goes on Undo", async () => {
      showEpisode(PATH, {
        shots: twoShots([own]),
        cameras: [
          programCamera("cam-a", {
            framing: [{ aspect: "9:16", cx: 0.6, cy: 0.5, zoom: 1 }],
          }),
          programCamera("cam-b"),
        ],
      });
      const result = await openPanel();
      expect(result.current.framing).toEqual({ cx: 0.3, cy: 0.5, zoom: 2 });
      expect(result.current.shotFraming).toEqual(own);

      at(6);
      expect(result.current.framing).toEqual({ cx: 0.6, cy: 0.5, zoom: 1 });
      expect(result.current.shotFraming).toBeNull();
      at(12);
      expect(result.current.playheadShot?.id).toBe("shot-2");
      expect(result.current.shotFraming).toBeUndefined();

      act(() => result.current.setSelectedShotId("shot-1"));
      expect(result.current.framing.zoom).toBe(2);
      act(() => {
        moveProgram({ shots: twoShots() });
      });
      expect(result.current.framing).toEqual({ cx: 0.6, cy: 0.5, zoom: 1 });
    });

    it("keeps an unsaved change on its own shot and aspect", async () => {
      showEpisode(PATH, { shots: twoShots() });
      const result = await openPanel();
      act(() => result.current.stepZoom(1));
      expect(result.current.framing.zoom).toBe(2);
      at(6);
      expect(result.current.framing.zoom).toBe(1);
      at(1);
      expect(result.current.framing.zoom).toBe(2);
      act(() => result.current.setAspect("1:1"));
      expect(result.current.framing.zoom).toBe(1);
      at(6);
      expect(result.current.aspect).toBe("1:1");
    });

    it("lets go of a crop queued offline when the Program moves", async () => {
      showEpisode(PATH, { shots: twoShots() });
      const result = await openPanel();
      vi.mocked(submitDocumentCommand).mockResolvedValue({ queued: true });
      act(() => result.current.stepZoom(1));
      await act(() => result.current.saveShotReframe());
      expect(result.current.framing.zoom).toBe(2);
      act(() => result.current.stepZoom(1));
      await act(() => result.current.saveCameraReframe());
      at(6);
      expect(result.current.framing.zoom).toBe(3);
      at(1);
      expect(result.current.framing.zoom).toBe(3);

      act(() => {
        moveProgram({ shots: twoShots([own]) });
      });
      act(() => {
        moveProgram({ shots: twoShots() });
      });
      // Only the change that was not saved to this shot is left.
      expect(result.current.framing).toEqual({ cx: 0.5, cy: 0.5, zoom: 3 });
      at(6);
      expect(result.current.framing.zoom).toBe(1);
    });

    it("saves to the shot the playhead is on when the button is pressed", async () => {
      showEpisode(PATH, { shots: twoShots() });
      const result = await openPanel();
      const saveAtStart = result.current.saveShotReframe;
      await act(async () => {
        useDawStore.setState({ playheadSec: 6 });
        await saveAtStart();
      });
      expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
        PATH,
        "SetShotFraming",
        expect.objectContaining({ shot_id: "shot-3" }),
      );
    });

    it("holds the last shot at the end of the show, as the monitor does", async () => {
      showEpisode(PATH, { shots: [programShot("shot-1", 0, 60, "cam-a")] });
      const result = await openPanel();
      at(60);
      expect(result.current.playheadShot?.id).toBe("shot-1");
      await act(() => result.current.saveShotReframe());
      expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
        PATH,
        "SetShotFraming",
        expect.objectContaining({ shot_id: "shot-1" }),
      );
    });

    it("does not render again while the playhead stays on one shot", async () => {
      const draws = vi.fn();
      const { result } = renderHook(() => {
        draws();
        return useVideoReframe({ enabled: true, projectPath: PATH });
      });
      await waitFor(() => expect(result.current.visible).toBe(true));
      draws.mockClear();
      at(1);
      at(2);
      expect(draws).not.toHaveBeenCalled();
      at(6);
      expect(draws).toHaveBeenCalled();
    });
  });

  describe("a crop drag", () => {
    const drag = (
      result: Awaited<ReturnType<typeof openPanel>>,
      dx: number,
      saveTo: "shot" | "camera" | null,
    ) =>
      act(async () => {
        result.current.startCropDrag();
        result.current.moveCropDrag(dx, 0);
        await result.current.endCropDrag(saveTo);
      });

    it("saves the shot it began on, and Undo shows the camera's crop again", async () => {
      const result = await openPanel();
      act(() => {
        result.current.startCropDrag();
        result.current.moveCropDrag(0.1, 0);
      });
      expect(result.current.framing.cx).toBe(0.6);
      act(() => useDawStore.setState({ playheadSec: 6 }));
      expect(result.current.framing.cx).toBe(0.6);
      await act(() => result.current.endCropDrag("shot"));
      expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
        PATH,
        "SetShotFraming",
        {
          shot_id: "shot-1",
          framing: { aspect: "9:16", cx: 0.6, cy: 0.5, zoom: 1 },
        },
      );
      act(() => useDawStore.setState({ playheadSec: 1 }));
      expect(result.current.framing.cx).toBe(0.6);
      act(() => {
        moveProgram({
          shots: shownProgram().shots.map((shot) => ({ ...shot, framing: [] })),
        });
      });
      expect(result.current.framing.cx).toBe(0.5);
    });

    it("saves the camera without a shot of it at the playhead", async () => {
      const result = await openPanel();
      act(() => useDawStore.setState({ playheadSec: 6 }));
      await drag(result, 0.1, "shot");
      expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
        PATH,
        "SetCameraFraming",
        {
          camera_id: "cam-a",
          framing: { aspect: "9:16", cx: 0.6, cy: 0.5, zoom: 1 },
        },
      );
    });

    it("leaves a shot's own crop alone when it saves the camera", async () => {
      showEpisode(PATH, {
        shots: [
          programShot("shot-1", 0, 5, "cam-a", {
            framing: [{ aspect: "9:16", cx: 0.3, cy: 0.5, zoom: 1 }],
          }),
        ],
      });
      const result = await openPanel();
      await drag(result, 0.1, "camera");
      expect(shownProgram().cameras[0]?.framing[0]?.cx).toBe(0.4);
      expect(result.current.framing.cx).toBe(0.3);
    });

    it("moves only the preview in 4:5", async () => {
      const result = await openPanel();
      act(() => result.current.setAspect("4:5"));
      await drag(result, 0.1, "shot");
      expect(result.current.framing.cx).toBe(0.6);
      expect(submitDocumentCommand).not.toHaveBeenCalled();
    });

    describe("released while a save runs", () => {
      let tail: Promise<unknown>;
      /** Stands in for the document queue: one command at a time, and Undo waits for them. */
      const inOrder =
        (gate: Promise<unknown> = Promise.resolve()) =>
        (path: string, type: string, payload?: Record<string, unknown>) => {
          const saved = Promise.all([gate, tail]).then(() =>
            pictureHost(path, type, payload),
          );
          tail = saved.catch(() => undefined);
          return trackEditSave(path, saved);
        };
      beforeEach(() => {
        tail = Promise.resolve();
        vi.mocked(submitDocumentCommand).mockImplementation(inOrder());
      });
      /** Holds the next save, and those behind it, until `land` or `fail`. */
      const holdSave = () => {
        const gate = deferred<undefined>();
        vi.mocked(submitDocumentCommand).mockImplementationOnce(
          inOrder(gate.promise),
        );
        return {
          land: () => act(async () => gate.resolve(undefined)),
          fail: (message: string) =>
            act(async () => gate.reject(new Error(message))),
        };
      };
      const sent = () =>
        vi
          .mocked(submitDocumentCommand)
          .mock.calls.map(([, type, payload]) => [
            type,
            (payload as { framing?: { cx: number } }).framing?.cx,
          ]);
      /** Drags without waiting for the save, as a person does. */
      const release = (
        result: Awaited<ReturnType<typeof openPanel>>,
        dx: number,
        saveTo: "shot" | "camera" = "shot",
      ) =>
        act(() => {
          result.current.startCropDrag();
          result.current.moveCropDrag(dx, 0);
          void result.current.endCropDrag(saveTo);
        });
      const ownCrop = () => shownProgram().shots[0]?.framing[0];
      const cameraCrop = () => shownProgram().cameras[0]?.framing[0];
      const autoFrame = () => {
        const found = deferred<ReturnType<typeof autoReframeResult>>();
        vi.mocked(autoReframeCamera).mockReturnValueOnce(found.promise);
        return {
          land: () => act(async () => found.resolve(autoReframeResult())),
        };
      };

      it("sends every drag at once, in order, and shows the last", async () => {
        const result = await openPanel();
        const first = holdSave();
        release(result, 0.1);
        release(result, 0.05);
        release(result, 0.05, "camera");
        release(result, 0.02);
        expect(sent()).toEqual([
          ["SetShotFraming", 0.6],
          ["SetShotFraming", 0.65],
          ["SetCameraFraming", 0.7],
          ["SetShotFraming", 0.72],
        ]);
        expect(result.current.framing.cx).toBe(0.72);
        await first.land();
        await waitFor(() => expect(ownCrop()?.cx).toBe(0.72));
        expect(result.current.framing.cx).toBe(0.72);
        act(() => {
          moveProgram({
            shots: shownProgram().shots.map((row) => ({ ...row, framing: [] })),
          });
        });
        expect(result.current.framing.cx).toBe(0.7);
      });

      it("keeps a crop dragged away and back while the older saves land", async () => {
        const result = await openPanel();
        const first = holdSave();
        const second = holdSave();
        const third = holdSave();
        release(result, 0.1);
        release(result, -0.1);
        release(result, 0.1);
        for (const [save, cx] of [
          [first, 0.6],
          [second, 0.5],
          [third, 0.6],
        ] as const) {
          await save.land();
          expect(ownCrop()?.cx).toBe(cx);
          expect(result.current.framing.cx).toBe(0.6);
        }
      });

      it("keeps a change made after the release", async () => {
        const result = await openPanel();
        const first = holdSave();
        release(result, 0.1);
        release(result, 0.1);
        act(() => result.current.stepZoom(0.5));
        await first.land();
        await waitFor(() =>
          expect(ownCrop()).toMatchObject({ cx: 0.7, zoom: 1 }),
        );
        expect(result.current.framing).toEqual({ cx: 0.7, cy: 0.5, zoom: 1.5 });
      });

      it("keeps the error of another save that failed first", async () => {
        const result = await openPanel();
        act(() => result.current.stepCaptionsMaxLines(1));
        const captions = holdSave();
        act(() => void result.current.saveCaptionsConfig());
        release(result, 0.1);
        await captions.fail("Captions are locked.");
        await waitFor(() => expect(ownCrop()?.cx).toBe(0.6));
        expect(result.current.error).toBe("Captions are locked.");
        expect(result.current.captions.maxLines).toBe(3);
      });

      it("lets go of an error that the next drag of the crop made good", async () => {
        const result = await openPanel();
        const first = holdSave();
        release(result, 0.1);
        release(result, 0.1);
        await first.fail("Host is busy.");
        await waitFor(() => expect(ownCrop()?.cx).toBe(0.7));
        expect(result.current.error).toBeNull();
      });

      it("keeps the order when the tab is left and opened again", async () => {
        const open = () =>
          renderHook(() =>
            useVideoReframe({ enabled: true, projectPath: PATH }),
          );
        const left = open();
        await waitFor(() => expect(left.result.current.visible).toBe(true));
        const first = holdSave();
        release(left.result, 0.1);
        release(left.result, 0.1);
        left.unmount();
        const back = open();
        await waitFor(() => expect(back.result.current.visible).toBe(true));
        release(back.result, 0.3);
        expect(sent().map(([, cx]) => cx)).toEqual([0.6, 0.7, 0.8]);
        await first.land();
        await waitFor(() => expect(ownCrop()?.cx).toBe(0.8));
        expect(back.result.current.framing.cx).toBe(0.8);
      });

      it("is what Undo takes back while an auto-frame still runs", async () => {
        clearRegisteredCommands();
        registerHistoryCommands();
        const undone = vi.fn();
        vi.mocked(undoHistory).mockImplementation(async () => {
          undone(ownCrop()?.cx);
          moveProgram({
            shots: shownProgram().shots.map((row) => ({ ...row, framing: [] })),
          });
          return null;
        });
        const result = await openPanel();
        const auto = autoFrame();
        act(() => void result.current.runAutoReframe(false));
        const save = holdSave();
        release(result, 0.1);
        let undo!: ReturnType<typeof execute>;
        act(() => {
          undo = execute("history.undo");
        });
        await save.land();
        await act(async () => {
          expect(await undo).toEqual({ status: "ok" });
        });
        expect(undone).toHaveBeenCalledExactlyOnceWith(0.6);
        expect(result.current.framing.cx).toBe(0.5);
        await auto.land();
        expect(submitDocumentCommand).toHaveBeenCalledOnce();
        expect(result.current.framing.cx).toBe(0.5);
      });

      it.each(["shot", "camera"] as const)(
        "stays on screen over an older auto-frame when it saved the %s",
        async (saveTo) => {
          const result = await openPanel();
          const auto = autoFrame();
          act(() => void result.current.runAutoReframe(false));
          release(result, 0.1, saveTo);
          await auto.land();
          expect((saveTo === "shot" ? ownCrop() : cameraCrop())?.cx).toBe(0.6);
          expect(result.current.framing).toEqual({ cx: 0.6, cy: 0.5, zoom: 1 });
        },
      );

      it("is not undone by an Apply auto-frame that began before it", async () => {
        const result = await openPanel();
        const auto = autoFrame();
        act(() => void result.current.runAutoReframe(true));
        release(result, 0.1, "camera");
        await auto.land();
        expect(sent()).toEqual([["SetCameraFraming", 0.6]]);
        expect(result.current.framing.cx).toBe(0.6);
      });

      it("keeps its error when an auto-frame ends after it", async () => {
        const result = await openPanel();
        const auto = autoFrame();
        act(() => void result.current.runAutoReframe(false));
        const save = holdSave();
        release(result, 0.1);
        await save.fail("Host is busy.");
        await auto.land();
        expect(result.current.error).toBe("Host is busy.");
        expect(result.current.framing.cx).toBe(0.6);
      });

      it("reaches its own project after a switch, and leaves the next one free to save", async () => {
        const { result, rerender } = renderHook(
          ({ path }: { path: string }) =>
            useVideoReframe({ enabled: true, projectPath: path }),
          { initialProps: { path: PATH } },
        );
        await waitFor(() => expect(result.current.visible).toBe(true));
        const first = holdSave();
        release(result, 0.1);
        release(result, 0.1);
        const other = "/episodes/other.sharecut";
        // The same camera and shot ids, already at the crop dragged in the first project.
        act(() => {
          showEpisode(other, {
            shots: [
              programShot("shot-1", 0, 5, "cam-a", {
                framing: [{ aspect: "9:16", cx: 0.7, cy: 0.5, zoom: 1 }],
              }),
            ],
          });
          rerender({ path: other });
        });
        await waitFor(() => expect(result.current.visible).toBe(true));
        expect(result.current.busy).toBe(false);
        act(() => void result.current.saveCameraReframe());
        await first.land();
        await waitFor(() => expect(cameraCrop()?.cx).toBe(0.7));
        expect(
          vi
            .mocked(submitDocumentCommand)
            .mock.calls.map(([path, type]) => [path, type]),
        ).toEqual([
          [PATH, "SetShotFraming"],
          [PATH, "SetShotFraming"],
          [other, "SetCameraFraming"],
        ]);
        expect(result.current.error).toBeNull();
      });

      it("sends it offline too, over the crop that already waits", async () => {
        const result = await openPanel();
        vi.mocked(submitDocumentCommand).mockResolvedValue({ queued: true });
        await drag(result, 0.1, "shot");
        await drag(result, -0.1, "shot");
        expect(sent()).toEqual([
          ["SetShotFraming", 0.6],
          ["SetShotFraming", 0.5],
        ]);
        expect(result.current.framing.cx).toBe(0.5);
      });
    });

    it("keeps a crop that was not saved, with the error", async () => {
      const result = await openPanel();
      vi.mocked(submitDocumentCommand).mockRejectedValueOnce(
        new Error("Host is busy."),
      );
      await drag(result, 0.1, "shot");
      expect(result.current.error).toBe("Host is busy.");
      expect(result.current.framing.cx).toBe(0.6);
      act(() => {
        saveFraming("cam-a", { aspect: "9:16", cx: 0.5, cy: 0.3, zoom: 1 });
      });
      expect(result.current.framing).toEqual({ cx: 0.6, cy: 0.3, zoom: 1 });
      await act(() => result.current.saveShotReframe());
      expect(shownProgram().shots[0]?.framing[0]?.cx).toBe(0.6);
      expect(result.current.error).toBeNull();
    });

    it("shows a crop the camera did not get, also on a shot with its own", async () => {
      showEpisode(PATH, {
        shots: [
          programShot("shot-1", 0, 5, "cam-a", {
            framing: [{ aspect: "9:16", cx: 0.3, cy: 0.5, zoom: 1 }],
          }),
        ],
      });
      const result = await openPanel();
      vi.mocked(submitDocumentCommand).mockRejectedValueOnce(
        new Error("Host is busy."),
      );
      await drag(result, 0.1, "camera");
      expect(result.current.error).toBe("Host is busy.");
      expect(result.current.framing.cx).toBe(0.4);
      await act(() => result.current.saveCameraReframe());
      expect(shownProgram().cameras[0]?.framing[0]?.cx).toBe(0.4);
    });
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
          framing: [{ aspect: "16:9", cx: 0.35, cy: 0.4, zoom: 1.75 }],
        }),
        programCamera("cam-b"),
      ],
    });
    const result = await openPanel();
    // Upright takes where the wide crop looks, and not its zoom.
    expect(result.current.aspect).toBe("9:16");
    expect(result.current.framing).toEqual({ cx: 0.35, cy: 0.4, zoom: 1 });
    act(() => result.current.setAspect("16:9"));
    expect(result.current.framing).toEqual({ cx: 0.35, cy: 0.4, zoom: 1.75 });

    act(() => {
      result.current.nudgeCenter(0.05, 0);
      result.current.setSelectedCameraId("cam-b");
    });
    expect(result.current.aspect).toBe("16:9");
    expect(result.current.framing).toEqual({ cx: 0.5, cy: 0.5, zoom: 1 });

    act(() => result.current.setSelectedCameraId("cam-a"));
    expect(result.current.framing).toEqual({ cx: 0.4, cy: 0.4, zoom: 1.75 });
    act(() => result.current.resetFraming());
    expect(result.current.framing).toEqual({ cx: 0.5, cy: 0.5, zoom: 1 });
    expect(submitDocumentCommand).not.toHaveBeenCalled();
  });

  it("keeps a camera's crop for each shape, and clears only the one shown", async () => {
    const wide = { aspect: "16:9", cx: 0.35, cy: 0.4, zoom: 1.2 } as const;
    showEpisode(PATH, {
      cameras: [programCamera("cam-a", { framing: [wide] })],
    });
    const result = await openPanel();
    act(() => result.current.stepZoom(1));
    await act(() => result.current.saveCameraReframe());
    const upright = { aspect: "9:16", cx: 0.35, cy: 0.4, zoom: 2 };
    expect(shownProgram().cameras[0]?.framing).toEqual([wide, upright]);
    act(() => result.current.setAspect("16:9"));
    expect(result.current.framing).toEqual({ cx: 0.35, cy: 0.4, zoom: 1.2 });

    vi.mocked(submitDocumentCommand).mockResolvedValue({ queued: true });
    act(() => result.current.setAspect("9:16"));
    await act(() => result.current.clearCameraReframe());
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PATH,
      "SetCameraFraming",
      { camera_id: "cam-a", clear: "9:16" },
    );
    // Offline it already shows what clearing leaves: the center of the wide crop.
    expect(result.current.framing).toEqual({ cx: 0.35, cy: 0.4, zoom: 1 });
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
