import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { loadDocumentState } from "../api/project";
import type { DocumentSnapshot } from "../document/projectPatch";
import { useDawStore } from "../state/dawStore";
import { deferred } from "../test/deferred";
import { minimalProject, sampleTrack } from "../test/fixtures";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { ApiError } from "../utils/apiError";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

vi.mock("../api", async (orig) => ({
  jobFailure: (await orig<typeof import("../api")>()).jobFailure,
  startRenderPreview: vi.fn(),
  waitForPipelineJob: vi.fn(),
}));

vi.mock("../api/project", () => ({ loadDocumentState: vi.fn() }));

const mixable = (overrides: Parameters<typeof minimalProject>[0] = {}) =>
  minimalProject({ tracks: [sampleTrack({ id: "host" })], ...overrides });

describe("render.refreshMix project ownership", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    vi.mocked(api.startRenderPreview).mockReset();
    vi.mocked(loadDocumentState).mockReset();
    useDawStore.getState().hydrate("/tmp/project-a.json", mixable());
  });

  it("does not let an old refresh clear the new project's busy state", async () => {
    const oldStart = deferred<{ mode: "sync"; ok: boolean }>();
    const newStart = deferred<{ mode: "sync"; ok: boolean }>();
    vi.mocked(api.startRenderPreview)
      .mockReturnValueOnce(oldStart.promise)
      .mockReturnValueOnce(newStart.promise);
    vi.mocked(loadDocumentState).mockResolvedValue({
      server_seq: 0,
      state_token: "a".repeat(64),
      project: mixable(),
    });

    const oldRun = execute("render.refreshMix", {}, { skipWhen: true });
    expect(useDawStore.getState().renderPreviewBusy).toBe(true);
    useDawStore.getState().hydrate("/tmp/project-b.json", mixable());
    const newRun = execute("render.refreshMix", {}, { skipWhen: true });
    expect(useDawStore.getState().renderPreviewBusy).toBe(true);

    oldStart.resolve({ mode: "sync", ok: true });
    expect((await oldRun).status).toBe("disabled");
    expect(useDawStore.getState().projectPath).toBe("/tmp/project-b.json");
    expect(useDawStore.getState().renderPreviewBusy).toBe(true);
    expect(loadDocumentState).not.toHaveBeenCalledWith("/tmp/project-a.json");

    newStart.resolve({ mode: "sync", ok: true });
    expect((await newRun).status).toBe("ok");
    expect(useDawStore.getState().renderPreviewBusy).toBe(false);
  });

  it("discards an old project snapshot that finishes after a switch", async () => {
    const oldProject = deferred<DocumentSnapshot>();
    vi.mocked(api.startRenderPreview).mockResolvedValue({
      mode: "sync",
      ok: true,
    });
    vi.mocked(loadDocumentState).mockReturnValue(oldProject.promise);

    const oldRun = execute("render.refreshMix", {}, { skipWhen: true });
    await vi.waitFor(() => expect(loadDocumentState).toHaveBeenCalledOnce());
    const projectB = mixable({
      meta: { name: "Project B", workspace_dir: "/tmp/b" },
    });
    useDawStore.getState().hydrate("/tmp/project-b.json", projectB);
    oldProject.resolve({
      server_seq: 0,
      state_token: "a".repeat(64),
      project: mixable({
        meta: { name: "Project A", workspace_dir: "/tmp/a" },
      }),
    });

    expect(await oldRun).toEqual({
      status: "disabled",
      reason: "Project changed during refresh",
      told: true,
      outcome: "cancelled",
    });
    expect(useDawStore.getState().project).toBe(projectB);
    expect(useDawStore.getState().renderPreviewBusy).toBe(false);
  });

  it("marks the refresh manual unless it is the automatic rebuild", async () => {
    const manualStart = deferred<{ mode: "sync"; ok: boolean }>();
    const autoStart = deferred<{ mode: "sync"; ok: boolean }>();
    vi.mocked(api.startRenderPreview)
      .mockReturnValueOnce(manualStart.promise)
      .mockReturnValueOnce(autoStart.promise);
    vi.mocked(loadDocumentState).mockResolvedValue({
      server_seq: 0,
      state_token: "a".repeat(64),
      project: mixable(),
    });

    const manualRun = execute("render.refreshMix", {}, { skipWhen: true });
    expect(useDawStore.getState().renderPreviewManual).toBe(true);
    manualStart.resolve({ mode: "sync", ok: true });
    await manualRun;
    expect(useDawStore.getState().renderPreviewManual).toBe(false);

    const autoRun = execute(
      "render.refreshMix",
      { auto: true },
      { skipWhen: true },
    );
    expect(useDawStore.getState().renderPreviewBusy).toBe(true);
    expect(useDawStore.getState().renderPreviewManual).toBe(false);
    autoStart.resolve({ mode: "sync", ok: true });
    await autoRun;
    expect(useDawStore.getState().renderPreviewBusy).toBe(false);
  });

  it("returns a typed failure and tells nothing when the automatic rebuild fails", async () => {
    vi.mocked(api.startRenderPreview).mockResolvedValue({
      mode: "sync",
      ok: false,
    });
    const announce = vi.spyOn(useDawStore.getState(), "announceStatus");
    expect(
      await execute("render.refreshMix", { auto: true }, { skipWhen: true }),
    ).toEqual({
      status: "disabled",
      reason: "Render preview failed",
      told: true,
      outcome: "failed",
    });
    expect(announce).not.toHaveBeenCalled();

    await execute("render.refreshMix", {}, { skipWhen: true });
    expect(announce).toHaveBeenCalledWith(
      "Refresh failed: Render preview failed",
      {
        tone: "error",
      },
    );
  });

  it("returns busy for a refused start and for a rebuild already running", async () => {
    vi.mocked(api.startRenderPreview).mockRejectedValue(
      new ApiError("Another job is running", "pipeline_busy", 409),
    );
    expect(
      await execute("render.refreshMix", { auto: true }, { skipWhen: true }),
    ).toMatchObject({ status: "disabled", outcome: "busy" });
    useDawStore.getState().setRenderPreviewBusy(true);
    expect(
      await execute("render.refreshMix", { auto: true }, { skipWhen: true }),
    ).toMatchObject({ status: "disabled", outcome: "busy" });
    useDawStore.getState().setRenderPreviewBusy(false);
  });

  it("announces the transcript, not the mix, when the transcript is what is updated", async () => {
    vi.mocked(api.startRenderPreview).mockResolvedValue({
      mode: "sync",
      ok: true,
    });
    vi.mocked(loadDocumentState).mockResolvedValue({
      server_seq: 0,
      state_token: "a".repeat(64),
      project: mixable(),
    });
    const announce = vi.spyOn(useDawStore.getState(), "announceStatus");

    await execute(
      "render.refreshMix",
      { subject: "transcript" },
      { skipWhen: true },
    );
    expect(announce.mock.calls.map((call) => call[0])).toEqual([
      "Updating transcript…",
      "Transcript updated",
    ]);
    announce.mockClear();

    await execute("render.refreshMix", {}, { skipWhen: true });
    expect(announce.mock.calls.map((call) => call[0])).toEqual([
      "Refreshing mix preview…",
      "Mix preview refreshed",
    ]);
    announce.mockRestore();
  });

  it("tells a thrown failure in its own words and marks it told", async () => {
    vi.mocked(api.startRenderPreview).mockRejectedValue(new Error("disk full"));

    const res = await execute("render.refreshMix", {}, { skipWhen: true });

    expect(res).toEqual({
      status: "disabled",
      reason: "disk full",
      told: true,
      outcome: "failed",
    });
    const s = useDawStore.getState();
    expect(s.statusAnnouncement).toContain("Refresh failed: disk full");
    expect(s.feedbackToast?.tone).toBe("error");
  });

  it("leaves a refusal it did not announce for the caller to say", async () => {
    useDawStore.getState().setRenderPreviewBusy(true);

    const res = await execute("render.refreshMix", {}, { skipWhen: true });

    expect(res).toEqual({
      status: "disabled",
      reason: "Refresh already running",
      outcome: "busy",
    });
    useDawStore.getState().setRenderPreviewBusy(false);
  });

  it("names the missing model, opens no dialog and seeds the failed job", async () => {
    const failedJob = {
      id: "r1",
      project_path: "/tmp/project-a.json",
      from_step: null,
      only_step: null,
      kind: "render_preview",
      status: "error",
      current: null,
      total: null,
      message: "needs RNNoise",
      error: "needs RNNoise",
      error_code: "model_needed",
      error_model: {
        id: "rnnoise",
        model: "rnnoise",
        label: "RNNoise",
        purpose: "noise reduction",
        size: "~2 MB",
        size_bytes: 2_000_000,
        state: "missing",
      },
      elapsed_sec: 1,
      steps: [],
    } as PipelineJobSnapshot;
    vi.mocked(api.startRenderPreview).mockResolvedValue({
      mode: "job",
      job: { ...failedJob, status: "running", error: null },
    });
    vi.mocked(api.waitForPipelineJob).mockResolvedValue(failedJob);

    const res = await execute("render.refreshMix", {}, { skipWhen: true });

    expect(res).toEqual({
      status: "disabled",
      reason: "RNNoise is not downloaded.",
      told: true,
      outcome: "failed",
    });
    expect(document.querySelector("[role=dialog]")).toBeNull();
    expect(useDawStore.getState().activityJob?.error_model).toEqual(
      failedJob.error_model,
    );
    expect(useDawStore.getState().renderPreviewOwnJobId).toBe("r1");
  });

  it("returns cleanly on a cancelled host render job without error or refreshed toast", async () => {
    const cancelledJob = {
      id: "r-cancel",
      project_path: "/tmp/project-a.json",
      from_step: null,
      only_step: null,
      kind: "render_preview",
      status: "cancelled",
      current: null,
      total: null,
      message: "Render preview cancelled",
      error: null,
      elapsed_sec: 0.2,
      steps: [],
    } as PipelineJobSnapshot;
    vi.mocked(api.startRenderPreview).mockResolvedValue({
      mode: "job",
      job: { ...cancelledJob, status: "running" },
    });
    vi.mocked(api.waitForPipelineJob).mockResolvedValue(cancelledJob);
    useDawStore.setState({ statusAnnouncement: "", feedbackToast: null });

    const res = await execute(
      "render.refreshMix",
      { auto: true },
      { skipWhen: true },
    );

    expect(res).toEqual({
      status: "disabled",
      reason: "Render preview cancelled",
      told: true,
      outcome: "cancelled",
    });
    expect(loadDocumentState).not.toHaveBeenCalled();
    const s = useDawStore.getState();
    expect(s.renderPreviewBusy).toBe(false);
    expect(s.renderPreviewManual).toBe(false);
    expect(s.activityJob?.status).toBe("cancelled");
    expect(s.statusAnnouncement).toBe("");
    expect(s.feedbackToast).toBeNull();
  });

  it("returns cleanly on a cancelled guest render preview without error or refreshed toast", async () => {
    vi.mocked(api.startRenderPreview).mockResolvedValue({
      mode: "sync",
      ok: false,
      cancelled: true,
    });
    useDawStore.setState({ statusAnnouncement: "", feedbackToast: null });

    const res = await execute(
      "render.refreshMix",
      { auto: true },
      { skipWhen: true },
    );

    expect(res).toEqual({
      status: "disabled",
      reason: "Render preview cancelled",
      told: true,
      outcome: "cancelled",
    });
    expect(loadDocumentState).not.toHaveBeenCalled();
    const s = useDawStore.getState();
    expect(s.renderPreviewBusy).toBe(false);
    expect(s.renderPreviewManual).toBe(false);
    expect(s.statusAnnouncement).toBe("");
    expect(s.feedbackToast).toBeNull();
  });

  it("clears a prior job id before a new refresh starts", async () => {
    const nextStart = deferred<{ mode: "sync"; ok: boolean }>();
    vi.mocked(api.startRenderPreview).mockReturnValueOnce(nextStart.promise);
    vi.mocked(loadDocumentState).mockResolvedValue({
      server_seq: 0,
      state_token: "a".repeat(64),
      project: mixable(),
    });
    useDawStore.getState().setRenderPreviewOwnJobId("prior-job");

    const run = execute(
      "render.refreshMix",
      { auto: true },
      { skipWhen: true },
    );
    expect(useDawStore.getState().renderPreviewOwnJobId).toBeNull();
    nextStart.resolve({ mode: "sync", ok: true });
    expect((await run).status).toBe("ok");
  });
});

