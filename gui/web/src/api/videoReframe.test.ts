import { afterEach, describe, expect, it, vi } from "vitest";
import {
  autoReframeResult,
  renderedCaptions,
} from "../test/videoReframeFixtures";
import { autoReframeCamera, renderVideoCaptions } from "./videoReframe";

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

describe("videoReframe API adapter", () => {
  it("refuses blank or guest share project keys before issuing any request", async () => {
    const spy = reply(autoReframeResult());
    await expect(
      autoReframeCamera({
        projectPath: "   ",
        cameraId: "cam-a",
        aspect: "9:16",
      }),
    ).rejects.toThrow(/episode path/);
    await expect(
      autoReframeCamera({
        projectPath: "share:guest-token",
        cameraId: "cam-a",
        aspect: "9:16",
      }),
    ).rejects.toThrow(/shared view/i);
    await expect(
      renderVideoCaptions({
        projectPath: "share:guest-token",
      }),
    ).rejects.toThrow(/shared view/i);
    expect(spy).not.toHaveBeenCalled();
  });

  it("posts auto-reframe and validates response payload", async () => {
    const expected = autoReframeResult();
    const spy = reply(expected);

    await expect(
      autoReframeCamera({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
        aspect: "9:16",
      }),
    ).resolves.toEqual(expected);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(
      `/api/video/cameras/cam-a/auto-reframe?${PATH_QUERY}`,
    );
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      aspect: "9:16",
    });

    reply({ camera_id: "cam-a", pixel_crop: { width: 0 } });
    await expect(
      autoReframeCamera({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
        aspect: "9:16",
      }),
    ).rejects.toThrow(/unreadable/);
  });

  it("renders project captions and rejects malformed payloads", async () => {
    const rendered = renderedCaptions();
    const spy = reply(rendered);
    await expect(
      renderVideoCaptions({
        projectPath: PROJECT_PATH,
        fmt: "ass",
        aspect: "9:16",
        highlightActiveWord: true,
      }),
    ).resolves.toEqual(rendered);

    expect(spy.mock.calls[0]![0]).toBe(
      `/api/video/captions/render?${PATH_QUERY}`,
    );
    expect(spy.mock.calls[0]![1]?.method).toBe("POST");

    reply({ fmt: "bad", aspect: "9:16" });
    await expect(
      renderVideoCaptions({ projectPath: PROJECT_PATH }),
    ).rejects.toThrow(/unreadable/);
  });
});
