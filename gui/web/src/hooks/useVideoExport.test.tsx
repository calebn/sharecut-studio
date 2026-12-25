import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  exportVideoHandoff,
  fetchVideoExportReadiness,
  JobCancelledError,
  planVideoExport,
  planVideoSocialClip,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { deferred } from "../test/deferred";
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
  renderVideoExport,
  renderVideoSocialClip,
} from "../video/runVideoExport";
import { useVideoExport } from "./useVideoExport";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoExportReadiness: vi.fn(),
  exportVideoHandoff: vi.fn(),
  planVideoExport: vi.fn(),
  planVideoSocialClip: vi.fn(),
}));
vi.mock("../video/runVideoExport", () => ({
  renderVideoExport: vi.fn(),
  renderVideoSocialClip: vi.fn(),
}));

const PROJECT_A = "/episodes/ep-a/episode.sharecut";
const PROJECT_B = "/episodes/ep-b/episode.sharecut";

describe("useVideoExport", () => {
  beforeEach(() => {
    vi.mocked(fetchVideoExportReadiness).mockResolvedValue(
      videoExportReadiness(),
    );
  });

  afterEach(() => {
    vi.resetAllMocks();
  });

  it("does not fetch when disabled or without a project path", () => {
    const { result: disabledResult } = renderHook(() =>
      useVideoExport({ enabled: false, projectPath: PROJECT_A }),
    );
    expect(disabledResult.current.visible).toBe(false);
    expect(disabledResult.current.readiness).toBeNull();

    const { result: homeResult } = renderHook(() =>
      useVideoExport({ enabled: true, projectPath: "" }),
    );
    expect(homeResult.current.visible).toBe(false);
    expect(fetchVideoExportReadiness).not.toHaveBeenCalled();
  });

  it("respects strict visible === false sovereignty on audio-only projects", async () => {
    vi.mocked(fetchVideoExportReadiness).mockResolvedValue(
      videoExportReadiness({ visible: false }),
    );

    const { result } = renderHook(() =>
      useVideoExport({ enabled: true, projectPath: PROJECT_A }),
    );

    await waitFor(() => {
      expect(fetchVideoExportReadiness).toHaveBeenCalledTimes(1);
    });
    expect(result.current.visible).toBe(false);
    expect(result.current.readiness).toBeNull();
  });

  it("loads readiness, reloads when preset changes, and runs plan/handoff/social clip mutations", async () => {
    vi.mocked(planVideoExport).mockResolvedValue(
      videoExportPlanResult({ preset_id: "youtube_4k" }),
    );
    vi.mocked(exportVideoHandoff).mockResolvedValue(
      videoHandoffResult({ format: "fcpxml" }),
    );
    vi.mocked(planVideoSocialClip).mockResolvedValue(
      socialVideoClipPlanResult(),
    );

    const { result } = renderHook(() =>
      useVideoExport({ enabled: true, projectPath: PROJECT_A }),
    );

    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });
    expect(fetchVideoExportReadiness).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        presetId: "youtube_1080p",
      }),
    );

    act(() => {
      result.current.setPresetId("youtube_4k");
      result.current.setAllowHevcHardware(true);
      result.current.setHandoffFormat("fcpxml");
      result.current.setSocialClipId("clip-1");
      result.current.setSocialStartText("12");
      result.current.setSocialEndText("42");
      result.current.setSocialWriteSidecar(true);
    });

    await waitFor(() => {
      expect(fetchVideoExportReadiness).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_A,
          presetId: "youtube_4k",
        }),
      );
    });

    await act(async () => {
      await result.current.runExportPlan();
    });
    expect(result.current.lastPlan?.preset_id).toBe("youtube_4k");

    await act(async () => {
      await result.current.runHandoffExport();
    });
    expect(result.current.lastHandoff?.format).toBe("fcpxml");

    await act(async () => {
      await result.current.runSocialClipPlan();
    });
    expect(result.current.lastSocialClip?.clip_id).toBe("clip-1");
    expect(result.current.error).toBeNull();
  });

  it("blocks invalid social clip bounds without hitting the API", async () => {
    const { result } = renderHook(() =>
      useVideoExport({ enabled: true, projectPath: PROJECT_A }),
    );

    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });

    act(() => {
      result.current.setSocialStartText("25");
      result.current.setSocialEndText("10");
    });

    expect(result.current.socialRangeError).toBe(
      "Social clip end time must be after start time.",
    );

    await act(async () => {
      await result.current.runSocialClipPlan();
    });

    expect(planVideoSocialClip).not.toHaveBeenCalled();
    expect(result.current.error).toBe(
      "Social clip end time must be after start time.",
    );
  });

  it("isolates errors, drafts, and inflight mutations across project switches", async () => {
    let rejectPlan!: (err: Error) => void;
    vi.mocked(planVideoExport).mockImplementation(
      () =>
        new Promise((_, reject) => {
          rejectPlan = reject;
        }),
    );

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoExport({ enabled: true, projectPath: path }),
      { initialProps: { path: PROJECT_A } },
    );

    await waitFor(() => {
      expect(result.current.visible).toBe(true);
    });

    act(() => {
      result.current.setPresetId("youtube_4k");
    });

    let pendingPromise!: Promise<void>;
    act(() => {
      pendingPromise = result.current.runExportPlan();
    });
    expect(result.current.busy).toBe(true);

    rerender({ path: PROJECT_B });

    expect(result.current.busy).toBe(false);
    expect(result.current.draft.presetId).toBe("youtube_1080p");

    await act(async () => {
      rejectPlan(new Error("Stale export error"));
      await pendingPromise;
    });

    expect(result.current.error).toBeNull();
  });

  it("lets a running export finish when the preset or a frame rate changes", async () => {
    let finish: () => void = () => undefined;
    vi.mocked(renderVideoExport).mockReturnValue(
      new Promise((resolve) => {
        finish = () => resolve(videoExportRenderResult());
      }),
    );
    const { result, rerender } = renderHook(
      ({ readinessKey }: { readonly readinessKey: string }) =>
        useVideoExport({ enabled: true, projectPath: PROJECT_A, readinessKey }),
      { initialProps: { readinessKey: "[]" } },
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    let render: Promise<void> = Promise.resolve();
    act(() => {
      render = result.current.renderExport();
    });
    const checks = vi.mocked(fetchVideoExportReadiness).mock.calls.length;
    rerender({ readinessKey: "[25]" });
    act(() => result.current.setPresetId("youtube_4k"));
    await waitFor(() =>
      expect(fetchVideoExportReadiness).toHaveBeenCalledTimes(checks + 2),
    );
    expect(result.current.busy).toBe(true);
    await act(async () => {
      finish();
      await render;
    });
    expect(result.current.lastRender).toEqual(videoExportRenderResult());
  });

  it("renders full export and social clip with options, validation, and cross-project isolation", async () => {
    vi.mocked(renderVideoExport).mockResolvedValue(
      videoExportRenderResult({
        preset_id: "youtube_4k",
        output_relpath: "export/youtube_4k.mp4",
      }),
    );
    vi.mocked(renderVideoSocialClip).mockResolvedValue(
      socialVideoClipRenderResult({
        clip_id: "clip-1",
        captions_burned_in: true,
      }),
    );

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoExport({ enabled: true, projectPath: path }),
      { initialProps: { path: PROJECT_A } },
    );
    await waitFor(() => expect(result.current.visible).toBe(true));

    act(() => {
      result.current.setPresetId("youtube_4k");
      result.current.setAllowHevcHardware(true);
      result.current.setSocialClipId("clip-1");
      result.current.setSocialStartText("5");
      result.current.setSocialEndText("20");
      result.current.setSocialWriteSidecar(true);
      result.current.setSocialBurnCaptions(true);
    });

    await waitFor(() =>
      expect(fetchVideoExportReadiness).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_A,
          presetId: "youtube_4k",
        }),
      ),
    );

    await act(async () => {
      await result.current.renderExport();
    });
    expect(renderVideoExport).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        presetId: "youtube_4k",
        allowHevcHardware: true,
      }),
    );
    expect(vi.mocked(renderVideoExport).mock.calls[0]?.[0]).not.toHaveProperty(
      "outputPath",
    );
    expect(result.current.lastRender?.output_relpath).toBe(
      "export/youtube_4k.mp4",
    );

    await act(async () => {
      await result.current.renderSocialClip();
    });
    expect(renderVideoSocialClip).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_A,
        clipId: "clip-1",
        startSec: 5,
        endSec: 20,
        presetId: "social_vertical",
        burnCaptions: true,
        highlightActiveWord: true,
        writeSidecar: true,
        allowHevcHardware: true,
      }),
    );
    expect(result.current.lastSocialRender?.captions_burned_in).toBe(true);

    // Switching projects clears lastRender and lastSocialRender cleanly.
    rerender({ path: PROJECT_B });
    await waitFor(() =>
      expect(fetchVideoExportReadiness).toHaveBeenCalledWith(
        expect.objectContaining({ projectPath: PROJECT_B }),
      ),
    );
    expect(result.current.lastRender).toBeNull();
    expect(result.current.lastSocialRender).toBeNull();

    // Invalid bounds do not invoke renderVideoSocialClip.
    act(() => {
      result.current.setSocialStartText("30");
      result.current.setSocialEndText("10");
    });
    await act(async () => {
      await result.current.renderSocialClip();
    });
    expect(renderVideoSocialClip).toHaveBeenCalledTimes(1);
    expect(result.current.error).toBe(
      "Social clip end time must be after start time.",
    );
  });

  it("tracks initial loading, supports single-flight refresh(), and isolates project switches", async () => {
    let resolveInitial!: (v: ReturnType<typeof videoExportReadiness>) => void;
    let rejectRefreshOne!: (err: unknown) => void;
    let resolveRefreshTwo!: (
      v: ReturnType<typeof videoExportReadiness>,
    ) => void;

    vi.mocked(fetchVideoExportReadiness)
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveInitial = resolve;
          }),
      )
      .mockImplementationOnce(
        (_opts) =>
          new Promise((_resolve, reject) => {
            rejectRefreshOne = reject;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            resolveRefreshTwo = resolve;
          }),
      )
      .mockResolvedValue(videoExportReadiness({ status: "warning" }));

    const { result, rerender } = renderHook(
      ({ path }: { readonly path: string }) =>
        useVideoExport({ enabled: true, projectPath: path }),
      { initialProps: { path: PROJECT_A } },
    );

    expect(result.current.loading).toBe(true);
    expect(result.current.visible).toBe(false);

    await act(async () => {
      resolveInitial(videoExportReadiness({ status: "blocked" }));
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.readiness?.status).toBe("blocked");

    let p1!: Promise<void>;
    let p2!: Promise<void>;
    act(() => {
      p1 = result.current.refresh();
    });
    expect(result.current.loading).toBe(true);
    const firstSignal = vi.mocked(fetchVideoExportReadiness).mock.calls[1]?.[0]
      ?.signal;

    act(() => {
      p2 = result.current.refresh();
    });
    expect(firstSignal?.aborted).toBe(true);
    expect(result.current.loading).toBe(true);

    await act(async () => {
      rejectRefreshOne(
        Object.assign(new Error("Aborted"), { name: "AbortError" }),
      );
      await p1;
    });
    expect(result.current.loading).toBe(true);

    await act(async () => {
      resolveRefreshTwo(videoExportReadiness({ status: "ready" }));
      await p2;
    });
    expect(result.current.loading).toBe(false);
    expect(result.current.readiness?.status).toBe("ready");

    rerender({ path: PROJECT_B });
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.readiness?.status).toBe("warning");
  });

  it("forwards trimmed non-empty outputName as outputPath and omits when whitespace", async () => {
    vi.mocked(renderVideoExport).mockResolvedValue(videoExportRenderResult());

    const { result } = renderHook(() =>
      useVideoExport({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.visible).toBe(true));
    expect(result.current.draft.outputName).toBe("");

    act(() => {
      result.current.setOutputName("   ");
    });
    await act(async () => {
      await result.current.renderExport();
    });
    expect(vi.mocked(renderVideoExport).mock.calls[0]?.[0]).not.toHaveProperty(
      "outputPath",
    );

    act(() => {
      result.current.setOutputName("  custom-episode.mp4  ");
    });
    await act(async () => {
      await result.current.renderExport();
    });
    expect(vi.mocked(renderVideoExport).mock.calls[1]?.[0]).toEqual(
      expect.objectContaining({
        projectPath: PROJECT_A,
        outputPath: "custom-episode.mp4",
      }),
    );
  });

  it("shows the render while another job runs beside it", async () => {
    const pending = deferred<ReturnType<typeof videoExportRenderResult>>();
    vi.mocked(renderVideoExport).mockReturnValue(pending.promise);
    const { result } = renderHook(() =>
      useVideoExport({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    act(() => void result.current.renderExport());
    const job = pipelineJobSnapshot({
      id: "video-1",
      kind: "video_export",
      project_path: PROJECT_A,
      status: "running",
    });
    act(() =>
      useDawStore.setState({
        videoJob: job,
        activityJob: { ...job, id: "mix-1", kind: "render_preview" },
      }),
    );
    expect(result.current.renderJob?.id).toBe("video-1");

    // Collect media has the same slot, and is no render.
    const collect = { ...job, kind: "video_collect" } as const;
    act(() => useDawStore.setState({ videoJob: collect }));
    expect(result.current.renderJob).toBeNull();

    act(() => useDawStore.setState({ videoJob: { ...job, status: "ok" } }));
    await act(async () => pending.resolve(videoExportRenderResult()));
    expect(result.current.renderJob).toBeNull();
    expect(result.current.busy).toBe(false);
    act(() => useDawStore.setState({ activityJob: null, videoJob: null }));
  });

  it("shows no error when the render was cancelled", async () => {
    vi.mocked(renderVideoExport).mockRejectedValue(
      new JobCancelledError(
        pipelineJobSnapshot({ kind: "video_export", status: "cancelled" }),
        "Video export cancelled",
      ),
    );
    const { result } = renderHook(() =>
      useVideoExport({ enabled: true, projectPath: PROJECT_A }),
    );
    await waitFor(() => expect(result.current.loading).toBe(false));
    await act(async () => result.current.renderExport());
    expect(result.current.error).toBeNull();
    expect(result.current.busy).toBe(false);
    expect(result.current.lastRender).toBeNull();
  });
});
