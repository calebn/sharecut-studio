import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { cancelPipelineRun } from "../../api";
import { useDawStore } from "../../state/dawStore";
import { minimalProject } from "../../test/fixtures";
import type { PipelineJobSnapshot } from "../../types/pipeline";
import { DebleedJobAlert } from "./DebleedJobAlert";
import { FrameAlerts } from "./FrameAlerts";

vi.mock("../../api", async (original) => ({
  ...(await original<typeof import("../../api")>()),
  cancelPipelineRun: vi.fn(),
}));

const running: PipelineJobSnapshot = {
  id: "job-1",
  item_id: "cmd_1",
  kind: "debleed",
  label: "Remove bleed",
  project_path: "/tmp/alert.json",
  from_step: null,
  only_step: null,
  status: "running",
  current: 2,
  total: 5,
  message: "Removing bleed",
  error: null,
  elapsed_sec: 3,
  steps: [],
};

beforeEach(() => {
  vi.mocked(cancelPipelineRun).mockReset();
  useDawStore.getState().hydrate("/tmp/alert.json", minimalProject());
  useDawStore.setState({
    stage: "edit",
    feedbackToast: null,
    debleedJob: running,
  });
});

async function stopTwice() {
  render(
    <FrameAlerts>
      <DebleedJobAlert />
    </FrameAlerts>,
  );
  const stop = screen.getByRole("button", { name: "Stop bleed removal" });
  await userEvent.click(stop);
  await userEvent.click(stop);
}

it("sends one cancel and says it is stopping", async () => {
  vi.mocked(cancelPipelineRun).mockResolvedValue({} as never);
  await stopTwice();
  expect(cancelPipelineRun).toHaveBeenCalledTimes(1);
  expect(document.body.textContent).toContain("Stopping…");
});

it("makes Stop usable again when the cancel is refused", async () => {
  vi.mocked(cancelPipelineRun).mockRejectedValue(new Error("nope"));
  await stopTwice();
  expect(cancelPipelineRun).toHaveBeenCalledTimes(2);
  expect(document.body.textContent).not.toContain("Stopping…");
  expect(useDawStore.getState().feedbackToast?.message).toBe("nope");
});
