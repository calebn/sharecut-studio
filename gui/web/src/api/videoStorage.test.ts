import { afterEach, describe, expect, it, vi } from "vitest";
import {
  otherPreviews,
  videoEvictionResult,
  videoStorageStatus,
} from "../test/videoStorageFixtures";
import {
  clearOtherPreviews,
  evictVideoStorage,
  fetchActiveVideoQuickFps,
  fetchOtherPreviews,
  fetchVideoStorage,
} from "./videoStorage";

const PROJECT_PATH = "/Users/ada/Episodes/ep 12/episode.sharecut";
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

describe("videoStorage API adapter", () => {
  it("reads storage status with project ?path= without caching and passes abort signal", async () => {
    const status = videoStorageStatus();
    const spy = reply(status);
    const controller = new AbortController();

    await expect(
      fetchVideoStorage(PROJECT_PATH, controller.signal),
    ).resolves.toEqual(status);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(`/api/video/storage?${PATH_QUERY}`);
    expect(init?.signal).toBe(controller.signal);
    expect(init?.cache).toBe("no-store");
  });

  it("refuses blank or guest share project keys before issuing requests", async () => {
    const spy = reply(videoStorageStatus());
    await expect(fetchVideoStorage("   ")).rejects.toThrow(/episode path/);
    await expect(
      evictVideoStorage({ projectPath: "share:guest-token", targetBytes: 0 }),
    ).rejects.toThrow(/shared view/i);
    expect(spy).not.toHaveBeenCalled();
  });

  it.each([null, "bad", [], { total_used_bytes: 10 }, { visible: "yes" }])(
    "rejects unreadable storage payload: %j",
    async (payload) => {
      reply(payload);
      await expect(fetchVideoStorage(PROJECT_PATH)).rejects.toThrow(
        /unreadable/,
      );
    },
  );

  it("reads active camera quick_fps without caching and deduplicates non-empty values", async () => {
    const spy = reply({
      visible: true,
      cameras: [
        {
          camera_id: "cam-a",
          label: "Camera A",
          follows_track_id: "t1",
          wide: false,
          media: [
            { media_id: "m1", quick_fp: "fp-alpha" },
            { media_id: "m2", quick_fp: "  " },
            { media_id: "m3", quick_fp: null },
          ],
        },
        {
          camera_id: "cam-b",
          label: "Camera B",
          follows_track_id: "t2",
          wide: true,
          media: [
            { media_id: "m4", quick_fp: "fp-alpha" },
            { media_id: "m5", quick_fp: "fp-beta" },
          ],
        },
      ],
    });
    const controller = new AbortController();

    await expect(
      fetchActiveVideoQuickFps(PROJECT_PATH, controller.signal),
    ).resolves.toEqual(["fp-alpha", "fp-beta"]);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(`/api/video/cameras?${PATH_QUERY}`);
    expect(init?.signal).toBe(controller.signal);
    expect(init?.cache).toBe("no-store");
  });

  it.each([{ visible: false }, { visible: true, cameras: [] }])(
    "returns an empty quick_fp list when cameras are absent or empty: %j",
    async (payload) => {
      reply(payload);
      await expect(fetchActiveVideoQuickFps(PROJECT_PATH)).resolves.toEqual([]);
    },
  );

  it.each([null, [], { cameras: "not-an-array" }])(
    "rejects unreadable cameras payload: %j",
    async (payload) => {
      reply(payload);
      await expect(fetchActiveVideoQuickFps(PROJECT_PATH)).rejects.toThrow(
        /unreadable/,
      );
    },
  );

  it("posts eviction with ?path= and explicit empty active_quick_fps when omitted", async () => {
    const result = videoEvictionResult();
    const spy = reply(result);

    await expect(
      evictVideoStorage({ projectPath: PROJECT_PATH }),
    ).resolves.toEqual(result);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(`/api/video/storage/evict?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      active_quick_fps: [],
    });
  });

  it("posts eviction with active_quick_fps and target_bytes", async () => {
    const result = videoEvictionResult();
    const spy = reply(result);

    await expect(
      evictVideoStorage({
        projectPath: PROJECT_PATH,
        activeQuickFps: ["fp-1", "fp-2"],
        targetBytes: 0,
      }),
    ).resolves.toEqual(result);

    const [, init] = spy.mock.calls[0]!;
    expect(JSON.parse(init?.body as string)).toEqual({
      active_quick_fps: ["fp-1", "fp-2"],
      target_bytes: 0,
    });
  });

  it("counts and clears the project's own 1080p files when they are not kept", async () => {
    const spy = reply(videoStorageStatus());
    await fetchVideoStorage(PROJECT_PATH, undefined, false);
    expect(spy.mock.calls[0]?.[0]).toMatch(/&keep_1080p=false$/);
    await evictVideoStorage({
      projectPath: PROJECT_PATH,
      keepFullHd: false,
    }).catch(() => undefined);
    expect(JSON.parse(spy.mock.calls[1]?.[1]?.body as string)).toEqual({
      active_quick_fps: [],
      keep_1080p: false,
    });
  });

  it("propagates coded host errors from eviction", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ detail: "This project has no video." }), {
        status: 409,
        headers: {
          "Content-Type": "application/json",
          "X-Sharecut-Error-Code": "no_video",
        },
      }),
    );

    await expect(
      evictVideoStorage({
        projectPath: PROJECT_PATH,
        activeQuickFps: ["fp-1"],
      }),
    ).rejects.toMatchObject({
      code: "no_video",
      status: 409,
    });
  });

  it("rejects an unreadable eviction payload", async () => {
    reply({ evicted_quick_fps: [] });
    await expect(
      evictVideoStorage({ projectPath: PROJECT_PATH }),
    ).rejects.toThrow(/unreadable/);
  });

  it("reads and clears the previews of other episodes for the open one", async () => {
    const others = otherPreviews({ episodes: 2, bytes: 10 });
    const read = reply(others);
    await expect(fetchOtherPreviews(PROJECT_PATH)).resolves.toEqual(others);
    expect(read.mock.calls[0]![0]).toBe(
      `/api/video/storage/others?${PATH_QUERY}`,
    );
    const again = reply(others);
    await fetchOtherPreviews(PROJECT_PATH, undefined, true);
    expect(again.mock.lastCall![0]).toBe(
      `/api/video/storage/others?${PATH_QUERY}&again=true`,
    );
    const done = { bytes_freed: 7, episodes_not_reached: 1 };
    const cleared = reply(done);
    await expect(clearOtherPreviews(PROJECT_PATH)).resolves.toEqual(done);
    const [url, init] = cleared.mock.lastCall!;
    expect(url).toBe(`/api/video/storage/others/clear?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
  });

  it.each([null, { visible: false }, { episodes: 1, bytes: "2" }])(
    "rejects unreadable answers about other episodes: %j",
    async (payload) => {
      reply(payload);
      await expect(fetchOtherPreviews(PROJECT_PATH)).rejects.toThrow(
        /unreadable/,
      );
      reply(payload);
      await expect(clearOtherPreviews(PROJECT_PATH)).rejects.toThrow(
        /unreadable/,
      );
    },
  );
});
