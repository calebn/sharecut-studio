import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  discoverVideoCameraFolder,
  fetchVideoCameras,
  importVideoCameras,
  relinkVideoCamera,
  syncVideoCameras,
  type VideoCamerasSnapshot,
} from "../api";
import {
  videoCameraImportResult,
  videoCameraRelinkResult,
  videoCameraSyncResult,
  videoFolderDiscoveryResult,
} from "../test/videoIngestFixtures";
import { videoCamera } from "../test/videoMonitorFixtures";
import { useVideoIngest } from "./useVideoIngest";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    discoverVideoCameraFolder: vi.fn(),
    fetchVideoCameras: vi.fn(),
    importVideoCameras: vi.fn(),
    relinkVideoCamera: vi.fn(),
    syncVideoCameras: vi.fn(),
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
    vi.mocked(importVideoCameras).mockResolvedValue(videoCameraImportResult());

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

    expect(importVideoCameras).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: "/episodes/ep.sharecut",
        sourcePaths: ["cameras/cam-a.mp4"],
        followsTrackId: "track-1",
        label: "Host cam",
        storageMode: "copy",
        manualOffsetSec: 0.5,
        lipOffsetMs: -15,
      }),
    );
    expect(result.current.visible).toBe(true);
    expect(result.current.cameras).toEqual([camA]);
    expect(result.current.lastImport?.camera_id).toBe("cam-a");
  });

  it("relinks media and syncs cameras then refreshes the roster", async () => {
    const camA = videoCamera({ camera_id: "cam-a" });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camA],
    });
    vi.mocked(relinkVideoCamera).mockResolvedValue(videoCameraRelinkResult());
    vi.mocked(syncVideoCameras).mockResolvedValue(videoCameraSyncResult());

    const { result } = renderHook(() =>
      useVideoIngest({ enabled: true, projectPath: "/episodes/ep.sharecut" }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));

    act(() => result.current.setSearchRootsText("media/a, media/b"));
    await act(async () => {
      await result.current.relinkMedia("cam-a", "media-a");
    });
    expect(relinkVideoCamera).toHaveBeenCalledWith(
      expect.objectContaining({
        cameraId: "cam-a",
        mediaId: "media-a",
        searchRoots: ["media/a", "media/b"],
      }),
    );
    expect(result.current.lastRelink?.verified_by).toBe("sha256");

    await act(async () => {
      await result.current.syncCameras("cam-a");
    });
    expect(syncVideoCameras).toHaveBeenCalledWith(
      expect.objectContaining({ cameraId: "cam-a", lipOffsetMs: 0 }),
    );
    expect(result.current.lastSync?.results).toHaveLength(1);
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

    act(() => {
      void result.current.syncCameras();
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
    await act(async () => {
      await result.current.syncCameras();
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
    expect(result.current.error).toBe("Enter a workspace folder to scan.");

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
});
