import { afterEach, describe, expect, it, vi } from "vitest";
import {
  overlayLayoutPlanResponse,
  overlayListResponse,
} from "../test/videoOverlaysFixtures";
import {
  endOverlayCopy,
  fetchOverlayCopy,
  fetchVideoOverlays,
  keepOverlayFile,
  pickOverlayFile,
  planVideoOverlayLayout,
} from "./videoOverlays";

const PROJECT_PATH = "/episodes/ep 18/episode.sharecut";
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

describe("videoOverlays API adapter", () => {
  it("refuses blank or guest project keys before issuing any request", async () => {
    const spy = reply(overlayListResponse());
    await expect(fetchVideoOverlays({ projectPath: "   " })).rejects.toThrow(
      /episode path/,
    );
    await expect(
      fetchVideoOverlays({ projectPath: "share:guest-token" }),
    ).rejects.toThrow();
    await expect(
      planVideoOverlayLayout({ projectPath: "record:rec-token" }),
    ).rejects.toThrow();
    expect(spy).not.toHaveBeenCalled();
  });

  it("fetchVideoOverlays encodes query params, preserves visible === false, and rejects invalid visible", async () => {
    const controller = new AbortController();
    const expected = overlayListResponse({
      aspect: "9:16",
      width: 1080,
      height: 1920,
    });
    const spy = reply(expected);

    const actual = await fetchVideoOverlays({
      projectPath: PROJECT_PATH,
      aspect: "9:16",
      width: 1080,
      height: 1920,
      signal: controller.signal,
    });
    expect(actual).toEqual(expected);
    const [url, init] = spy.mock.calls[0] ?? [];
    expect(url).toBe(
      `/api/video/overlays?${PATH_QUERY}&aspect=9%3A16&width=1080&height=1920`,
    );
    expect(init?.signal).toBe(controller.signal);

    vi.restoreAllMocks();
    reply({ visible: false });
    const hidden = await fetchVideoOverlays({ projectPath: PROJECT_PATH });
    expect(hidden.visible).toBe(false);
    expect(hidden.overlays).toEqual([]);

    vi.restoreAllMocks();
    reply({ visible: "true" });
    await expect(
      fetchVideoOverlays({ projectPath: PROJECT_PATH }),
    ).rejects.toThrow("Invalid video overlays response.");
  });

  it("rejects a canvas size that is not a positive whole number", async () => {
    const spy = reply(overlayListResponse());
    await expect(
      fetchVideoOverlays({ projectPath: PROJECT_PATH, width: 0 }),
    ).rejects.toThrow("Canvas width must be a positive whole number.");
    expect(spy).not.toHaveBeenCalled();
  });

  it("planVideoOverlayLayout sends the canvas for its aspect", async () => {
    const layoutExpected = overlayLayoutPlanResponse();
    const layoutSpy = reply(layoutExpected);
    const layoutActual = await planVideoOverlayLayout({
      projectPath: PROJECT_PATH,
      tSec: 3,
      aspect: "4:5",
      fitMode: "contain",
    });
    expect(layoutActual).toEqual(layoutExpected);
    const [layoutUrl, layoutInit] = layoutSpy.mock.calls[0] ?? [];
    expect(layoutUrl).toBe(`/api/video/overlays/layout?${PATH_QUERY}`);
    expect(typeof layoutInit?.body).toBe("string");
    expect(JSON.parse(layoutInit?.body as string)).toMatchObject({
      t_sec: 3,
      aspect: "4:5",
      width: 1080,
      height: 1350,
      fit_mode: "contain",
    });
  });

  it("asks for a picture or video in the computer's own window", async () => {
    const spy = reply({ path: "/a/B.mov", kind: "broll", duration_sec: 6.5 });
    await expect(pickOverlayFile()).resolves.toEqual({
      chosen: { path: "/a/B.mov", kind: "broll", durationSec: 6.5 },
    });
    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe("/api/video/overlays/pick");
    expect(JSON.parse(init?.body as string)).toEqual({});

    const still = reply({
      path: "/a/b.png",
      kind: "still",
      duration_sec: null,
    });
    await expect(pickOverlayFile("still")).resolves.toEqual({
      chosen: { path: "/a/b.png", kind: "still", durationSec: null },
    });
    expect(JSON.parse(still.mock.lastCall?.[1]?.body as string)).toEqual({
      kind: "still",
    });
    reply({ cancelled: true });
    await expect(pickOverlayFile()).resolves.toEqual({ cancelled: true });
    reply({ unavailable: true, detail: "no dialog" });
    await expect(pickOverlayFile()).resolves.toEqual({ unavailable: true });
    reply({ path: "/a/b.png", kind: "lower_third", duration_sec: null });
    await expect(pickOverlayFile()).rejects.toThrow(/unreadable/);
  });

  it("names a kept file as an overlay command takes it", async () => {
    const kept = {
      ref: "beach",
      media_path: "raw/overlays/B.mov",
      kind: "broll",
    };
    const spy = reply(kept);
    await expect(
      keepOverlayFile(PROJECT_PATH, "/a/B.mov", "broll", "copy-1234"),
    ).resolves.toEqual(kept);
    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(`/api/video/overlays/files?${PATH_QUERY}`);
    expect(JSON.parse(init?.body as string)).toEqual({
      file: "/a/B.mov",
      kind: "broll",
      copy_id: "copy-1234",
    });
    reply({ ...kept, media_path: undefined });
    await expect(
      keepOverlayFile(PROJECT_PATH, "/a/B.mov", "broll", "copy-1234"),
    ).rejects.toThrow(/unreadable/);
  });

  it("asks how far a copy is, and ends it", async () => {
    const far = { read_bytes: 7, total_bytes: 9 };
    const asked = reply(far);
    await expect(fetchOverlayCopy("copy-1234")).resolves.toEqual(far);
    const path = "/api/video/overlays/files/copy-1234";
    expect(asked.mock.calls[0]?.[0]).toBe(path);
    reply({ read_bytes: 7 });
    await expect(fetchOverlayCopy("copy-1234")).rejects.toThrow(/unreadable/);
    const ended = reply(far);
    await endOverlayCopy("copy-1234");
    expect(ended.mock.calls.at(-1)?.[0]).toBe(path);
    expect(ended.mock.calls.at(-1)?.[1]?.method).toBe("DELETE");
  });
});
