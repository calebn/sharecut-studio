import { afterEach, describe, expect, it, vi } from "vitest";
import {
  cutTimeline,
  videoCamera,
  videoManifest,
  videoPrepareRow,
  videoStill,
} from "../test/videoMonitorFixtures";
import {
  cancelVideoPrepare,
  fetchCameraTimelines,
  fetchVideoCameras,
  fetchVideoManifest,
  fetchVideoPrepare,
  fetchVideoStill,
  startVideoPrepare,
} from "./videoMonitor";

const PROJECT_PATH = "/episodes/ep-12/episode.sharecut";
const PATH_QUERY = `path=${encodeURIComponent(PROJECT_PATH)}`;

function reply(body: unknown, init?: ResponseInit) {
  return vi.spyOn(globalThis, "fetch").mockImplementation(
    async () =>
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

describe("videoMonitor API adapter", () => {
  it("reads cameras with project ?path= and cache: no-store", async () => {
    const cam = videoCamera();
    const spy = reply({ visible: true, cameras: [cam] });
    const controller = new AbortController();

    await expect(
      fetchVideoCameras(PROJECT_PATH, controller.signal),
    ).resolves.toEqual({ visible: true, cameras: [cam] });

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(`/api/video/cameras?${PATH_QUERY}`);
    expect(init?.signal).toBe(controller.signal);
    expect(init?.cache).toBe("no-store");
  });

  it("treats visible=false camera response cleanly as empty", async () => {
    reply({ visible: false, cameras: [videoCamera()] });
    await expect(fetchVideoCameras(PROJECT_PATH)).resolves.toEqual({
      visible: false,
      cameras: [],
    });
  });

  it("refuses blank or guest share project keys before issuing any request", async () => {
    const spy = reply({ visible: true, cameras: [] });
    await expect(fetchVideoCameras("   ")).rejects.toThrow(/episode path/);
    await expect(
      fetchVideoManifest("share:guest-token", "fp-cam-a"),
    ).rejects.toThrow(/shared view/i);
    await expect(
      fetchVideoStill("share:guest-token", "fp-cam-a", 1.5),
    ).rejects.toThrow(/shared view/i);
    expect(spy).not.toHaveBeenCalled();
  });

  it.each([
    null,
    "bad",
    [],
    { visible: "yes", cameras: [] },
    { visible: true, cameras: "nope" },
    {
      visible: true,
      cameras: [
        {
          camera_id: "",
          label: "A",
          follows_track_id: "t",
          wide: false,
          media: [],
        },
      ],
    },
  ])("rejects unreadable camera list payload: %j", async (payload) => {
    reply(payload);
    await expect(fetchVideoCameras(PROJECT_PATH)).rejects.toThrow(/unreadable/);
  });

  it("reads manifest for encoded quick_fp with project ?path=", async () => {
    const manifest = videoManifest({ quick_fp: "fp/with space" });
    const spy = reply(manifest);

    await expect(
      fetchVideoManifest(PROJECT_PATH, "fp/with space"),
    ).resolves.toEqual(manifest);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(
      `/api/video/manifest/fp%2Fwith%20space?${PATH_QUERY}`,
    );
    expect(init?.cache).toBe("no-store");
  });

  it("rejects empty quick_fp and malformed manifest payloads", async () => {
    const spy = reply(videoManifest());
    await expect(fetchVideoManifest(PROJECT_PATH, "  ")).rejects.toThrow(
      /fingerprint/,
    );
    expect(spy).not.toHaveBeenCalled();

    reply({ schema_version: 1, quick_fp: "fp-a", duration_sec: -1 });
    await expect(fetchVideoManifest(PROJECT_PATH, "fp-a")).rejects.toThrow(
      /unreadable/,
    );
  });

  it("requests a still with source_sec and ?path= and rejects invalid inputs", async () => {
    const still = videoStill();
    const spy = reply(still);

    await expect(
      fetchVideoStill(PROJECT_PATH, "fp-cam-a", 12.5),
    ).resolves.toEqual(still);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(
      `/api/video/still/fp-cam-a?source_sec=12.5&${PATH_QUERY}`,
    );
    expect(init?.cache).toBe("no-store");

    await fetchVideoStill(PROJECT_PATH, "fp-cam-a", 3, { keep: false });
    expect(spy.mock.calls[1]![0] as string).toContain(
      "source_sec=3&keep=false&",
    );

    spy.mockClear();
    await expect(fetchVideoStill(PROJECT_PATH, "fp-cam-a", -1)).rejects.toThrow(
      /non-negative/,
    );
    expect(spy).not.toHaveBeenCalled();

    reply({ quick_fp: "fp-cam-a", asset_key: "" });
    await expect(fetchVideoStill(PROJECT_PATH, "fp-cam-a", 0)).rejects.toThrow(
      /unreadable/,
    );
  });

  it("starts, reads and cancels video preparation", async () => {
    const rows = [videoPrepareRow({ state: "building", done: 1 })];
    const spy = reply({ visible: true, cameras: rows });
    const { signal } = new AbortController();

    await expect(
      startVideoPrepare(PROJECT_PATH, { playheadSec: 18.5 }, signal),
    ).resolves.toEqual(rows);
    await startVideoPrepare(PROJECT_PATH, {
      playheadSec: 0,
      retry: true,
      fullHd: true,
    });
    await expect(fetchVideoPrepare(PROJECT_PATH, signal)).resolves.toEqual(
      rows,
    );
    await expect(cancelVideoPrepare(PROJECT_PATH, signal)).resolves.toEqual(
      rows,
    );

    await fetchVideoPrepare(PROJECT_PATH, signal, { fullHd: true });
    await cancelVideoPrepare(PROJECT_PATH, signal, { fullHd: true });
    await cancelVideoPrepare(PROJECT_PATH, signal, { onlyFullHd: true });

    const calls = spy.mock.calls.map(([url, init]) => [
      init?.method ?? "GET",
      url,
      init?.body ? JSON.parse(init.body as string) : null,
    ]);
    const url = `/api/video/prepare?${PATH_QUERY}`;
    expect(calls).toEqual([
      [
        "POST",
        url,
        {
          playhead_sec: 18.5,
          retry: false,
          include_1080p: false,
          screen: expect.any(String),
        },
      ],
      [
        "POST",
        url,
        {
          playhead_sec: 0,
          retry: true,
          include_1080p: true,
          screen: expect.any(String),
        },
      ],
      ["GET", url, null],
      ["POST", `/api/video/prepare/cancel?${PATH_QUERY}`, null],
      ["GET", `/api/video/prepare?include_1080p=true&${PATH_QUERY}`, null],
      [
        "POST",
        `/api/video/prepare/cancel?include_1080p=true&${PATH_QUERY}`,
        null,
      ],
      ["POST", `/api/video/prepare/cancel?only_1080p=true&${PATH_QUERY}`, null],
    ]);
    expect(spy.mock.calls[0]![1]?.signal).toBe(signal);
  });

  it("refuses bad preparation input and unreadable answers", async () => {
    const spy = reply({ visible: false });
    await expect(startVideoPrepare("  ", { playheadSec: 0 })).rejects.toThrow(
      /episode path/,
    );
    await expect(fetchVideoPrepare("share:guest-token")).rejects.toThrow(
      /shared view/i,
    );
    for (const playheadSec of [-1, Number.NaN]) {
      await expect(
        startVideoPrepare(PROJECT_PATH, { playheadSec }),
      ).rejects.toThrow(/non-negative/);
    }
    expect(spy).not.toHaveBeenCalled();
    await expect(fetchVideoPrepare(PROJECT_PATH)).resolves.toEqual([]);

    for (const body of [
      "nope",
      { cameras: "nope" },
      { cameras: [{ ...videoPrepareRow(), state: "paused" }] },
      { cameras: [{ ...videoPrepareRow(), done: -1 }] },
    ]) {
      reply(body);
      await expect(fetchVideoPrepare(PROJECT_PATH)).rejects.toThrow(
        /unreadable/,
      );
    }
  });

  it("reads where the show uses each camera, and what is on screen", async () => {
    const row = cutTimeline();
    const picture = [
      [0, 5, "cam-a", ["cam-b"]],
      [5, 9, null, []],
    ];
    const standIns = [
      [5, 8, "cam-b"],
      [8, 9, null],
    ];
    const spy = reply({ cameras: [row], picture, stand_ins: standIns });
    await expect(fetchCameraTimelines(PROJECT_PATH)).resolves.toEqual({
      cameras: { "cam-a": row },
      picture,
      standIns,
    });
    expect(spy.mock.calls[0]?.[0]).toBe(`/api/video/timeline?${PATH_QUERY}`);
  });

  it.each([
    [null],
    [{ cameras: "nope" }],
    [{ cameras: [{ ...cutTimeline(), synced: 1 }] }],
    [{ cameras: [cutTimeline({ spans: [[0, 5, 2, 0, 1]] })] }],
    [{ cameras: [cutTimeline({ spans: [[0, 5, 0, -1, 1]] })] }],
    [{ cameras: [{ ...cutTimeline(), spans: [[0, 5, 0, 0]] }] }],
    [{ picture: "nope" }],
    [{ picture: [[0, 5, "cam-a"]] }],
    [{ picture: [[0, 5, 1, []]] }],
    [{ picture: [[0, -5, "cam-a", []]] }],
    [{ picture: [[0, 5, "cam-a", [1]]] }],
    [{ stand_ins: "nope" }],
    [{ stand_ins: [[0, 5]] }],
    [{ stand_ins: [[0, 5, 1]] }],
  ])("refuses unreadable camera timing %#", async (body) => {
    reply(body);
    await expect(fetchCameraTimelines(PROJECT_PATH)).rejects.toThrow(
      /unreadable/,
    );
  });
});
