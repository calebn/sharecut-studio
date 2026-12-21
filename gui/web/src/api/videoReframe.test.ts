import { afterEach, describe, expect, it, vi } from "vitest";
import {
  autoReframeResult,
  captionsConfig,
  reframeUpdate,
  renderedCaptions,
} from "../test/videoReframeFixtures";
import {
  autoReframeCamera,
  configureVideoCaptions,
  fetchVideoCaptionsConfig,
  renderVideoCaptions,
  setCameraReframe,
  setShotReframe,
} from "./videoReframe";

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
    const spy = reply(reframeUpdate());
    await expect(
      setCameraReframe({
        projectPath: "   ",
        cameraId: "cam-a",
        framing: { aspect: "16:9", cx: 0.5, cy: 0.5, zoom: 1 },
      }),
    ).rejects.toThrow(/episode path/);
    await expect(
      setCameraReframe({
        projectPath: "share:guest-token",
        cameraId: "cam-a",
        framing: null,
      }),
    ).rejects.toThrow(/shared view/i);
    await expect(
      setShotReframe({
        projectPath: "share:guest-token",
        shotId: "shot-1",
        framing: null,
      }),
    ).rejects.toThrow(/shared view/i);
    await expect(
      autoReframeCamera({
        projectPath: "share:guest-token",
        cameraId: "cam-a",
        aspect: "9:16",
        applyToCamera: false,
      }),
    ).rejects.toThrow(/shared view/i);
    await expect(
      configureVideoCaptions({
        projectPath: "share:guest-token",
        enabled: true,
      }),
    ).rejects.toThrow(/shared view/i);
    await expect(
      renderVideoCaptions({
        projectPath: "share:guest-token",
      }),
    ).rejects.toThrow(/shared view/i);
    expect(spy).not.toHaveBeenCalled();
  });

  it("sets and clears per-camera reframe via PUT /api/video/cameras/{id}/reframe", async () => {
    const expected = reframeUpdate();
    const spy = reply(expected);
    const controller = new AbortController();

    await expect(
      setCameraReframe({
        projectPath: PROJECT_PATH,
        cameraId: "cam/a",
        framing: { aspect: "9:16", cx: 0.5, cy: 0.42, zoom: 1.25 },
        signal: controller.signal,
      }),
    ).resolves.toEqual(expected);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(
      `/api/video/cameras/cam%2Fa/reframe?${PATH_QUERY}`,
    );
    expect(init?.method).toBe("PUT");
    expect(init?.signal).toBe(controller.signal);
    expect(JSON.parse(init?.body as string)).toEqual({
      framing: { aspect: "9:16", cx: 0.5, cy: 0.42, zoom: 1.25 },
    });

    await expect(
      setCameraReframe({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
        framing: { aspect: "16:9", cx: 1.5, cy: 0.5, zoom: 1 },
      }),
    ).rejects.toThrow(/between 0 and 1/);
  });

  it("sets and clears per-shot reframe via PUT /api/video/shots/{id}/reframe", async () => {
    const expected = reframeUpdate({
      target_kind: "shot",
      target_id: "shot-1",
    });
    const spy = reply(expected);

    await expect(
      setShotReframe({
        projectPath: PROJECT_PATH,
        shotId: "shot-1",
        framing: null,
        aspect: "1:1",
      }),
    ).resolves.toEqual(expected);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(`/api/video/shots/shot-1/reframe?${PATH_QUERY}`);
    expect(init?.method).toBe("PUT");
    expect(JSON.parse(init?.body as string)).toEqual({
      framing: null,
      aspect: "1:1",
    });

    spy.mockClear();
    await expect(
      setShotReframe({
        projectPath: PROJECT_PATH,
        shotId: "shot-1",
        framing: {},
      }),
    ).rejects.toThrow(/At least one aspect/);
    await expect(
      setShotReframe({
        projectPath: PROJECT_PATH,
        shotId: "shot-1",
        framing: {
          "16:9": { aspect: "9:16", cx: 0.5, cy: 0.5, zoom: 1 },
        },
      }),
    ).rejects.toThrow(/match its aspect key/);
    expect(spy).not.toHaveBeenCalled();
  });

  it("posts auto-reframe dry-run/apply and validates response payload", async () => {
    const expected = autoReframeResult({ applied: true });
    const spy = reply(expected);

    await expect(
      autoReframeCamera({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
        aspect: "9:16",
        applyToCamera: true,
      }),
    ).resolves.toEqual(expected);

    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toBe(
      `/api/video/cameras/cam-a/auto-reframe?${PATH_QUERY}`,
    );
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      aspect: "9:16",
      apply_to_camera: true,
    });

    reply({ camera_id: "cam-a", pixel_crop: { width: 0 } });
    await expect(
      autoReframeCamera({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
        aspect: "9:16",
        applyToCamera: false,
      }),
    ).rejects.toThrow(/unreadable/);

    spy.mockClear();
    await expect(
      autoReframeCamera({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
        aspect: "4:5",
        applyToCamera: true,
      }),
    ).rejects.toThrow(/16:9, 9:16, or 1:1/);
    await expect(fetchVideoCaptionsConfig("   ")).rejects.toThrow(
      /episode path/,
    );
    await expect(fetchVideoCaptionsConfig("share:guest-token")).rejects.toThrow(
      /shared view/i,
    );
    expect(spy).not.toHaveBeenCalled();
  });

  it("reads, configures, and renders project captions and rejects malformed payloads", async () => {
    const cfg = captionsConfig();
    const spy = reply(cfg);

    await expect(fetchVideoCaptionsConfig(PROJECT_PATH)).resolves.toEqual(cfg);
    expect(spy.mock.calls[0]![0]).toBe(
      `/api/video/captions/config?${PATH_QUERY}`,
    );
    expect(spy.mock.calls[0]![1]?.method).toBeUndefined();
    expect(spy.mock.calls[0]![1]?.cache).toBe("no-store");

    reply({ enabled: true, max_lines: 0 });
    await expect(fetchVideoCaptionsConfig(PROJECT_PATH)).rejects.toThrow(
      /unreadable/,
    );

    reply(cfg);
    await expect(
      configureVideoCaptions({
        projectPath: PROJECT_PATH,
        enabled: true,
        styleId: "default",
        maxLines: 2,
      }),
    ).resolves.toEqual(cfg);

    expect(spy.mock.calls[2]![0]).toBe(
      `/api/video/captions/config?${PATH_QUERY}`,
    );
    expect(spy.mock.calls[2]![1]?.method).toBe("PUT");

    await expect(
      configureVideoCaptions({
        projectPath: PROJECT_PATH,
        enabled: true,
        maxLines: 0,
      }),
    ).rejects.toThrow(/at least 1/);

    const rendered = renderedCaptions();
    reply(rendered);
    await expect(
      renderVideoCaptions({
        projectPath: PROJECT_PATH,
        fmt: "ass",
        aspect: "9:16",
        highlightActiveWord: true,
      }),
    ).resolves.toEqual(rendered);

    expect(spy.mock.calls[3]![0]).toBe(
      `/api/video/captions/render?${PATH_QUERY}`,
    );
    expect(spy.mock.calls[3]![1]?.method).toBe("POST");

    reply({ fmt: "bad", aspect: "9:16" });
    await expect(
      renderVideoCaptions({ projectPath: PROJECT_PATH }),
    ).rejects.toThrow(/unreadable/);
  });
});
