import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  type CameraImportResult,
  discoverVideoCameraFolder,
  fetchVideoCameras,
  JobCancelledError,
  planVideoImport,
  removeVideoCamera,
  syncVideoCameras,
  takeProposedPlace,
  type VideoCameraPreflightResponse,
  type VideoCamerasSnapshot,
} from "../api";
import { pipelineJobSnapshot } from "../test/fixtures";
import {
  cameraImportResult,
  videoCameraSyncResult,
  videoFolderDiscoveryResult,
  videoImportPlan,
} from "../test/videoIngestFixtures";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import {
  runCameraImport,
  runVideoRelink,
  runVideoSync,
} from "../video/runVideoFilesJob";
import { useVideoIngest } from "./useVideoIngest";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    discoverVideoCameraFolder: vi.fn(),
    fetchVideoCameras: vi.fn(),
    planVideoImport: vi.fn(),
    removeVideoCamera: vi.fn(),
    syncVideoCameras: vi.fn(),
    takeProposedPlace: vi.fn(),
  };
});

vi.mock("../video/runVideoFilesJob", () => ({
  runCameraImport: vi.fn(),
  runVideoRelink: vi.fn(),
  runVideoSync: vi.fn(),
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

afterEach(() => {
  vi.clearAllMocks();
});

const TRACKS = ["t-ann", "t-bob"];

describe("useVideoIngest", () => {
  it("issues zero requests when disabled or projectPath is empty", () => {
    const { result } = renderHook(() =>
      useVideoIngest({ enabled: false, projectPath: "/episodes/ep.sharecut" }),
    );
    expect(result.current.visible).toBe(false);
    expect(fetchVideoCameras).not.toHaveBeenCalled();

    const { result: blank } = renderHook(() =>
      useVideoIngest({ enabled: true, projectPath: "  " }),
    );
    expect(blank.current.cameras).toEqual([]);
    expect(fetchVideoCameras).not.toHaveBeenCalled();
  });

  it("imports camera into an initially audio-only host project and refreshes cameras", async () => {
    const camA = videoCamera({ camera_id: "cam-a" });
    vi.mocked(fetchVideoCameras)
      .mockResolvedValueOnce({ visible: false, cameras: [] })
      .mockResolvedValueOnce({ visible: true, cameras: [camA] });
    vi.mocked(runCameraImport).mockResolvedValue(
      cameraImportResult({ sound: null }),
    );

    const { result } = renderHook(() =>
      useVideoIngest({
        enabled: true,
        projectPath: "/episodes/ep.sharecut",
        trackIds: ["track-1", "track-2"],
      }),
    );

    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.visible).toBe(false);
    expect(result.current.importDraft.followsTrackId).toBe("track-1");

    act(() => {
      result.current.setSourcePathsText("cameras/cam-a.mp4");
      result.current.setCameraLabel("Host cam");
      result.current.setStorageMode("copy");
      result.current.setManualOffsetText("0.5");
      result.current.setLipOffsetText("-15");
    });

    await act(async () => {
      await result.current.importCamera();
    });

    expect(runCameraImport).toHaveBeenCalledWith(
      {
        projectPath: "/episodes/ep.sharecut",
        sourcePaths: ["cameras/cam-a.mp4"],
        followsTrackId: "track-1",
        label: "Host cam",
        storageMode: "copy",
        manualOffsetSec: 0.5,
        lipOffsetMs: -15,
      },
      expect.any(Function),
    );
    expect(result.current.visible).toBe(true);
    expect(result.current.cameras).toEqual([camA]);
    expect(result.current.result).toEqual(["Imported 1 file for Host camera."]);
  });

  it("drops the check, and its camera, when that camera is gone", async () => {
    const wide = videoCamera({ camera_id: "cam-a" });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [wide],
    });
    vi.mocked(planVideoImport).mockResolvedValue(videoImportPlan());
    const { result } = renderHook(() =>
      useVideoIngest({ enabled: true, projectPath: "/episodes/ep.sharecut" }),
    );
    await waitFor(() => expect(result.current.cameras).toHaveLength(1));
    act(() => {
      result.current.setSourcePathsText("later.mp4");
      result.current.setCameraId("cam-a");
    });
    await act(() => result.current.checkImport());
    expect(planVideoImport).toHaveBeenLastCalledWith(
      expect.objectContaining({ cameraId: "cam-a" }),
    );
    expect(result.current.importPlan).not.toBeNull();

    // An undo in another tab takes the camera away.
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });
    await act(() => result.current.reload());
    expect(result.current.importDraft.cameraId).toBe("");
    expect(result.current.importPlan).toBeNull();
  });

  it("keeps a check of the files only while the draft names the same files", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });
    vi.mocked(planVideoImport).mockResolvedValue(videoImportPlan());
    const { result, rerender } = renderHook(
      ({ projectPath }) =>
        useVideoIngest({ enabled: true, projectPath, trackIds: TRACKS }),
      { initialProps: { projectPath: "/episodes/ep.sharecut" } },
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    const check = () => act(() => result.current.checkImport());

    act(() => result.current.setSourcePathsText("Ann, wide.mp4\nb.mp4\n"));
    await check();
    expect(planVideoImport).toHaveBeenLastCalledWith(
      expect.objectContaining({
        sourcePaths: ["Ann, wide.mp4", "b.mp4"],
        storageMode: "auto",
      }),
    );
    expect(result.current.importPlan?.ready).toBe(true);
    // The track and the label don't change what is copied where.
    act(() => result.current.setCameraLabel("Wide"));
    act(() => result.current.setFollowsTrackId("t-bob"));
    expect(result.current.importPlan).not.toBeNull();
    // A new person does, and the name says who that is.
    act(() => result.current.setNewPerson());
    expect(result.current.importPlan).toBeNull();
    await check();
    act(() => result.current.setCameraLabel("Ava"));
    expect(result.current.importPlan).toBeNull();
    await check();
    act(() => result.current.setFollowsTrackId("t-ann"));
    expect(result.current.importPlan).toBeNull();
    await check();
    act(() => result.current.setStorageMode("copy"));
    expect(result.current.importPlan).toBeNull();
    // An old check never comes back by itself.
    act(() => result.current.setStorageMode("auto"));
    expect(result.current.importPlan).toBeNull();

    // Neither does one that answers after the files changed.
    const late = deferred<VideoCameraPreflightResponse>();
    vi.mocked(planVideoImport).mockReturnValueOnce(late.promise);
    let checking: Promise<void> = Promise.resolve();
    act(() => {
      checking = result.current.checkImport();
    });
    act(() => result.current.setSourcePathsText("c.mp4"));
    await act(async () => {
      late.resolve(videoImportPlan());
      await checking;
    });
    expect(result.current.importPlan).toBeNull();

    await check();
    expect(result.current.importPlan).not.toBeNull();
    act(() => result.current.dropImportPlan());
    expect(result.current.importPlan).toBeNull();

    await check();
    rerender({ projectPath: "/episodes/other.sharecut" });
    expect(result.current.importPlan).toBeNull();
    rerender({ projectPath: "/episodes/ep.sharecut" });
    expect(result.current.importPlan).toBeNull();
  });

  it("relinks media and syncs cameras then refreshes the roster", async () => {
    const camA = videoCamera({
      camera_id: "cam-a",
      label: "Ann",
      media: [videoCameraMedia({ media_id: "media-a", label: "ann.mov" })],
    });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camA],
    });
    vi.mocked(runVideoRelink).mockImplementation(
      async (_options, line) => line,
    );
    vi.mocked(syncVideoCameras).mockResolvedValue(videoCameraSyncResult());

    const { result } = renderHook(() =>
      useVideoIngest({ enabled: true, projectPath: "/episodes/ep.sharecut" }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));

    act(() => result.current.setSearchRootsText("media/a\nmedia/b"));
    await act(async () => {
      await result.current.relinkMedia("cam-a", "media-a");
    });
    expect(runVideoRelink).toHaveBeenCalledWith(
      {
        projectPath: "/episodes/ep.sharecut",
        cameraId: "cam-a",
        mediaId: "media-a",
        searchRoots: ["media/a", "media/b"],
      },
      expect.any(String),
    );
    expect(result.current.result).toEqual([
      "Found ann.mov of Ann again. The show uses it.",
    ]);

    vi.mocked(runVideoRelink).mockRejectedValueOnce(
      new JobCancelledError(pipelineJobSnapshot(), "Cancelled"),
    );
    await act(async () => {
      await result.current.relinkMedia("cam-a", "media-a", true);
    });
    expect(result.current.result).toEqual([
      "Cancelled. The cameras stay as they were.",
    ]);
    expect(result.current.error).toBeNull();
    vi.mocked(runVideoRelink).mockRejectedValueOnce(new Error("Disk gone"));
    await act(async () => {
      await result.current.relinkMedia("cam-a", "media-a", true);
    });
    expect(result.current.error).toBe("Disk gone");

    act(() => result.current.setManualOffsetText(" -0.5 "));
    await act(async () => {
      await result.current.syncCameras("cam-a");
    });
    expect(syncVideoCameras).toHaveBeenCalledWith(
      expect.objectContaining({
        cameraId: "cam-a",
        lipOffsetMs: 0,
        manualOffsetSec: -0.5,
      }),
    );
    expect(result.current.result).toEqual([
      "Moved Ann to the offset you typed.",
    ]);
    expect(runVideoSync).not.toHaveBeenCalled();
    // The next press doesn't move another camera to it.
    expect(result.current.importDraft.manualOffsetText).toBe("");
  });

  it("takes the place that a row showed, whatever offset is typed", async () => {
    const place = { lead_source_id: "mic-1", starts_at_sec: 63.24 };
    const listing = (now: typeof place | null) => ({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          label: "Wide",
          media: [
            videoCameraMedia({ media_id: "m2", synced: !now, proposed: now }),
          ],
        }),
      ],
    });
    vi.mocked(fetchVideoCameras).mockResolvedValue(listing(place));
    const { result } = renderHook(() =>
      useVideoIngest({ enabled: true, projectPath: "/episodes/ep.sharecut" }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    act(() => result.current.setManualOffsetText("12"));
    const press = () =>
      act(async () => {
        const media = result.current.cameras[0]?.media[0];
        if (media) await result.current.acceptPlace("cam-a", media);
      });

    // The host works it out anew, and the row shows what it says now.
    const refusal = "The camera's clock gives Wide another place now.";
    vi.mocked(takeProposedPlace).mockRejectedValueOnce(new Error(refusal));
    const moved = { ...place, starts_at_sec: 58.24 };
    vi.mocked(fetchVideoCameras).mockResolvedValue(listing(moved));
    await press();
    expect(result.current.error).toBe(refusal);
    expect(result.current.cameras[0]?.media[0]?.proposed).toEqual(moved);

    vi.mocked(takeProposedPlace).mockResolvedValue(videoCameraSyncResult());
    vi.mocked(fetchVideoCameras).mockResolvedValue(listing(null));
    await press();
    expect(
      vi.mocked(takeProposedPlace).mock.calls.map(([options]) => options),
    ).toEqual([
      expect.objectContaining({ cameraId: "cam-a", mediaId: "m2", place }),
      expect.objectContaining({ place: moved }),
    ]);
    expect(result.current.error).toBeNull();
    expect(result.current.result).toEqual([
      "Camera A of Wide is where the camera's clock puts it now. Check the lips or a clap in Monitor, and press Undo if it's off.",
    ]);
    expect(result.current.importDraft.manualOffsetText).toBe("12");
  });

  it("says what the sound told after an import, and keeps the draft of one that was cancelled", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Wide" })],
    });
    vi.mocked(planVideoImport).mockResolvedValue(videoImportPlan());
    const { result } = renderHook(() =>
      useVideoIngest({
        enabled: true,
        projectPath: "/episodes/ep.sharecut",
        trackIds: ["t1"],
      }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    act(() => result.current.setSourcePathsText("wide.mov"));

    // What it failed with stays beside the check, for another try.
    await act(() => result.current.checkImport());
    vi.mocked(runCameraImport).mockRejectedValueOnce(new Error("Disk gone"));
    await act(() => result.current.importCamera());
    expect(result.current.error).toBe("Disk gone");
    expect(result.current.importPlan).not.toBeNull();

    vi.mocked(runCameraImport).mockRejectedValueOnce(
      new JobCancelledError(pipelineJobSnapshot(), "Cancelled"),
    );
    await act(() => result.current.importCamera());
    expect(result.current.result).toEqual([
      "Cancelled. The cameras stay as they were.",
    ]);
    expect(result.current.error).toBeNull();
    expect(result.current.importPlan).toBeNull();
    expect(result.current.importDraft.sourcePathsText).toBe("wide.mov");

    vi.mocked(runCameraImport).mockResolvedValue(
      cameraImportResult({
        name: "Wide",
        sound: {
          synced: [],
          not_heard: ["Wide"],
          missing: [],
          changed: [],
          proposed: [],
        },
      }),
    );
    await act(() => result.current.importCamera());
    const [options, summarize] = vi.mocked(runCameraImport).mock.lastCall!;
    expect(options.manualOffsetSec).toBeNull();
    // The app says the same when the tab was left.
    expect(summarize(cameraImportResult())).toBe(
      "Imported 1 file for Host camera. Host camera is in sync.",
    );
    expect(result.current.result).toEqual([
      "Imported 1 file for Wide.",
      "ShareCut couldn't match the sound of Wide to the recording. Type a manual offset, then press its Sync button.",
    ]);
    expect(result.current.importDraft.sourcePathsText).toBe("");
    expect(runVideoSync).not.toHaveBeenCalled();
  });

  it("keeps what was typed for the next camera while one was imported", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({ camera_id: "cam-a", label: "Wide" }),
        videoCamera({ camera_id: "cam-b", label: "Bob" }),
      ],
    });
    const { result } = renderHook(() =>
      useVideoIngest({
        enabled: true,
        projectPath: "/episodes/ep.sharecut",
        trackIds: ["t1"],
      }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    const importWhile = async (fillIn: () => void) => {
      const importing = deferred<CameraImportResult>();
      vi.mocked(runCameraImport).mockReturnValue(importing.promise);
      act(() => {
        result.current.setSourcePathsText("ann.mov");
        result.current.setCameraId("cam-a");
        result.current.setCameraLabel("Ann");
        result.current.setManualOffsetText("1.5");
      });
      let done: Promise<void> | undefined;
      act(() => {
        done = result.current.importCamera();
      });
      act(fillIn);
      await act(async () => {
        importing.resolve(cameraImportResult());
        await done;
      });
      const { sourcePathsText, cameraId, label, manualOffsetText } =
        result.current.importDraft;
      return { sourcePathsText, cameraId, label, manualOffsetText };
    };

    expect(
      await importWhile(() => {
        result.current.setSourcePathsText("ann.mov\nbob.mov");
        result.current.setCameraId("cam-b");
        result.current.setCameraLabel("Bob");
        result.current.setManualOffsetText("7");
      }),
    ).toEqual({
      sourcePathsText: "bob.mov",
      cameraId: "cam-b",
      label: "Bob",
      manualOffsetText: "7",
    });
    // What is still of the camera that came in goes, so the next one doesn't get it.
    expect(
      await importWhile(() =>
        result.current.setSourcePathsText("ann.mov\nbob.mov"),
      ),
    ).toEqual({
      sourcePathsText: "bob.mov",
      cameraId: "",
      label: "",
      manualOffsetText: "",
    });
  });

  it("finds a camera by its sound when no offset is typed", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Wide" })],
    });
    const { result } = renderHook(() =>
      useVideoIngest({ enabled: true, projectPath: "/episodes/ep.sharecut" }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    act(() => result.current.setLipOffsetText("20"));

    vi.mocked(runVideoSync).mockRejectedValueOnce(
      new JobCancelledError(pipelineJobSnapshot(), "Cancelled"),
    );
    await act(async () => {
      await result.current.syncCameras(null);
    });
    expect(result.current.result).toEqual([
      "Cancelled. The cameras stay as they were.",
    ]);
    expect(result.current.error).toBeNull();
    expect(syncVideoCameras).not.toHaveBeenCalled();

    // What a sync failed with stays when the cameras are read again by themselves.
    vi.mocked(runVideoSync).mockRejectedValueOnce(new Error("Disk gone"));
    await act(async () => {
      await result.current.syncCameras("cam-a", "media-a");
      await result.current.reload();
    });
    expect(runVideoSync).toHaveBeenLastCalledWith(
      {
        projectPath: "/episodes/ep.sharecut",
        cameraId: "cam-a",
        mediaId: "media-a",
        remeasure: true,
        lipOffsetMs: 20,
      },
      expect.any(Function),
    );
    expect(result.current.error).toBe("Disk gone");
    // No line of before stands beside it.
    expect(result.current.result).toEqual([]);
    await act(async () => {
      await result.current.refresh();
    });
    expect(result.current.error).toBeNull();
  });

  it("keeps what an action said until the cameras change without it", async () => {
    const ann = (synced: boolean, follows = "t1") =>
      videoCamera({
        camera_id: "cam-a",
        label: "Ann",
        follows_track_id: follows,
        media: [videoCameraMedia({ media_id: "m1", synced })],
      });
    const hostHas = (...cameras: ReturnType<typeof videoCamera>[]) =>
      vi.mocked(fetchVideoCameras).mockResolvedValue({
        visible: cameras.length > 0,
        cameras,
      });
    hostHas(ann(false));
    const { result } = renderHook(() =>
      useVideoIngest({ enabled: true, projectPath: "/episodes/ep.sharecut" }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));

    // The end of the job reads the cameras too, before the action does and after it.
    const job = deferred<Awaited<ReturnType<typeof runVideoSync>>>();
    vi.mocked(runVideoSync).mockReturnValue(job.promise);
    let syncing: Promise<void> = Promise.resolve();
    act(() => {
      syncing = result.current.syncCameras(null);
    });
    hostHas(ann(true));
    await act(() => result.current.reload());
    await act(async () => {
      job.resolve({
        synced: ["Ann"],
        not_heard: [],
        missing: [],
        changed: [],
        proposed: [],
      });
      await syncing;
    });
    expect(result.current.result).toEqual(["Ann is in sync."]);
    hostHas(ann(true));
    await act(() => result.current.reload());
    expect(result.current.result).toEqual(["Ann is in sync."]);

    // The camera follows another track now, and nobody has lined it up with that.
    hostHas(ann(false, "t2"));
    await act(() => result.current.reload());
    expect(result.current.cameras[0]?.media[0]?.synced).toBe(false);
    expect(result.current.result).toEqual([]);

    vi.mocked(removeVideoCamera).mockResolvedValue({
      camera_id: "cam-a",
      label: "Ann",
      media_ids: ["m1"],
      camera_removed: true,
    });
    hostHas();
    await act(() => result.current.removeCamera("cam-a"));
    expect(result.current.result[0]).toMatch(/^Removed Ann\. Undo brings it/);
    await act(() => result.current.reload());
    expect(result.current.result).toHaveLength(1);
    // The undo.
    hostHas(ann(false, "t2"));
    await act(() => result.current.reload());
    expect(result.current.result).toEqual([]);
  });

  it("listens to all cameras whatever offset is typed, and keeps it for its own", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({ camera_id: "cam-a", label: "Ann" }),
        videoCamera({ camera_id: "cam-b", label: "Ann" }),
      ],
    });
    vi.mocked(runVideoSync).mockResolvedValue({
      synced: [],
      not_heard: [],
      missing: [],
      changed: [],
      proposed: [],
    });
    vi.mocked(syncVideoCameras).mockResolvedValue(videoCameraSyncResult());
    const { result } = renderHook(() =>
      useVideoIngest({ enabled: true, projectPath: "/episodes/ep.sharecut" }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    act(() => result.current.setManualOffsetText("12"));
    await act(() => result.current.syncCameras(null));
    expect(syncVideoCameras).not.toHaveBeenCalled();
    expect(runVideoSync).toHaveBeenCalledOnce();
    expect(result.current.importDraft.manualOffsetText).toBe("12");

    await act(() => result.current.syncCameras("cam-b"));
    expect(syncVideoCameras).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({ cameraId: "cam-b", manualOffsetSec: 12 }),
    );
    expect(result.current.result).toEqual([
      "Moved Ann (camera 2) to the offset you typed.",
    ]);
    expect(result.current.importDraft.manualOffsetText).toBe("");

    act(() => result.current.setManualOffsetText("a bit"));
    await act(() => result.current.syncCameras("cam-b"));
    expect(result.current.error).toBe(
      "Type the manual offset as a number of seconds, like 1.5.",
    );
    expect(result.current.result).toEqual([]);
  });

  it("aborts stale loads/mutations cleanly without overwriting errors on another project", async () => {
    const loadA = deferred<VideoCamerasSnapshot>();
    const camA = videoCamera({ camera_id: "cam-a" });
    const camB = videoCamera({ camera_id: "cam-b", label: "Guest" });
    vi.mocked(fetchVideoCameras).mockImplementation((path) =>
      path === "/ep-a"
        ? loadA.promise
        : Promise.resolve({ visible: true, cameras: [camB] }),
    );

    const pendingSync = deferred<ReturnType<typeof videoCameraSyncResult>>();
    let syncSignal: AbortSignal | undefined;
    vi.mocked(syncVideoCameras).mockImplementationOnce((opts) => {
      syncSignal = opts.signal;
      return pendingSync.promise;
    });

    const { result, rerender } = renderHook(
      ({ path }: { path: string }) =>
        useVideoIngest({ enabled: true, projectPath: path, trackIds: ["t1"] }),
      { initialProps: { path: "/ep-b" } },
    );
    await waitFor(() => expect(result.current.visible).toBe(true));

    act(() => result.current.setManualOffsetText("1"));
    act(() => {
      void result.current.syncCameras("cam-b");
    });
    expect(result.current.busy).toBe(true);

    rerender({ path: "/ep-a" });
    expect(syncSignal?.aborted).toBe(true);
    expect(result.current.busy).toBe(false);

    await act(async () => {
      loadA.resolve({ visible: true, cameras: [camA] });
      await Promise.resolve();
    });
    await waitFor(() => expect(result.current.visible).toBe(true));

    vi.mocked(syncVideoCameras).mockRejectedValueOnce(
      new Error("No sync peak"),
    );
    act(() => result.current.setManualOffsetText("1"));
    await act(async () => {
      await result.current.syncCameras("cam-a");
    });
    expect(result.current.error).toBe("No sync peak");

    await act(async () => {
      pendingSync.reject(new DOMException("Aborted", "AbortError"));
      await Promise.resolve();
    });
    expect(result.current.error).toBe("No sync peak");
    expect(result.current.cameras[0]!.camera_id).toBe("cam-a");
  });

  it("discovers vendor folders, prefills candidates preserving track fallback, and isolates across projects", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });
    const discovery = videoFolderDiscoveryResult();
    vi.mocked(discoverVideoCameraFolder).mockResolvedValue(discovery);

    const { result, rerender } = renderHook(
      ({ path }: { path: string }) =>
        useVideoIngest({
          enabled: true,
          projectPath: path,
          trackIds: ["track-1", "track-alice"],
        }),
      { initialProps: { path: "/ep-a" } },
    );
    await waitFor(() => expect(result.current.loading).toBe(false));

    // Blank folder path validates client-side without hitting API.
    await act(async () => {
      await result.current.discoverFolder();
    });
    expect(discoverVideoCameraFolder).not.toHaveBeenCalled();
    expect(result.current.error).toBe("Enter or choose a folder to scan.");

    act(() => result.current.setFolderPathText("imports/riverside"));
    await act(async () => {
      await result.current.discoverFolder();
    });
    expect(discoverVideoCameraFolder).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: "/ep-a",
        folderPath: "imports/riverside",
      }),
    );
    expect(result.current.folderDiscovery).toEqual(discovery);
    expect(result.current.error).toBeNull();

    // Prefill updates sourcePathsText, label, and suggestedTrackId when present.
    act(() => {
      result.current.applyDiscoveredCandidate({
        sourcePaths: ["cam/GH01.MP4", "cam/GH02.MP4"],
        label: "Alice",
        suggestedTrackId: "track-alice",
      });
    });
    expect(result.current.importDraft.sourcePathsText).toBe(
      "cam/GH01.MP4\ncam/GH02.MP4",
    );
    expect(result.current.importDraft.label).toBe("Alice");
    expect(result.current.importDraft.followsTrackId).toBe("track-alice");

    // When suggestedTrackId is null/blank, preserve existing followsTrackId.
    act(() => {
      result.current.applyDiscoveredCandidate({
        sourcePaths: ["cam/Bob.MP4"],
        label: "Bob",
        suggestedTrackId: null,
      });
    });
    expect(result.current.importDraft.sourcePathsText).toBe("cam/Bob.MP4");
    expect(result.current.importDraft.label).toBe("Bob");
    expect(result.current.importDraft.followsTrackId).toBe("track-alice");

    // Project switch clears/isolates folderPathText and folderDiscovery.
    rerender({ path: "/ep-b" });
    await waitFor(() =>
      expect(fetchVideoCameras).toHaveBeenCalledWith(
        "/ep-b",
        expect.any(AbortSignal),
      ),
    );
    expect(result.current.folderPathText).toBe("");
    expect(result.current.folderDiscovery).toBeNull();
  });

  it("tracks loading across refresh after errors and loads, fences superseded requests, and clears when syncCameras supersedes refresh", async () => {
    const firstRetry = deferred<VideoCamerasSnapshot>();
    const staleLoad = deferred<VideoCamerasSnapshot>();
    const latestLoad = deferred<VideoCamerasSnapshot>();
    const camA = videoCamera({ camera_id: "cam-a", label: "Host" });
    const camB = videoCamera({ camera_id: "cam-b", label: "Guest" });

    vi.mocked(fetchVideoCameras)
      .mockRejectedValueOnce(new Error("Cameras offline"))
      .mockReturnValueOnce(firstRetry.promise)
      .mockReturnValueOnce(staleLoad.promise)
      .mockReturnValueOnce(latestLoad.promise);

    const { result } = renderHook(() =>
      useVideoIngest({ enabled: true, projectPath: "/ep-fenced" }),
    );
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.error).toBe("Cameras offline");

    // Refresh after an error sets loading=true while in flight and clears on settle.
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

    // Overlapping refreshes fence loadingPath so stale settles never clear newer loading.
    let staleCall!: Promise<void>;
    let latestCall!: Promise<void>;
    act(() => {
      staleCall = result.current.refresh();
    });
    expect(result.current.loading).toBe(true);
    act(() => {
      latestCall = result.current.refresh();
    });
    await act(async () => {
      staleLoad.resolve({ visible: true, cameras: [] });
      await staleCall;
    });
    expect(result.current.loading).toBe(true);
    expect(result.current.cameras).toHaveLength(1);

    await act(async () => {
      latestLoad.resolve({ visible: true, cameras: [camA, camB] });
      await latestCall;
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.cameras).toHaveLength(2);

    // Mutation refresh superseding an in-flight refresh aborts and clears loadingPath cleanly.
    const supersededRefresh = deferred<VideoCamerasSnapshot>();
    vi.mocked(fetchVideoCameras)
      .mockReturnValueOnce(supersededRefresh.promise)
      .mockResolvedValueOnce({ visible: true, cameras: [camA] });
    vi.mocked(syncVideoCameras).mockResolvedValueOnce(videoCameraSyncResult());

    act(() => result.current.setManualOffsetText("1"));
    let bgRefresh!: Promise<void>;
    act(() => {
      bgRefresh = result.current.refresh();
    });
    expect(result.current.loading).toBe(true);

    await act(async () => {
      await result.current.syncCameras("cam-a");
      supersededRefresh.resolve({ visible: true, cameras: [camA, camB] });
      await bgRefresh;
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.cameras).toHaveLength(1);
  });
});
