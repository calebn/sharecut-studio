import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../services/commandQueue", () => ({
  submitLiveHistoryCommand: vi.fn(),
  submitQueuedDocumentCommand: vi.fn(),
}));

vi.mock("./pipeline", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./pipeline")>()),
  startPipelineRun: vi.fn(),
  startRenderPreview: vi.fn(),
  waitForPipelineJob: vi.fn(),
}));

import { documentScope } from "../document/authorityState";
import { submitLiveHistoryCommand } from "../services/commandQueue";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import type { PipelineJobSnapshot } from "../types/pipeline";
import type { HistoryEntryId } from "../types/project";
import { type InvalidatedRunNotice, redoHistory, undoHistory } from "./history";
import {
  JobCancelledError,
  JobFailedError,
  startPipelineRun,
  startRenderPreview,
  waitForPipelineJob,
} from "./pipeline";

const HEAD = "head" as HistoryEntryId;

function makeJob(
  overrides: Partial<PipelineJobSnapshot> = {},
): PipelineJobSnapshot {
  return {
    id: "job-1",
    project_path: "/tmp/ep",
    from_step: null,
    only_step: null,
    status: "running",
    current: null,
    total: null,
    message: null,
    error: null,
    elapsed_sec: 0,
    steps: [],
    ...overrides,
  };
}

function makeNotice(
  overrides: Partial<InvalidatedRunNotice> = {},
): InvalidatedRunNotice {
  return {
    kind: "pipeline",
    job_id: "stopped-job-1",
    from_step: "align",
    only_step: null,
    skip_steps: ["transcribe"],
    unattended: true,
    can_rerun: true,
    message:
      "Undid a change the running processing used, so it stopped. Run again to update it.",
    ...overrides,
  };
}