describe("render.refreshMix with nothing to mix", () => {
  const reason = "Nothing to mix yet. Import audio first.";

  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    vi.mocked(api.startRenderPreview).mockReset();
    vi.mocked(api.waitForPipelineJob).mockReset();
    vi.mocked(loadDocumentState).mockReset();
    useDawStore.setState({ statusAnnouncement: "", feedbackToast: null });
  });

  function hydrateWith(project: ReturnType<typeof minimalProject>) {
    useDawStore.getState().hydrate("/tmp/project-a.json", project);
    useDawStore.setState({ statusAnnouncement: "", feedbackToast: null });
  }

  it("quietly refuses the automatic rebuild of a project with no tracks and no clips", async () => {
    hydrateWith(minimalProject());

    const res = await execute(
      "render.refreshMix",
      { auto: true },
      { skipWhen: true },
    );

    expect(api.startRenderPreview).not.toHaveBeenCalled();
    expect(res).toMatchObject({ status: "disabled", reason });
    const s = useDawStore.getState();
    expect(s.renderPreviewBusy).toBe(false);
    expect(s.statusAnnouncement).toBe("");
    expect(s.feedbackToast).toBeNull();
  });

  it("says why on a manual refresh, as plain status and not as a failure", async () => {
    hydrateWith(minimalProject());

    const res = await execute("render.refreshMix", {}, { skipWhen: true });

    expect(api.startRenderPreview).not.toHaveBeenCalled();
    expect(res).toMatchObject({ status: "disabled", reason });
    const s = useDawStore.getState();
    expect(s.renderPreviewBusy).toBe(false);
    expect(s.statusAnnouncement).toBe(reason);
    expect(s.statusAnnouncement).not.toContain("Refresh failed");
    expect(s.feedbackToast).toMatchObject({ message: reason, tone: "status" });
  });

  it("refuses a project whose only track has no media and no clips", async () => {
    hydrateWith(
      minimalProject({
        tracks: [
          sampleTrack({
            id: "empty",
            media_path: null,
            duration_sec: 0,
            has_source_audio: false,
          }),
        ],
      }),
    );

    const res = await execute(
      "render.refreshMix",
      { auto: true },
      { skipWhen: true },
    );

    expect(api.startRenderPreview).not.toHaveBeenCalled();
    expect(res).toMatchObject({ status: "disabled", reason });
    expect(useDawStore.getState().renderPreviewBusy).toBe(false);
  });

  it("starts the render for a track that has media", async () => {
    hydrateWith(mixable());
    vi.mocked(api.startRenderPreview).mockResolvedValue({
      mode: "sync",
      ok: true,
    });
    vi.mocked(loadDocumentState).mockResolvedValue({
      server_seq: 0,
      state_token: "a".repeat(64),
      project: mixable(),
    });

    const res = await execute("render.refreshMix", {}, { skipWhen: true });

    expect(res.status).toBe("ok");
    expect(api.startRenderPreview).toHaveBeenCalledTimes(1);
  });

  it("keeps the server's answer when every track with media is muted", async () => {
    hydrateWith(
      minimalProject({
        tracks: [sampleTrack({ id: "host", muted: true })],
      }),
    );
    vi.mocked(api.startRenderPreview).mockRejectedValue(
      new Error("no tracks to mix"),
    );

    const res = await execute("render.refreshMix", {}, { skipWhen: true });

    expect(api.startRenderPreview).toHaveBeenCalledTimes(1);
    expect(res).toEqual({
      status: "disabled",
      reason: "no tracks to mix",
      told: true,
      outcome: "failed",
    });
  });
});
