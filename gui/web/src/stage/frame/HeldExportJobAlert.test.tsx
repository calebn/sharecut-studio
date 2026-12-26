import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { cancelPipelineRun } from "../../api";
import { useDawStore } from "../../state/dawStore";
import { minimalProject } from "../../test/fixtures";
import type { PipelineJobSnapshot } from "../../types/pipeline";
import { BannerStack } from "./BannerStack";
import { FrameAlertProvider } from "./FrameAlerts";

vi.mock("../../api", async (original) => ({
  ...(await original<typeof import("../../api")>()),
  cancelPipelineRun: vi.fn(),
}));

const running: PipelineJobSnapshot = {
  id: "job-1",
  item_id: "cmd_1",
  kind: "export",
  label: "Export audio",
  project_path: "/tmp/alert.json",
  from_step: null,
  only_step: null,
  status: "running",
  current: 2,
  total: 4,
  message: "Exporting deliverables",
  error: null,
  elapsed_sec: 3,
  steps: [],
};

beforeEach(() => {
  vi.mocked(cancelPipelineRun).mockReset();
  useDawStore.getState().hydrate("/tmp/alert.json", minimalProject());
  useDawStore.setState({
    stage: "review",
    feedbackToast: null,
    activityJob: null,
    videoJob: null,
  });
});

const show = () =>
  render(
    <FrameAlertProvider>
      <BannerStack />
    </FrameAlertProvider>,
  );

it.each([
  ["an audio export", { activityJob: running }],
  ["a video export", { videoJob: { ...running, kind: "video_export" } }],
] as const)("shows %s the host approved and cancels it", async (_, state) => {
  vi.mocked(cancelPipelineRun).mockResolvedValue({} as never);
  useDawStore.setState(state);
  show();
  expect(document.body.textContent).toContain("Exporting deliverables");
  await userEvent.click(screen.getByRole("button", { name: "Cancel export" }));
  expect(cancelPipelineRun).toHaveBeenCalledWith("job-1");
});

it("keeps the reason of a failed one until dismissed", async () => {
  useDawStore.setState({ activityJob: running });
  show();
  act(() => {
    useDawStore.setState({
      activityJob: {
        ...running,
        status: "error",
        error: "No space left on device",
        message: "No space left on device",
      },
    });
  });
  expect(screen.getByText("Export failed")).toBeTruthy();
  expect(document.body.textContent).toContain("No space left on device");
  await userEvent.click(screen.getByRole("button", { name: /Dismiss/ }));
  expect(screen.queryByText("Export failed")).toBeNull();
});

it("leaves an export the host started to its own page", () => {
  const { item_id: _item, ...own } = running;
  useDawStore.setState({ activityJob: own });
  show();
  expect(screen.queryByRole("button", { name: "Cancel export" })).toBeNull();
});
