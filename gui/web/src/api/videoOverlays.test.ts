import { afterEach, describe, expect, it, vi } from "vitest";
import {
  overlayLayoutPlanResponse,
  overlayListResponse,
} from "../test/videoOverlaysFixtures";
import { fetchVideoOverlays, planVideoOverlayLayout } from "./videoOverlays";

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
});