describe("history move invalidated_run handling", () => {
  beforeEach(() => {
    vi.mocked(submitLiveHistoryCommand).mockReset();
    vi.mocked(startPipelineRun).mockReset();
    vi.mocked(startRenderPreview).mockReset();
    vi.mocked(waitForPipelineJob).mockReset();
    useDawStore.setState({
      projectPath: "/tmp/ep",
      project: minimalProject(),
      stage: "edit",
      pipelineJob: null,
      feedbackToast: null,
      statusAnnouncement: "",
      chrome: {
        ...useDawStore.getState().chrome,
        exportRequested: false,
      },
    });
  });

  it("announces pipeline invalidated_run with Run again and reruns after JobCancelledError", async () => {
    const notice = makeNotice();
    vi.mocked(submitLiveHistoryCommand).mockResolvedValueOnce({
      history_head_id: "after-undo",
      invalidated_run: notice,
    });
    vi.mocked(waitForPipelineJob).mockRejectedValueOnce(
      new JobCancelledError(
        makeJob({ id: "stopped-job-1", status: "cancelled" }),
        "Cancelled",
      ),
    );
    const nextJob = makeJob({ id: "fresh-job-2", kind: "pipeline" });
    vi.mocked(startPipelineRun).mockResolvedValueOnce(nextJob);

    const head = await undoHistory("/tmp/ep", {
      expectedHeadId: HEAD,
      scope: documentScope(),
    });
    expect(head).toBe("after-undo");

    const toast = useDawStore.getState().feedbackToast;
    expect(toast?.message).toBe(notice.message);
    expect(toast?.action?.label).toBe("Run again");
    expect(useDawStore.getState().statusAnnouncement).toBe(notice.message);

    await toast?.action?.run();

    expect(waitForPipelineJob).toHaveBeenCalledWith("stopped-job-1");
    expect(startPipelineRun).toHaveBeenCalledWith("/tmp/ep", {
      fromStep: "align",
      skipSteps: ["transcribe"],
      unattended: true,
      useWorkingSet: true,
    });
    expect(useDawStore.getState().pipelineJob).toBe(nextJob);
  });

  it("handles nested command.payload.result.invalidated_run on redo for render_preview", async () => {
    const notice = makeNotice({
      kind: "render_preview",
      job_id: "preview-job-1",
      from_step: null,
      only_step: null,
      skip_steps: [],
      message:
        "Redid a change the running preview used, so it stopped. Run again to update it.",
    });
    vi.mocked(submitLiveHistoryCommand).mockResolvedValueOnce({
      history_head_id: "after-redo",
      command: {
        payload: {
          result: {
            invalidated_run: notice,
          },
        },
      },
    });
    vi.mocked(waitForPipelineJob).mockRejectedValueOnce(
      new JobFailedError(
        makeJob({ id: "preview-job-1", status: "error" }),
        "Stopped",
      ),
    );
    const nextPreview = makeJob({
      id: "preview-job-2",
      kind: "render_preview",
    });
    vi.mocked(startRenderPreview).mockResolvedValueOnce({
      mode: "job",
      job: nextPreview,
    });

    const head = await redoHistory("/tmp/ep", {
      expectedHeadId: HEAD,
      scope: documentScope(),
    });
    expect(head).toBe("after-redo");

    const toast = useDawStore.getState().feedbackToast;
    expect(toast?.message).toBe(notice.message);
    expect(toast?.action?.label).toBe("Run again");

    await toast?.action?.run();

    expect(waitForPipelineJob).toHaveBeenCalledWith("preview-job-1");
    expect(startRenderPreview).toHaveBeenCalledWith("/tmp/ep");
    expect(useDawStore.getState().pipelineJob).toBe(nextPreview);
  });

  it("routes export invalidated_run Run again to Deliver and sets exportRequested", async () => {
    const notice = makeNotice({
      kind: "export",
      job_id: "export-job-1",
      from_step: null,
      only_step: null,
      skip_steps: [],
      message:
        "Undid a change the running export used, so it stopped. Run again to update it.",
    });
    vi.mocked(submitLiveHistoryCommand).mockResolvedValueOnce({
      history_head_id: "after-undo",
      invalidated_run: notice,
    });
    vi.mocked(waitForPipelineJob).mockResolvedValueOnce(
      makeJob({ id: "export-job-1", status: "cancelled" }),
    );

    await undoHistory("/tmp/ep", {
      expectedHeadId: HEAD,
      scope: documentScope(),
    });
    await useDawStore.getState().feedbackToast?.action?.run();

    expect(waitForPipelineJob).toHaveBeenCalledWith("export-job-1");
    expect(useDawStore.getState().stage).toBe("deliver");
    expect(useDawStore.getState().chrome.exportRequested).toBe(true);
  });

  it("passes onlyStep when only_step is set on pipeline notice", async () => {
    const notice = makeNotice({
      from_step: null,
      only_step: "tighten",
      skip_steps: [],
      unattended: false,
      job_id: null,
    });
    vi.mocked(submitLiveHistoryCommand).mockResolvedValueOnce({
      history_head_id: "after-undo",
      invalidated_run: notice,
    });
    const nextJob = makeJob({ id: "fresh-only" });
    vi.mocked(startPipelineRun).mockResolvedValueOnce(nextJob);

    await undoHistory("/tmp/ep", {
      expectedHeadId: HEAD,
      scope: documentScope(),
    });
    await useDawStore.getState().feedbackToast?.action?.run();

    expect(waitForPipelineJob).not.toHaveBeenCalled();
    expect(startPipelineRun).toHaveBeenCalledWith("/tmp/ep", {
      onlyStep: "tighten",
      unattended: false,
      useWorkingSet: true,
    });
  });

  it("omits Run again action when can_rerun is false", async () => {
    const notice = makeNotice({ can_rerun: false });
    vi.mocked(submitLiveHistoryCommand).mockResolvedValueOnce({
      history_head_id: "after-undo",
      invalidated_run: notice,
    });

    await undoHistory("/tmp/ep", {
      expectedHeadId: HEAD,
      scope: documentScope(),
    });

    const toast = useDawStore.getState().feedbackToast;
    expect(toast?.message).toBe(notice.message);
    expect(toast?.action).toBeNull();
  });

  it("suppresses Run again action for shared guest sessions", async () => {
    const notice = makeNotice({ can_rerun: true });
    vi.mocked(submitLiveHistoryCommand).mockResolvedValueOnce({
      history_head_id: "after-undo",
      invalidated_run: notice,
    });

    await undoHistory("share:guest-token-1", {
      expectedHeadId: HEAD,
      scope: documentScope(),
    });

    const toast = useDawStore.getState().feedbackToast;
    expect(toast?.message).toBe(notice.message);
    expect(toast?.action).toBeNull();
  });

  it("announces an error toast when rerun fails", async () => {
    const notice = makeNotice({ job_id: null });
    vi.mocked(submitLiveHistoryCommand).mockResolvedValueOnce({
      history_head_id: "after-undo",
      invalidated_run: notice,
    });
    vi.mocked(startPipelineRun).mockRejectedValueOnce(
      new Error("Another job is still finishing."),
    );

    await undoHistory("/tmp/ep", {
      expectedHeadId: HEAD,
      scope: documentScope(),
    });
    await useDawStore.getState().feedbackToast?.action?.run();

    const toast = useDawStore.getState().feedbackToast;
    expect(toast?.tone).toBe("error");
    expect(toast?.message).toBe("Another job is still finishing.");
  });
});
