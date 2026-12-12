import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { followJobToOk, JobCancelledError, startPipelineRun } from "../api";
import { refreshDocumentProject } from "../document/applyDocumentUpdate";
import { useDawStore } from "../state/dawStore";
import { presenceProjectInitial } from "../state/presenceSlice";
import { seedStudioJob } from "../state/seedStudioJob";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
} from "../test/fixtures";
import type { HistoryEntryId } from "../types/project";
import { execute } from "./execute";
import { registerDawCommands } from "./register";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  startPipelineRun: vi.fn(),
  followJobToOk: vi.fn(),
}));
vi.mock("../document/applyDocumentUpdate", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../document/applyDocumentUpdate")>()),
  refreshDocumentProject: vi.fn(),
}));
vi.mock("../state/seedStudioJob", () => ({
  seedStudioJob: vi.fn(),
}));

describe("track.extractBleed", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    registerDawCommands();
  });

  afterEach(() => {
    useDawStore.setState(presenceProjectInitial());
  });

  it("refuses when no project is loaded or when opened via a review share", async () => {
    useDawStore.setState(presenceProjectInitial());
    expect(await execute("track.extractBleed")).toMatchObject({
      status: "disabled",
    });

    useDawStore
      .getState()
      .hydrate("share:token-1", minimalProject({ tracks: [sampleTrack()] }));
    expect(await execute("track.extractBleed")).toMatchObject({
      status: "disabled",
    });
    expect(startPipelineRun).not.toHaveBeenCalled();
  });

  it("runs debleed_tracks as a host job, refreshes project, and offers undo when history advances", async () => {
    const startJob = pipelineJobSnapshot({
      id: "debleed-1",
      only_step: "debleed_tracks",
      status: "running",
    });
    const doneJob = pipelineJobSnapshot({
      id: "debleed-1",
      only_step: "debleed_tracks",
      status: "ok",
    });
    vi.mocked(startPipelineRun).mockResolvedValueOnce(startJob);
    vi.mocked(followJobToOk).mockResolvedValueOnce(doneJob);
    vi.mocked(refreshDocumentProject).mockImplementation(async () => {
      const proj = minimalProject({ tracks: [sampleTrack()] });
      proj.history = {
        cursor: 1,
        head_id: "commit-debleed-1" as HistoryEntryId,
        can_undo: true,
        can_redo: false,
        groups: [],
      };
      useDawStore.getState().hydrate("/tmp/ep/episode.sharecut", proj);
      return proj;
    });

    const initial = minimalProject({ tracks: [sampleTrack()] });
    initial.history = {
      cursor: 0,
      head_id: "commit-0" as HistoryEntryId,
      can_undo: false,
      can_redo: false,
      groups: [],
    };
    useDawStore.getState().hydrate("/tmp/ep/episode.sharecut", initial);
    const expectSpy = vi.spyOn(useDawStore.getState(), "expectJobResult");
    const spokenSpy = vi.spyOn(useDawStore.getState(), "markJobResultsSpoken");

    const res = await execute("track.extractBleed");
    expect(res).toEqual({ status: "ok" });
    expect(expectSpy).toHaveBeenCalledWith("debleed-1");
    expect(spokenSpy).toHaveBeenCalledWith(["debleed-1"]);
    expect(startPipelineRun).toHaveBeenCalledWith("/tmp/ep/episode.sharecut", {
      onlyStep: "debleed_tracks",
      useWorkingSet: false,
    });
    expect(seedStudioJob).toHaveBeenCalledWith(startJob);
    expect(followJobToOk).toHaveBeenCalledWith("debleed-1", "Extract failed");
    expect(refreshDocumentProject).toHaveBeenCalledWith(
      "/tmp/ep/episode.sharecut",
    );
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Separated bleed from mixed tracks.",
    );
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      undo: "commit-debleed-1",
    });
  });

  it("announces failure when pipeline job errors", async () => {
    const startJob = pipelineJobSnapshot({
      id: "debleed-err",
      only_step: "debleed_tracks",
      status: "running",
    });
    vi.mocked(startPipelineRun).mockResolvedValueOnce(startJob);
    vi.mocked(followJobToOk).mockRejectedValueOnce(new Error("Need audio"));
    useDawStore
      .getState()
      .hydrate(
        "/tmp/ep/episode.sharecut",
        minimalProject({ tracks: [sampleTrack()] }),
      );

    const res = await execute("track.extractBleed");
    expect(res).toMatchObject({ status: "disabled", told: true });
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      tone: "error",
    });
  });

  it("treats JobCancelledError as a quiet cancellation and settles job result", async () => {
    const startJob = pipelineJobSnapshot({
      id: "debleed-cancel",
      only_step: "debleed_tracks",
      status: "running",
    });
    const cancelJob = pipelineJobSnapshot({
      id: "debleed-cancel",
      only_step: "debleed_tracks",
      status: "cancelled",
    });
    vi.mocked(startPipelineRun).mockResolvedValueOnce(startJob);
    vi.mocked(followJobToOk).mockRejectedValueOnce(
      new JobCancelledError(cancelJob, "Extract cancelled"),
    );
    useDawStore
      .getState()
      .hydrate(
        "/tmp/ep/episode.sharecut",
        minimalProject({ tracks: [sampleTrack()] }),
      );
    const settleSpy = vi.spyOn(useDawStore.getState(), "settleJobResult");

    const res = await execute("track.extractBleed");
    expect(res).toEqual({
      status: "disabled",
      reason: "Extract cancelled",
      told: true,
    });
    expect(settleSpy).toHaveBeenCalledWith("debleed-cancel");
  });
});
