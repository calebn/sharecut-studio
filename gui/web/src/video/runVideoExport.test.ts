import { beforeEach, expect, it, vi } from "vitest";
import { followJobToOk, JobCancelledError, startVideoExport } from "../api";
import { useDawStore } from "../state/dawStore";
import { pipelineJobSnapshot } from "../test/fixtures";
import { videoExportRenderResult } from "../test/videoExportFixtures";
import { renderVideoExport } from "./runVideoExport";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  startVideoExport: vi.fn(),
  followJobToOk: vi.fn(),
}));

const job = pipelineJobSnapshot({
  id: "v1",
  kind: "video_export",
  project_path: "/episode",
  status: "running",
});

beforeEach(() => {
  useDawStore.setState({ projectPath: "/episode" });
  vi.mocked(startVideoExport).mockResolvedValue(job);
});

it("follows the render to its result and says so", async () => {
  const result = videoExportRenderResult();
  vi.mocked(followJobToOk).mockResolvedValue({ ...job, status: "ok", result });
  await expect(renderVideoExport({ projectPath: "/episode" })).resolves.toEqual(
    result,
  );
  expect(useDawStore.getState().jobFeedback.get("v1")).toMatchObject({
    outcome: { copy: "Video exported.", action: { label: "Download" } },
  });
});

it("stops following when another episode opens", async () => {
  let signal: AbortSignal | undefined;
  vi.mocked(followJobToOk).mockImplementation((_id, _label, opts) => {
    signal = opts?.signal;
    return new Promise((_resolve, reject) =>
      signal?.addEventListener("abort", () => reject(signal?.reason)),
    );
  });
  const following = renderVideoExport({ projectPath: "/episode" });
  await vi.waitFor(() => expect(followJobToOk).toHaveBeenCalled());
  useDawStore.setState({ projectPath: "/other" });
  await expect(following).rejects.toThrow("Project changed");
});

it("keeps a file that was written before the cancel landed", async () => {
  const result = videoExportRenderResult();
  vi.mocked(followJobToOk).mockRejectedValue(
    new JobCancelledError({ ...job, status: "cancelled", result }, "Cancelled"),
  );
  await expect(renderVideoExport({ projectPath: "/episode" })).resolves.toEqual(
    result,
  );
});

it("still rejects a cancel that came before any file", async () => {
  vi.mocked(followJobToOk).mockRejectedValue(
    new JobCancelledError({ ...job, status: "cancelled" }, "Cancelled"),
  );
  await expect(
    renderVideoExport({ projectPath: "/episode" }),
  ).rejects.toBeInstanceOf(JobCancelledError);
});

it("waits for hours, because a long episode renders that long", async () => {
  const result = videoExportRenderResult();
  vi.mocked(followJobToOk).mockResolvedValue({ ...job, status: "ok", result });
  await renderVideoExport({ projectPath: "/episode" });
  const options = vi.mocked(followJobToOk).mock.lastCall?.[2];
  expect(options?.timeoutMs).toBeGreaterThanOrEqual(12 * 60 * 60 * 1000);
});
