import { afterEach, describe, expect, it, vi } from "vitest";
import { pipelineJobSnapshot } from "../test/fixtures";
import {
  videoCameraImportResult,
  videoCameraRelinkResult,
  videoCameraSyncResult,
  videoFolderDiscoveryResult,
  videoImportPlan,
} from "../test/videoIngestFixtures";
import {
  discoverVideoCameraFolder,
  importVideoCameras,
  parseCameraSoundSync,
  parseCamerasImport,
  pickVideoPaths,
  planVideoImport,
  relinkVideoCamera,
  removeVideoCamera,
  startVideoImport,
  startVideoSync,
  syncVideoCameras,
} from "./videoIngest";

const PROJECT_PATH = "/episodes/ep-12/episode.sharecut";
const PATH_QUERY = `path=${encodeURIComponent(PROJECT_PATH)}`;

function reply(body: unknown, init?: ResponseInit) {
  return vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
      ...init,
    }),
  );
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("videoIngest API adapter", () => {
  it("refuses blank or guest share project keys before issuing any request", async () => {
    const spy = reply(videoCameraImportResult());
    await expect(
      importVideoCameras({
        projectPath: "   ",
        sourcePaths: ["cam.mp4"],
        followsTrackId: "track-1",
      }),
    ).rejects.toThrow(/episode path/);
    await expect(
      importVideoCameras({
        projectPath: "share:guest-token",
        sourcePaths: ["cam.mp4"],
        followsTrackId: "track-1",
      }),
    ).rejects.toThrow(/shared view/i);
    await expect(
      relinkVideoCamera({
        projectPath: "share:guest-token",
        cameraId: "cam-a",
        mediaId: "media-a",
        searchRoots: ["media"],
      }),
    ).rejects.toThrow(/shared view/i);
    await expect(
      syncVideoCameras({
        projectPath: "share:guest-token",
        cameraId: "cam-a",
        manualOffsetSec: 1,
      }),
    ).rejects.toThrow(/shared view/i);
    await expect(
      discoverVideoCameraFolder({
        projectPath: "share:guest-token",
        folderPath: "imports/riverside",
      }),
    ).rejects.toThrow(/shared view/i);
    expect(spy).not.toHaveBeenCalled();
  });

  it("plans an import without asking for a track, and refuses an odd answer", async () => {
    const spy = reply(videoImportPlan());
    await expect(
      planVideoImport({
        projectPath: PROJECT_PATH,
        sourcePaths: [" cameras/cam-a.mp4 "],
      }),
    ).resolves.toEqual(videoImportPlan());
    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(`/api/video/cameras/preflight?${PATH_QUERY}`);
    expect(JSON.parse(init?.body as string)).toEqual({
      source_paths: ["cameras/cam-a.mp4"],
      camera_id: null,
      storage_mode: "auto",
    });

    reply({ ...videoImportPlan(), files: [{ path: 3 }] });
    await expect(
      planVideoImport({ projectPath: PROJECT_PATH, sourcePaths: ["a.mp4"] }),
    ).rejects.toThrow("unreadable");
  });

  it("removes one file of a camera, and refuses an odd answer", async () => {
    const removed = {
      camera_id: "cam a",
      label: "Wide",
      media_ids: ["m1"],
      camera_removed: false,
    };
    const spy = reply(removed);
    const options = { projectPath: PROJECT_PATH, cameraId: "cam a" };
    await expect(
      removeVideoCamera({ ...options, mediaId: "m1" }),
    ).resolves.toEqual(removed);
    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(
      `/api/video/cameras/cam%20a/remove?${PATH_QUERY}`,
    );
    expect(JSON.parse(init?.body as string)).toEqual({ media_id: "m1" });

    reply({ ...removed, media_ids: null });
    await expect(removeVideoCamera(options)).rejects.toThrow("unreadable");
  });

  it("imports video cameras with validated paths, track ID, and storage mode", async () => {
    const expected = videoCameraImportResult();
    const spy = reply(expected);
    const controller = new AbortController();

    await expect(
      importVideoCameras({
        projectPath: PROJECT_PATH,
        sourcePaths: ["  cameras/cam-a.mp4  "],
        followsTrackId: "track-1",
        label: "  Host camera ",
        storageMode: "copy",
        manualOffsetSec: 0.25,
        lipOffsetMs: -10,
        signal: controller.signal,
      }),
    ).resolves.toEqual(expected);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(`/api/video/cameras/import?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
    expect(init?.signal).toBe(controller.signal);
    expect(JSON.parse(init?.body as string)).toEqual({
      source_paths: ["cameras/cam-a.mp4"],
      follows_track_id: "track-1",
      label: "Host camera",
      storage_mode: "copy",
      manual_offset_sec: 0.25,
      lip_offset_ms: -10,
    });

    spy.mockClear();
    await expect(
      importVideoCameras({
        projectPath: PROJECT_PATH,
        sourcePaths: ["   "],
        followsTrackId: "track-1",
      }),
    ).rejects.toThrow(/camera source/);
    await expect(
      importVideoCameras({
        projectPath: PROJECT_PATH,
        sourcePaths: ["cam.mp4"],
        followsTrackId: " ",
      }),
    ).rejects.toThrow(/track ID/);
    expect(spy).not.toHaveBeenCalled();

    reply({ camera_id: "" });
    await expect(
      importVideoCameras({
        projectPath: PROJECT_PATH,
        sourcePaths: ["cam.mp4"],
        followsTrackId: "track-1",
      }),
    ).rejects.toThrow(/unreadable/);
  });

  it("relinks camera media via POST /api/video/cameras/{id}/relink", async () => {
    const expected = videoCameraRelinkResult();
    const spy = reply(expected);

    await expect(
      relinkVideoCamera({
        projectPath: PROJECT_PATH,
        cameraId: "cam/a",
        mediaId: "media-a",
        searchRoots: ["  /media/roots "],
      }),
    ).resolves.toEqual(expected);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(
      `/api/video/cameras/cam%2Fa/relink?${PATH_QUERY}`,
    );
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      media_id: "media-a",
      search_roots: ["/media/roots"],
    });

    spy.mockClear();
    await expect(
      relinkVideoCamera({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
        mediaId: "media-a",
        searchRoots: [],
      }),
    ).rejects.toThrow(/search folder/);
    expect(spy).not.toHaveBeenCalled();
  });

  it("syncs cameras via POST /api/video/cameras/sync and rejects malformed payloads", async () => {
    const expected = videoCameraSyncResult();
    const spy = reply(expected);

    await expect(
      syncVideoCameras({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
        manualOffsetSec: -0.5,
        lipOffsetMs: 15,
      }),
    ).resolves.toEqual(expected);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(`/api/video/cameras/sync?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      camera_id: "cam-a",
      manual_offset_sec: -0.5,
      lip_offset_ms: 15,
    });

    reply({ results: "bad" });
    await expect(
      syncVideoCameras({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
        manualOffsetSec: 1,
      }),
    ).rejects.toThrow(/unreadable/);
  });

  it("starts the job that listens to the cameras and reads what it found", async () => {
    const spy = reply({
      job_id: "s1",
      job: pipelineJobSnapshot({ id: "s1", kind: "video_sync" }),
    });
    await expect(
      startVideoSync({ projectPath: PROJECT_PATH, cameraId: "cam-a" }),
    ).resolves.toMatchObject({ id: "s1", kind: "video_sync" });
    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(`/api/video/cameras/sync/run?${PATH_QUERY}`);
    expect(JSON.parse(init?.body as string)).toEqual({
      camera_id: "cam-a",
      media_id: null,
      remeasure: false,
      lip_offset_ms: 0,
    });

    const found = { synced: ["Wide"], not_heard: [], missing: ["Guest"] };
    expect(parseCameraSoundSync(found)).toEqual(found);
    expect(() => parseCameraSoundSync({ synced: ["Wide"] })).toThrow(
      /unreadable/,
    );
  });

  it("discovers vendor camera folders and rejects blank folderPath or malformed payloads", async () => {
    const expected = videoFolderDiscoveryResult();
    const spy = reply(expected);

    await expect(
      discoverVideoCameraFolder({
        projectPath: PROJECT_PATH,
        folderPath: "   ",
      }),
    ).rejects.toThrow(/folder path/);
    expect(spy).not.toHaveBeenCalled();

    await expect(
      discoverVideoCameraFolder({
        projectPath: PROJECT_PATH,
        folderPath: "  imports/riverside ",
      }),
    ).resolves.toEqual(expected);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(
      `/api/video/cameras/discover-folder?${PATH_QUERY}`,
    );
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      folder_path: "imports/riverside",
    });

    reply({ vendor: "unknown_vendor", folder: "imports" });
    await expect(
      discoverVideoCameraFolder({
        projectPath: PROJECT_PATH,
        folderPath: "imports/riverside",
      }),
    ).rejects.toThrow(/unreadable/);
  });

  it("starts the import of several people and reads what came of it", async () => {
    const spy = reply({
      job_id: "i1",
      job: pipelineJobSnapshot({ id: "i1", kind: "video_import" }),
    });
    await expect(
      startVideoImport({
        projectPath: PROJECT_PATH,
        cameras: [
          { sourcePaths: ["zoom/a.mp4"], label: "Ann", followsTrackId: "t1" },
        ],
        storageMode: "copy",
        lipOffsetMs: 5,
      }),
    ).resolves.toMatchObject({ kind: "video_import" });
    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(`/api/video/cameras/import/run?${PATH_QUERY}`);
    expect(JSON.parse(init?.body as string)).toEqual({
      cameras: [
        { source_paths: ["zoom/a.mp4"], label: "Ann", follows_track_id: "t1" },
      ],
      storage_mode: "copy",
      lip_offset_ms: 5,
    });

    const result = {
      imported: ["Ann"],
      present: [],
      refused: [{ label: "Bob", reason: "The disk is full." }],
      synced: ["Ann"],
      not_heard: [],
      missing: [],
      sync_failed: false,
    };
    expect(parseCamerasImport(result)).toEqual(result);
    expect(() =>
      parseCamerasImport({ ...result, refused: [{ label: "Bob" }] }),
    ).toThrow(/unreadable/);
    expect(() => parseCamerasImport({ ...result, present: undefined })).toThrow(
      /unreadable/,
    );
  });

  it("asks for files or a folder in the computer's own window", async () => {
    const spy = reply({ paths: ["/shoot/A.MOV", "/shoot/B.MOV"] });
    await expect(pickVideoPaths("files")).resolves.toEqual({
      paths: ["/shoot/A.MOV", "/shoot/B.MOV"],
    });
    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe("/api/video/cameras/pick");
    expect(JSON.parse(init?.body as string)).toEqual({ what: "files" });

    reply({ cancelled: true });
    await expect(pickVideoPaths("folder")).resolves.toEqual({
      cancelled: true,
    });
    reply({ unavailable: true, detail: "no dialog" });
    await expect(pickVideoPaths("folder")).resolves.toEqual({
      unavailable: true,
    });
    reply({ paths: [] });
    await expect(pickVideoPaths("folder")).rejects.toThrow(/unreadable/);
  });
});
