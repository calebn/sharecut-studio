import { beforeEach, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { claimDebleedOutcome, resetDebleedRuns } from "../state/debleedRuns";
import { minimalProject } from "../test/fixtures";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { followHeldRun } from "./followHeldRun";
import { loadPipelineStatus } from "./pipeline";

vi.mock("./pipeline", () => ({ loadPipelineStatus: vi.fn() }));

const PATH = "/tmp/follow.json";
const job = { id: "j1", kind: "debleed", item_id: "cmd_1", status: "ok" };

beforeEach(() => {
  resetDebleedRuns();
  useDawStore.getState().hydrate(PATH, minimalProject());
  useDawStore.setState({ activityJob: null, debleedJob: null });
  vi.mocked(loadPipelineStatus).mockResolvedValue({
    running: false,
    job: job as PipelineJobSnapshot,
  });
});

it("shows the started job at once and announces its outcome once", async () => {
  await followHeldRun(PATH, ["cmd_1"]);
  expect(useDawStore.getState().activityJob?.id).toBe("j1");
  expect(useDawStore.getState().debleedJob?.id).toBe("j1");
  expect(claimDebleedOutcome("j1")).toBe(true);
  expect(claimDebleedOutcome("j1")).toBe(false);
});

it.each([
  ["another item's job", PATH, ["cmd_2"]],
  ["another project", "/tmp/other.json", ["cmd_1"]],
])("ignores %s", async (_name, path, ids) => {
  await followHeldRun(path, ids);
  expect(useDawStore.getState().activityJob).toBeNull();
});

it("leaves the poll to find the job when the status read fails", async () => {
  vi.mocked(loadPipelineStatus).mockRejectedValue(new Error("offline"));
  await followHeldRun(PATH, ["cmd_1"]);
  expect(useDawStore.getState().activityJob).toBeNull();
});

it("gives up on a status read that never answers", async () => {
  const deadline = new AbortController();
  const timeout = vi
    .spyOn(AbortSignal, "timeout")
    .mockReturnValue(deadline.signal);
  vi.mocked(loadPipelineStatus).mockImplementation(
    (init) =>
      new Promise((_resolve, reject) => {
        init?.signal?.addEventListener("abort", () =>
          reject(new Error("late")),
        );
      }),
  );
  const followed = followHeldRun(PATH, ["cmd_1"]);
  deadline.abort();
  await followed;
  expect(timeout).toHaveBeenCalledWith(5000);
  expect(useDawStore.getState().activityJob).toBeNull();
  timeout.mockRestore();
});

it("shows a held pipeline run in the Pipeline panel", async () => {
  const run = {
    id: "j2",
    kind: "pipeline",
    item_id: "cmd_1",
    status: "running",
  };
  vi.mocked(loadPipelineStatus).mockResolvedValue({
    running: true,
    job: run as PipelineJobSnapshot,
  });
  await followHeldRun(PATH, ["cmd_1"]);
  expect(useDawStore.getState().pipelineJob?.id).toBe("j2");
  expect(useDawStore.getState().debleedJob).toBeNull();
});
