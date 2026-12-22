import { afterEach, describe, expect, it, vi } from "vitest";
import { pipelineJobSnapshot } from "../test/fixtures";
import {
  socialVideoClipPlanResult,
  socialVideoClipRenderResult,
  videoExportPlanResult,
  videoExportReadiness,
  videoExportRenderResult,
  videoHandoffResult,
} from "../test/videoExportFixtures";
import {
  exportVideoHandoff,
  fetchVideoExportReadiness,
  parseSocialClipRenderResponse,
  parseVideoRenderResponse,
  planVideoExport,
  planVideoSocialClip,
  startVideoExport,
  startVideoSocialClip,
} from "./videoExport";

const PROJECT_PATH = "/episodes/ep 12/episode.sharecut";
const PATH_QUERY = `path=${encodeURIComponent(PROJECT_PATH)}`;

const JOB = pipelineJobSnapshot({ id: "v1", kind: "video_export" });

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

describe("videoExport API adapter", () => {
  it("refuses blank or guest project keys before issuing any request", async () => {
    const spy = reply(videoExportReadiness());
    await expect(
      fetchVideoExportReadiness({ projectPath: "   " }),
    ).rejects.toThrow(/episode path/);
    await expect(
      fetchVideoExportReadiness({ projectPath: "share:guest-token" }),
    ).rejects.toThrow();
    await expect(
      planVideoExport({ projectPath: "record:rec-token" }),
    ).rejects.toThrow();
    await expect(startVideoExport({ projectPath: "   " })).rejects.toThrow(
      /episode path/,
    );
    await expect(
      startVideoSocialClip({
        projectPath: "share:guest-token",
        clipId: "clip-1",
        startSec: 0,
        endSec: 5,
      }),
    ).rejects.toThrow();
    expect(spy).not.toHaveBeenCalled();
  });

  it("fetchVideoExportReadiness encodes path and preset_id and forwards signal", async () => {
    const controller = new AbortController();
    const expected = videoExportReadiness({ preset_id: "youtube_4k" });
    const spy = reply(expected);

    const actual = await fetchVideoExportReadiness({
      projectPath: PROJECT_PATH,
      presetId: "youtube_4k",
      signal: controller.signal,
    });

    expect(actual).toEqual(expected);
    const [url, init] = spy.mock.calls[0] ?? [];
    expect(url).toBe(
      `/api/video/export/readiness?${PATH_QUERY}&preset_id=youtube_4k`,
    );
    expect(init?.signal).toBe(controller.signal);
  });

  it("fetchVideoExportReadiness preserves strict visible === false normalization", async () => {
    reply({ visible: false });

    const actual = await fetchVideoExportReadiness({
      projectPath: PROJECT_PATH,
    });

    expect(actual.visible).toBe(false);
    expect(actual.status).toBe("blocked");
    expect(actual.blockers).toEqual([]);
  });

  it("fetchVideoExportReadiness rejects malformed or non-boolean visible payloads", async () => {
    reply({ visible: "yes" });
    await expect(
      fetchVideoExportReadiness({ projectPath: PROJECT_PATH }),
    ).rejects.toThrow("Invalid video export readiness payload.");

    vi.restoreAllMocks();
    reply({
      visible: true,
      preset_id: "youtube_1080p",
      status: "ready",
    });
    await expect(
      fetchVideoExportReadiness({ projectPath: PROJECT_PATH }),
    ).rejects.toThrow("Invalid video export readiness payload.");
  });

  it("exportVideoHandoff sends strict payload and validates response", async () => {
    const expected = videoHandoffResult({
      format: "fcpxml",
      output_relpath: "export/timeline.fcpxml",
    });
    const spy = reply(expected);

    const actual = await exportVideoHandoff({
      projectPath: PROJECT_PATH,
      fmt: "fcpxml",
      outputPath: "export/timeline.fcpxml",
      masterAudioPath: "export/master.wav",
    });

    expect(actual).toEqual(expected);
    const [url, init] = spy.mock.calls[0] ?? [];
    expect(url).toBe(`/api/video/export/handoff?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
    expect(typeof init?.body).toBe("string");
    expect(JSON.parse(init?.body as string)).toEqual({
      fmt: "fcpxml",
      output_path: "export/timeline.fcpxml",
      master_audio_path: "export/master.wav",
    });
  });

  it("exportVideoHandoff rejects malformed payload", async () => {
    reply({ format: "edl" });
    await expect(
      exportVideoHandoff({ projectPath: PROJECT_PATH, fmt: "otio" }),
    ).rejects.toThrow("Invalid video handoff export payload.");
  });

  it("planVideoExport sends strict payload and validates nested plan", async () => {
    const expected = videoExportPlanResult({ preset_id: "youtube_4k" });
    const spy = reply(expected);

    const actual = await planVideoExport({
      projectPath: PROJECT_PATH,
      presetId: "youtube_4k",
      allowHevcHardware: true,
      cachedChunkHashes: ["chunk-hash-0"],
    });

    expect(actual).toEqual(expected);
    const [url, init] = spy.mock.calls[0] ?? [];
    expect(url).toBe(`/api/video/export/plan?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
    expect(typeof init?.body).toBe("string");
    expect(JSON.parse(init?.body as string)).toEqual({
      preset_id: "youtube_4k",
      allow_hevc_hardware: true,
      cached_chunk_hashes: ["chunk-hash-0"],
    });
  });

  it("planVideoSocialClip enforces client bounds before request and parses sidecar plan", async () => {
    const spy = reply(socialVideoClipPlanResult());

    await expect(
      planVideoSocialClip({
        projectPath: PROJECT_PATH,
        clipId: "   ",
        startSec: 0,
        endSec: 10,
      }),
    ).rejects.toThrow("A valid social clip ID is required.");

    await expect(
      planVideoSocialClip({
        projectPath: PROJECT_PATH,
        clipId: "clip-1",
        startSec: 20,
        endSec: 15,
      }),
    ).rejects.toThrow("Social clip end time must be after start time.");
    expect(spy).not.toHaveBeenCalled();

    const actual = await planVideoSocialClip({
      projectPath: PROJECT_PATH,
      clipId: "clip-1",
      startSec: 12,
      endSec: 42,
      presetId: "social_vertical",
      writeSidecar: true,
    });

    expect(actual).toEqual(socialVideoClipPlanResult());
    const [url, init] = spy.mock.calls[0] ?? [];
    expect(url).toBe(`/api/video/export/social-clip?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
    expect(typeof init?.body).toBe("string");
    expect(JSON.parse(init?.body as string)).toEqual({
      clip_id: "clip-1",
      start_sec: 12,
      end_sec: 42,
      preset_id: "social_vertical",
      write_sidecar: true,
    });
  });

  it("startVideoExport posts render options and returns the job", async () => {
    const spy = reply({ job_id: "v1", job: JOB });

    const actual = await startVideoExport({
      projectPath: PROJECT_PATH,
      presetId: "youtube_4k",
      outputPath: "deliverables/ep12.mp4",
      masterAudioPath: "export/master.wav",
      cacheDirRel: "cache/custom",
      allowHevcHardware: true,
      requireMasterAudio: false,
    });

    expect(actual).toEqual(JOB);
    const [url, init] = spy.mock.calls[0] ?? [];
    expect(url).toBe(`/api/video/export/render?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      preset_id: "youtube_4k",
      output_path: "deliverables/ep12.mp4",
      master_audio_path: "export/master.wav",
      cache_dir_rel: "cache/custom",
      allow_hevc_hardware: true,
      require_master_audio: false,
    });

    reply({ job_id: "v1" });
    await expect(
      startVideoExport({ projectPath: PROJECT_PATH }),
    ).rejects.toThrow("Could not track the video export.");
  });

  it("startVideoSocialClip enforces bounds, forwards options, and returns the job", async () => {
    const spy = reply({ job_id: "v1", job: JOB });

    await expect(
      startVideoSocialClip({
        projectPath: PROJECT_PATH,
        clipId: "clip-1",
        startSec: 15,
        endSec: 10,
      }),
    ).rejects.toThrow("Social clip end time must be after start time.");
    expect(spy).not.toHaveBeenCalled();

    const actual = await startVideoSocialClip({
      projectPath: PROJECT_PATH,
      clipId: "clip-1",
      startSec: 5,
      endSec: 35,
      presetId: "social_square",
      burnCaptions: true,
      highlightActiveWord: true,
      writeSidecar: false,
      requireMasterAudio: false,
      allowHevcHardware: true,
      masterAudioPath: "export/master.wav",
    });

    expect(actual).toEqual(JOB);
    const [url, init] = spy.mock.calls[0] ?? [];
    expect(url).toBe(`/api/video/export/social-clip/render?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      clip_id: "clip-1",
      start_sec: 5,
      end_sec: 35,
      preset_id: "social_square",
      burn_captions: true,
      highlight_active_word: true,
      write_sidecar: false,
      require_master_audio: false,
      allow_hevc_hardware: true,
      master_audio_path: "export/master.wav",
    });

    reply({ job: { ...JOB, kind: "export" } });
    await expect(
      startVideoSocialClip({
        projectPath: PROJECT_PATH,
        clipId: "clip-1",
        startSec: 0,
        endSec: 5,
      }),
    ).rejects.toThrow("Could not track the video export.");
  });

  it("reads a finished render's result and refuses a damaged one", () => {
    const video = videoExportRenderResult();
    expect(parseVideoRenderResponse(video)).toEqual(video);
    expect(() =>
      parseVideoRenderResponse({ ...video, encoder_tier: "bad" }),
    ).toThrow("Invalid video export render payload.");
    const clip = socialVideoClipRenderResult({ sidecar_relpath: null });
    expect(parseSocialClipRenderResponse(clip)).toEqual(clip);
    expect(() =>
      parseSocialClipRenderResponse({ ...clip, preset_id: "bad" }),
    ).toThrow("Invalid social video clip render payload.");
  });
});
