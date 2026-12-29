import { afterEach, describe, expect, it, vi } from "vitest";
import { pipelineJobSnapshot } from "../test/fixtures";
import {
  cameraImportResult,
  videoCameraSyncResult,
  videoFolderDiscoveryResult,
  videoImportPlan,
} from "../test/videoIngestFixtures";
import { syncVideoCameras, takeProposedPlace } from "./videoCameraPlace";
import {
  discoverVideoCameraFolder,
  parseCameraImport,
  parseCameraSoundSync,
  parseCamerasImport,
  parseFindMissing,
  pickVideoPaths,
  planVideoImport,
  removeVideoCamera,
  startCameraImport,
  startFindMissing,
  startVideoImport,
  startVideoRelink,
  startVideoSync,
} from "./videoIngest";

const PROJECT_PATH = "/episodes/ep-12/episode.sharecut";
const PATH_QUERY = `path=${encodeURIComponent(PROJECT_PATH)}`;

const IMPORT_JOB = pipelineJobSnapshot({ id: "i1", kind: "video_import" });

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
    const spy = reply(cameraImportResult());
    const camera = {
      sourcePaths: ["cam.mp4"],
      followsTrackId: "track-1",
      storageMode: "auto",
      manualOffsetSec: null,
      lipOffsetMs: 0,
    } as const;
    await expect(
      startCameraImport({ ...camera, projectPath: "   " }),
    ).rejects.toThrow(/episode path/);
    await expect(
      startCameraImport({ ...camera, projectPath: "share:guest-token" }),
    ).rejects.toThrow(/shared view/i);
    await expect(
      startVideoRelink({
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
      new_people_paths: [],
      new_person_label: null,
    });

    const odd = { people: [{ label: "Ava", files: ["ava.mp4"] }] };
    reply({ ...videoImportPlan(), ...odd });
    await expect(
      planVideoImport({ projectPath: PROJECT_PATH, sourcePaths: ["a.mp4"] }),
    ).rejects.toThrow("unreadable");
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

  it("starts the import of one camera with validated paths and track ID", async () => {
    const spy = reply({
      job_id: "i1",
      job: IMPORT_JOB,
    });
    const controller = new AbortController();
    const options = {
      projectPath: PROJECT_PATH,
      sourcePaths: ["  cameras/cam-a.mp4  "],
      followsTrackId: "track-1",
      label: "  Host camera ",
      storageMode: "copy",
      manualOffsetSec: 0.25,
      lipOffsetMs: -10,
      signal: controller.signal,
    } as const;
    await expect(startCameraImport(options)).resolves.toMatchObject({
      id: "i1",
      kind: "video_import",
    });

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(`/api/video/cameras/import/run?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
    expect(init?.signal).toBe(controller.signal);
    expect(JSON.parse(init?.body as string)).toEqual({
      camera: {
        source_paths: ["cameras/cam-a.mp4"],
        follows_track_id: "track-1",
        label: "Host camera",
        manual_offset_sec: 0.25,
      },
      storage_mode: "copy",
      lip_offset_ms: -10,
    });

    spy.mockClear();
    await expect(
      startCameraImport({ ...options, sourcePaths: ["   "] }),
    ).rejects.toThrow(/camera source/);
    await expect(
      startCameraImport({ ...options, followsTrackId: " " }),
    ).rejects.toThrow(/track ID/);
    expect(spy).not.toHaveBeenCalled();

    // A camera that is there keeps its track and label.
    const added = reply({ job_id: "i1", job: IMPORT_JOB });
    await startCameraImport({
      ...options,
      cameraId: "cam-a",
      manualOffsetSec: null,
    });
    expect(JSON.parse(added.mock.lastCall![1]?.body as string).camera).toEqual({
      source_paths: ["cameras/cam-a.mp4"],
      camera_id: "cam-a",
      manual_offset_sec: null,
    });
  });

  it("reads what came of the import of one camera", () => {
    const result = cameraImportResult();
    expect(parseCameraImport(result)).toEqual(result);
    const placed = cameraImportResult({ sound: null });
    expect(parseCameraImport(placed)).toEqual(placed);
    expect(() => parseCameraImport({ ...result, sound: {} })).toThrow(
      /unreadable/,
    );
    expect(() => parseCameraImport({ name: "Ann" })).toThrow(/unreadable/);
  });

  it("starts the check of a camera file and rejects an answer without its job", async () => {
    const options = {
      projectPath: PROJECT_PATH,
      cameraId: "cam/a",
      mediaId: "media-a",
      searchRoots: ["  /media/roots "],
    };
    const spy = reply({
      job_id: "r1",
      job: pipelineJobSnapshot({ id: "r1", kind: "video_relink" }),
    });

    await expect(startVideoRelink(options)).resolves.toMatchObject({
      id: "r1",
      kind: "video_relink",
    });

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(
      `/api/video/cameras/cam%2Fa/relink/run?${PATH_QUERY}`,
    );
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      media_id: "media-a",
      search_roots: ["/media/roots"],
    });

    spy.mockClear();
    await expect(
      startVideoRelink({ ...options, searchRoots: [] }),
    ).rejects.toThrow(/search folder/);
    expect(spy).not.toHaveBeenCalled();

    reply({ ok: true });
    await expect(startVideoRelink(options)).rejects.toThrow();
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

  it("takes a suggested place just as the row showed it", async () => {
    const expected = videoCameraSyncResult();
    const spy = reply(expected);
    await expect(
      takeProposedPlace({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
        mediaId: "cam-a_m1",
        place: { lead_source_id: "mic-1", starts_at_sec: 63.24 },
      }),
    ).resolves.toEqual(expected);
    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(
      `/api/video/cameras/sync/timecode?${PATH_QUERY}`,
    );
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      camera_id: "cam-a",
      media_id: "cam-a_m1",
      lead_source_id: "mic-1",
      starts_at_sec: 63.24,
    });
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

    const found = {
      synced: ["Wide"],
      not_heard: [],
      missing: ["Guest"],
      changed: [],
      proposed: [],
    };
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
      job: IMPORT_JOB,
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
      new_people: [],
      sound_notes: [],
      present: [],
      refused: [{ label: "Bob", reason: "The disk is full." }],
      synced: ["Ann"],
      not_heard: [],
      missing: [],
      changed: [],
      proposed: [],
      sync_failed: false,
    };
    expect(parseCamerasImport(result)).toEqual(result);
    expect(() =>
      parseCamerasImport({ ...result, refused: [{ label: "Bob" }] }),
    ).toThrow(/unreadable/);
    expect(() => parseCamerasImport({ ...result, present: undefined })).toThrow(
      /unreadable/,
    );
    expect(() => parseCamerasImport({ ...result, sound_notes: [1] })).toThrow(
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

  it("starts one search for every missing file, and reads what it says", async () => {
    const spy = reply({
      job_id: "r1",
      job: pipelineJobSnapshot({ id: "r1", kind: "video_relink" }),
    });
    await expect(
      startFindMissing({ projectPath: PROJECT_PATH, searchRoots: [" /new "] }),
    ).resolves.toMatchObject({ id: "r1" });
    const [url, init] = spy.mock.calls[0]!;
    expect(url).toBe(`/api/video/cameras/relink/run?${PATH_QUERY}`);
    expect(JSON.parse(init?.body as string)).toEqual({
      search_roots: ["/new"],
    });
    await expect(
      startFindMissing({ projectPath: PROJECT_PATH, searchRoots: [" "] }),
    ).rejects.toThrow(/search folder/);
    expect(parseFindMissing({ found: 1, lines: ["Found it."] })).toEqual([
      "Found it.",
    ]);
    expect(() => parseFindMissing({ found: 1 })).toThrow(/unreadable/);
  });
});
