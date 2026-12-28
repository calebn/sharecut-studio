import { afterEach, describe, expect, it, vi } from "vitest";
import { pipelineJobSnapshot } from "../test/fixtures";
import { autoReframeResult, captionFile } from "../test/videoReframeFixtures";
import {
  autoReframeCamera,
  drawCaptionPicture,
  fetchCaptionCues,
  makeCaptionFile,
  parseAutoFrameShots,
  startAutoFrameShots,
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
      makeCaptionFile({
        projectPath: "share:guest-token",
        fmt: "srt",
        aspect: "9:16",
        highlightActiveWord: false,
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
        shotId: "shot-1",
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
      shot_id: "shot-1",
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

  it("starts an auto-frame of all shots and reads what it did", async () => {
    const job = pipelineJobSnapshot({ id: "f1", kind: "video_frame" });
    const spy = reply({ job_id: "f1", job });
    const ask = {
      projectPath: "/ep/episode.sharecut",
      aspect: "1:1",
      cameraId: null,
    } as const;
    await expect(startAutoFrameShots(ask)).resolves.toMatchObject({ id: "f1" });
    const [url, init] = spy.mock.calls[0]!;
    expect(url as string).toContain("/api/video/shots/auto-frame/run?path=");
    expect(JSON.parse(init?.body as string)).toEqual({
      aspect: "1:1",
      camera_id: null,
    });
    reply({ job: { ...job, kind: "video_sync" } });
    await expect(startAutoFrameShots(ask)).rejects.toThrow(
      "Could not track the auto-frame.",
    );
    expect(parseAutoFrameShots({ summary: "Framed the only shot." })).toBe(
      "Framed the only shot.",
    );
    expect(() => parseAutoFrameShots({})).toThrow(/unreadable/);
  });

  it("makes a caption file and rejects an unreadable answer", async () => {
    const made = captionFile();
    const spy = reply(made);
    const asked = {
      projectPath: PROJECT_PATH,
      fmt: "ass",
      aspect: "9:16",
      highlightActiveWord: true,
    } as const;
    await expect(makeCaptionFile(asked)).resolves.toEqual(made);

    const [url, init] = spy.mock.calls[0]!;
    expect(url).toBe(`/api/video/captions/file?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      fmt: "ass",
      aspect: "9:16",
      highlight_active_word: true,
    });

    reply({ ...made, output_relpath: "" });
    await expect(makeCaptionFile(asked)).rejects.toThrow(/unreadable/);
  });

  it("reads when the show has which captions", async () => {
    const cues = [
      { start_sec: 1, end_sec: 2.5, lines: ["Hello", "there"], margin_v: 0 },
    ];
    const spy = reply({ cues });
    await expect(fetchCaptionCues(PROJECT_PATH, "9:16", null)).resolves.toEqual(
      cues,
    );
    const url = `/api/video/captions/cues?${PATH_QUERY}&aspect=9%3A16`;
    expect(spy).toHaveBeenLastCalledWith(url, expect.anything());

    const tried = reply({ cues });
    await fetchCaptionCues(PROJECT_PATH, "9:16", {
      style_id: "bold",
      max_lines: 3,
    });
    expect(tried).toHaveBeenLastCalledWith(
      `${url}&style_id=bold&max_lines=3`,
      expect.anything(),
    );
  });

  it.each([{}, { cues: [{ start_sec: 1 }] }, { cues: [null] }])(
    "refuses caption times it can't read: %j",
    async (body) => {
      reply(body);
      await expect(
        fetchCaptionCues(PROJECT_PATH, "16:9", null),
      ).rejects.toThrow(/unreadable/);
    },
  );

  it("gets the drawn caption as a picture", async () => {
    const spy = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValue(new Response("png-bytes", { status: 200 }));
    const picture = await drawCaptionPicture(PROJECT_PATH, "1:1", {
      lines: ["Hello"],
      margin_v: 240,
      style_id: "clean",
    });
    expect(picture.size).toBe("png-bytes".length);
    expect(spy).toHaveBeenCalledWith(
      `/api/video/captions/picture?${PATH_QUERY}`,
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({
          aspect: "1:1",
          lines: ["Hello"],
          margin_v: 240,
          style_id: "clean",
        }),
      }),
    );
  });
});
