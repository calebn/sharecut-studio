import { afterEach, describe, expect, it, vi } from "vitest";
import {
  overlayEntry,
  overlayLayoutPlanResponse,
  overlayListResponse,
  overlayMutationResponse,
  overlayRippleResponse,
} from "../test/videoOverlaysFixtures";
import {
  addVideoOverlay,
  fetchVideoOverlays,
  planVideoOverlayLayout,
  removeVideoOverlay,
  rippleVideoOverlays,
  updateVideoOverlay,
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
      removeVideoOverlay({
        projectPath: "record:rec-token",
        overlayId: "ov-1",
      }),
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

  it("addVideoOverlay validates bounds before fetch and sends strict payload", async () => {
    const spy = reply(overlayMutationResponse());

    await expect(
      addVideoOverlay({
        projectPath: PROJECT_PATH,
        kind: "lower_third",
        ref: "speaker-1",
        startSec: 10,
        endSec: 5,
      }),
    ).rejects.toThrow("Overlay end time must be after start time.");
    expect(spy).not.toHaveBeenCalled();

    const actual = await addVideoOverlay({
      projectPath: PROJECT_PATH,
      kind: "lower_third",
      ref: "speaker-1",
      startSec: 2,
      endSec: 6,
      displayName: "Ada Lovelace",
      subtitle: "Host",
      alignment: "center",
      z: 1,
    });
    expect(actual.operation).toBe("add");
    const [url, init] = spy.mock.calls[0] ?? [];
    expect(url).toBe(`/api/video/overlays?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
    expect(typeof init?.body).toBe("string");
    expect(JSON.parse(init?.body as string)).toMatchObject({
      kind: "lower_third",
      ref: "speaker-1",
      start_sec: 2,
      end_sec: 6,
      z: 1,
      display_name: "Ada Lovelace",
      subtitle: "Host",
      alignment: "center",
    });
  });

  it("updateVideoOverlay and removeVideoOverlay target encoded overlay_id", async () => {
    const updated = overlayMutationResponse({
      operation: "update",
      overlay_id: "ov/1",
      overlay: overlayEntry({ id: "ov/1", z: 2 }),
      overlays: [overlayEntry({ id: "ov/1", z: 2 })],
    });
    const patchSpy = reply(updated);

    const patchRes = await updateVideoOverlay({
      projectPath: PROJECT_PATH,
      overlayId: "ov/1",
      startSec: 3,
      endSec: 8,
      z: 2,
      mediaPath: "   ",
      aspect: "9:16",
    });
    expect(patchRes.operation).toBe("update");
    const [patchUrl, patchInit] = patchSpy.mock.calls[0] ?? [];
    expect(patchUrl).toBe(`/api/video/overlays/ov%2F1?${PATH_QUERY}`);
    expect(patchInit?.method).toBe("PATCH");
    expect(typeof patchInit?.body).toBe("string");
    const patchBody = JSON.parse(patchInit?.body as string) as Record<
      string,
      unknown
    >;
    expect(patchBody).toMatchObject({
      aspect: "9:16",
      width: 1080,
      height: 1920,
    });
    expect("media_path" in patchBody).toBe(false);

    await expect(
      addVideoOverlay({
        projectPath: PROJECT_PATH,
        kind: "still",
        ref: "still-1",
        startSec: 1,
        endSec: 4,
        z: -1,
      }),
    ).rejects.toThrow(
      "Overlay z-index must be zero or a positive whole number.",
    );
    await expect(
      fetchVideoOverlays({ projectPath: PROJECT_PATH, width: 0 }),
    ).rejects.toThrow("Canvas width must be a positive whole number.");

    vi.restoreAllMocks();
    const removed = overlayMutationResponse({
      operation: "remove",
      overlay_id: "ov-1",
      overlay: null,
      overlays: [],
    });
    const delSpy = reply(removed);
    const delRes = await removeVideoOverlay({
      projectPath: PROJECT_PATH,
      overlayId: "ov-1",
    });
    expect(delRes.operation).toBe("remove");
    const [delUrl, delInit] = delSpy.mock.calls[0] ?? [];
    expect(delUrl).toBe(`/api/video/overlays/ov-1?${PATH_QUERY}`);
    expect(delInit?.method).toBe("DELETE");
  });

  it("planVideoOverlayLayout and rippleVideoOverlays validate requests and responses", async () => {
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

    vi.restoreAllMocks();
    const rippleExpected = overlayRippleResponse();
    const rippleSpy = reply(rippleExpected);
    const rippleActual = await rippleVideoOverlays({
      projectPath: PROJECT_PATH,
      edits: [{ start_sec: 0, end_sec: 1 }],
      coordinateSpace: "sequential",
    });
    expect(rippleActual).toEqual(rippleExpected);
    const [rippleUrl] = rippleSpy.mock.calls[0] ?? [];
    expect(rippleUrl).toBe(`/api/video/overlays/ripple?${PATH_QUERY}`);
  });
});
