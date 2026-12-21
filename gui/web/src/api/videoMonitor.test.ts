import { afterEach, describe, expect, it, vi } from "vitest";
import {
  videoCamera,
  videoManifest,
  videoProxyBuild,
  videoStill,
} from "../test/videoMonitorFixtures";
import {
  buildVideoProxies,
  fetchVideoCameras,
  fetchVideoManifest,
  fetchVideoStill,
} from "./videoMonitor";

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

  it("posts proxy build request with encoded quick_fp, JSON payload, and AbortSignal", async () => {
    const expected = videoProxyBuild({ quick_fp: "fp/with space" });
    const spy = reply(expected);
    const controller = new AbortController();

    await expect(
      buildVideoProxies(
        PROJECT_PATH,
        "fp/with space",
        { playheadSec: 18.5, include1080p: true, maxJobs: 4 },
        controller.signal,
      ),
    ).resolves.toEqual(expected);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(
      `/api/video/proxies/fp%2Fwith%20space/build?${PATH_QUERY}`,
    );
    expect(init?.method).toBe("POST");
    expect(init?.signal).toBe(controller.signal);
    expect(new Headers(init?.headers).get("Content-Type")).toBe(
      "application/json",
    );
    expect(typeof init?.body).toBe("string");
    expect(JSON.parse(init?.body as string)).toEqual({
      playhead_sec: 18.5,
      include_1080p: true,
      max_jobs: 4,
    });
  });

  it("validates proxy build inputs and rejects malformed responses", async () => {
    const spy = reply(videoProxyBuild());
    await expect(buildVideoProxies("  ", "fp-cam-a")).rejects.toThrow(
      /episode path/,
    );
    await expect(
      buildVideoProxies("share:guest-token", "fp-cam-a"),
    ).rejects.toThrow(/shared view/i);
    await expect(buildVideoProxies(PROJECT_PATH, "   ")).rejects.toThrow(
      /fingerprint/,
    );
    await expect(
      buildVideoProxies(PROJECT_PATH, "fp-cam-a", { playheadSec: -1 }),
    ).rejects.toThrow(/non-negative/);
    await expect(
      buildVideoProxies(PROJECT_PATH, "fp-cam-a", { playheadSec: Number.NaN }),
    ).rejects.toThrow(/non-negative/);
    await expect(
      buildVideoProxies(PROJECT_PATH, "fp-cam-a", { maxJobs: 1.5 }),
    ).rejects.toThrow(/whole number/);
    expect(spy).not.toHaveBeenCalled();

    reply({ quick_fp: "fp-cam-a", outcomes: "nope" });
    await expect(buildVideoProxies(PROJECT_PATH, "fp-cam-a")).rejects.toThrow(
      /unreadable/,
    );
  });

  it("accepts optional null/valid framing_default and rejects malformed framing_default", async () => {
    const camNull = videoCamera({ framing_default: null });
    reply({ visible: true, cameras: [camNull] });
    await expect(fetchVideoCameras(PROJECT_PATH)).resolves.toEqual({
      visible: true,
      cameras: [camNull],
    });

    const camSaved = videoCamera({
      framing_default: { aspect: "9:16", cx: 0.42, cy: 0.36, zoom: 1.25 },
    });
    reply({ visible: true, cameras: [camSaved] });
    await expect(fetchVideoCameras(PROJECT_PATH)).resolves.toEqual({
      visible: true,
      cameras: [camSaved],
    });

    for (const badFraming of [
      "bad",
      { aspect: "4:5", cx: 0.5, cy: 0.5, zoom: 1.0 },
      { aspect: "9:16", cx: -0.1, cy: 0.5, zoom: 1.0 },
      { aspect: "9:16", cx: 0.5, cy: 1.2, zoom: 1.0 },
      { aspect: "9:16", cx: 0.5, cy: 0.5, zoom: 0.9 },
    ]) {
      reply({
        visible: true,
        cameras: [
          {
            ...videoCamera(),
            framing_default: badFraming,
          },
        ],
      });
      await expect(fetchVideoCameras(PROJECT_PATH)).rejects.toThrow(
        /unreadable/,
      );
    }
  });
});
