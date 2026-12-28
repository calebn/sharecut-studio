import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import {
  type CropReframeAspect,
  cancelPipelineRun,
  followJobToOk,
  JobCancelledError,
  startAutoFrameShots,
} from "../api";
import { ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { pipelineJobSnapshot } from "../test/fixtures";
import { programShot } from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { videoCamera } from "../test/videoMonitorFixtures";
import { faceModelMissing, showEpisode } from "../test/videoReframeFixtures";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { ApiError } from "../utils/apiError";
import { ReframeAllShots } from "./ReframeAllShots";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  startAutoFrameShots: vi.fn(),
  followJobToOk: vi.fn(),
  cancelPipelineRun: vi.fn(),
}));

const PATH = "/episodes/ep-12/episode.sharecut";
const ANN = videoCamera({ camera_id: "cam-a", label: "Ann" });
const BOB = videoCamera({ camera_id: "cam-b", label: "Bob" });
const SAID =
  "Framed 6 of 7 shots in 9:16. 1 shot is pinned and keeps its crop.";
const RUNNING = pipelineJobSnapshot({
  id: "f1",
  kind: "video_frame",
  project_path: PATH,
  status: "running",
  message: "Looking for faces in Ann",
  current: 3,
  total: 7,
});
const DONE = { ...RUNNING, status: "ok" as const, result: { summary: SAID } };

function show(
  cameras = [ANN, BOB],
  aspect: CropReframeAspect = "9:16",
  fourFiveReason?: string,
) {
  return render(
    <ModelsContext.Provider
      value={modelsApi({ status: modelStatus(registryRows()) })}
    >
      <ReframeAllShots
        projectPath={PATH}
        aspect={aspect}
        cameras={cameras}
        cameraId="cam-a"
        fourFiveReason={fourFiveReason}
      />
    </ModelsContext.Provider>,
  );
}

const button = () =>
  screen.getByRole("button", { name: "Auto-frame all shots" });

beforeEach(() => {
  vi.resetAllMocks();
  showEpisode(PATH, { shots: [programShot("s1", 0, 5, "cam-b")] });
  useDawStore.setState({ guestMode: null, videoJob: null });
});

it("frames the shots of all cameras, with progress and Cancel, and says what came of it", async () => {
  let end: (job: PipelineJobSnapshot) => void = () => {};
  vi.mocked(startAutoFrameShots).mockResolvedValue(RUNNING);
  vi.mocked(followJobToOk).mockReturnValue(
    new Promise((resolve) => {
      end = resolve;
    }),
  );
  vi.mocked(cancelPipelineRun).mockRejectedValue(new Error("Too late"));
  const user = userEvent.setup();
  const { container } = show();
  expect(
    screen.getByText(
      /Framing a shot yourself pins it, and pinned shots keep their crop\./,
    ),
  ).toBeInTheDocument();
  await user.click(button());
  expect(startAutoFrameShots).toHaveBeenCalledWith(
    expect.objectContaining({
      projectPath: PATH,
      aspect: "9:16",
      cameraId: null,
    }),
  );
  expect(await screen.findByText("Framing every shot")).toBeInTheDocument();
  expect(
    screen.getByText(/Looking for faces in Ann · 3\/7 shots/),
  ).toBeInTheDocument();
  expect(button()).toBeGated();
  await expectNoA11yViolations(container);
  await user.click(screen.getByRole("button", { name: "Cancel" }));
  expect(cancelPipelineRun).toHaveBeenCalledWith("f1");
  expect(await screen.findByText(/Too late/)).toBeInTheDocument();

  await act(async () => {
    useDawStore.setState({ videoJob: DONE });
    end(DONE);
  });
  expect(await screen.findByText(`Last run: ${SAID}`)).toBeInTheDocument();
  expect(screen.queryByText("Framing every shot")).not.toBeInTheDocument();
  expect(button()).toBeEnabled();
});

it("frames only the picked camera, and says when it has no shots", async () => {
  const user = userEvent.setup();
  show();
  await user.click(screen.getByRole("button", { name: "Only Ann" }));
  expect(button()).toBeGated();
  await expectTip(button(), "Ann has no shots in the show.");
  act(() => showEpisode(PATH));
  vi.mocked(startAutoFrameShots).mockResolvedValue(DONE);
  vi.mocked(followJobToOk).mockResolvedValue(DONE);
  await user.click(button());
  expect(startAutoFrameShots).toHaveBeenCalledWith(
    expect.objectContaining({ cameraId: "cam-a" }),
  );
});

it("has no choice of cameras with one camera, and is off in 4:5", async () => {
  show([BOB], "4:5", "4:5 uses the 9:16 crop. Change that one instead.");
  expect(
    screen.queryByRole("button", { name: "All cameras" }),
  ).not.toBeInTheDocument();
  await expectTip(button(), "4:5 uses the 9:16 crop. Change that one instead.");
});

it("offers the face model when it is missing", async () => {
  vi.mocked(startAutoFrameShots).mockRejectedValueOnce(faceModelMissing());
  const user = userEvent.setup();
  show();
  await user.click(button());
  expect(await screen.findByText(/the face finder/)).toBeInTheDocument();
  expect(button()).toBeEnabled();
});

it("shows why it can't start, and nothing more after a cancel", async () => {
  const busy = "A video export is still running. Try again when it finishes.";
  vi.mocked(startAutoFrameShots).mockRejectedValueOnce(
    new ApiError(busy, "export_job_conflict", 409),
  );
  const user = userEvent.setup();
  show();
  await user.click(button());
  expect(await screen.findByText(busy)).toBeInTheDocument();

  const stopped = { ...RUNNING, status: "cancelled" as const };
  vi.mocked(startAutoFrameShots).mockResolvedValue(RUNNING);
  vi.mocked(followJobToOk).mockRejectedValue(
    new JobCancelledError(stopped, "Cancelled"),
  );
  await user.click(button());
  await waitFor(() => expect(screen.queryByText(busy)).not.toBeInTheDocument());
  act(() => useDawStore.setState({ videoJob: stopped }));
  await waitFor(() => expect(button()).toBeEnabled());
  expect(screen.queryByText(/Last run/)).not.toBeInTheDocument();
});
